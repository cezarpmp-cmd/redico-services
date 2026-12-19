import io
from datetime import date
from email.message import Message
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from library_sources import PublicSite, Unavailable, parse_page, public_url
from library_sync import FEED, HOME, add, build_library, checked_summary, extract, fill_from_page, statistics


DESCRIPTION = "Сайт описывает, какие данные о модели нужны для подготовки программы испытаний."
NEWS = HOME + "blog/material/novye-pravila/"
PRODUCT = HOME + "produkciya/elec/pribor/"
SERVICE = HOME + "ispytaniya/"
DAY = date(2026, 12, 19)
FEED_FIXTURE = "\n".join(
    f"- [Разбор материала {i}]({HOME}enciklopediya-sertifikacii-produkcii/material-{i}/): {DESCRIPTION}"
    for i in range(100)
)


def document(extra_head="", content="", title="Проверенный материал REDICO"):
    return (
        f"<html><head><title>{title}</title>{extra_head}</head>"
        f"<body><main>{content}</main></body></html>"
    )


def response(url, *, description=DESCRIPTION, content=""):
    body = document(f'<meta name="description" content="{description}">', content)
    return parse_page(url, body, url), body


def saved(url, summary="", section="guides", **extra):
    return {"title": "Опубликованный материал", "url": url, "summary": summary, "section": section, **extra}


class PublicURLTests(unittest.TestCase):
    def test_normalizes_scheme_host_tracking_fragment_and_encoded_slug(self):
        expected = HOME + "blog/" + "%D1%82%D0%B5%D1%81%D1%82/"
        variants = (
            "http://WWW.REDICO.RU:80/blog/%d1%82%d0%b5%d1%81%d1%82?utm_source=test&ysclid=id#one",
            "https://redico.ru/blog/тест/",
            "//redico.ru/blog//тест#two",
            "тест?utm_medium=ref",
        )
        for value in variants:
            with self.subTest(value=value):
                self.assertEqual(public_url(value, HOME + "blog/"), expected)
        self.assertEqual(public_url("/"), HOME)
        self.assertEqual(public_url("/Produkciya/page.html#facts"), HOME + "Produkciya/page.html")

    def test_preserves_content_identity_and_rejects_nonpublic_urls(self):
        blocked = (
            "/produkciya/?rd_product=123", "/produkciya/?utm_source=test&pg=2", "/?p=3352",
            "https://other.example/produkciya/", "https://redico.ru.other.example/blog/",
            "https://guest@redico.ru/blog/", "https://redico.ru:444/blog/", "/wp-json/redico/",
            "/user/profile/", "/reestr-sertifikatov/123/", "/tnved/851762/", "/blog/%2e%2e/guides/",
            "/blog/../guides/", "/blog/foo%2fbar", "/blog/foo%5cbar", "/blog/%FF/",
        )
        for value in blocked:
            with self.subTest(value=value):
                self.assertIsNone(public_url(value))

    def test_allows_documents_only_in_public_uploads_when_requested(self):
        path = "/wp-content/uploads/2026/12/blank.pdf"
        self.assertIsNone(public_url(path))
        self.assertEqual(public_url(path + "#page=2", document=True), HOME.rstrip("/") + path)
        self.assertIsNone(public_url("/wp-content/uploads/other.js", document=True))
        self.assertIsNone(public_url("/other/blank.pdf", document=True))


class FeedTests(unittest.TestCase):
    def test_later_description_fills_canonical_duplicate_and_blank_does_not_erase_it(self):
        rows = extract(
            f"- [Правила испытаний]({SERVICE})\n"
            f"- [Правила испытаний](http://www.redico.ru/ispytaniya?utm_medium=test#about): {DESCRIPTION}\n"
            f"- [Правила испытаний]({SERVICE})\n"
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[SERVICE]["summary"], DESCRIPTION)
        self.assertEqual(rows[SERVICE]["summary_source_url"], FEED)

    def test_keeps_an_inline_source_label_and_comparison_operator(self):
        summary = checked_summary(
            "Статья разбирает [официальное решение](https://docs.eaeunion.org/document/) "
            "и объясняет, как читать условие p < 0,05 в протоколе.",
            "Текст решения",
        )
        self.assertIn("официальное решение", summary)
        self.assertIn("p < 0,05", summary)
        self.assertNotIn("https://", summary)

    def test_rejects_contact_title_and_site_boilerplate(self):
        for candidate in (
            "Сертификация продукции и испытания",
            "Отправьте описание товара и паспорт на info@example.test.",
            "Для проверки запросили документы с номером 123456789012.",
            "Бункерные весы. Уточните, нужна ли сертификация, какие требования действуют для модели.",
            "Описание отсутствует",
        ):
            with self.subTest(candidate=candidate):
                self.assertEqual(checked_summary(candidate, "Сертификация продукции и испытания"), "")

    def test_does_not_publish_a_partial_sentence(self):
        self.assertEqual(
            checked_summary(DESCRIPTION + " Для части образцов действуют условия, изложенные в…", "Статья"),
            DESCRIPTION,
        )
        self.assertEqual(checked_summary("Для части образцов действуют условия, изложенные в…", "Статья"), "")


class PageTests(unittest.TestCase):
    def test_prefers_complete_article_excerpt_to_clipped_metadata(self):
        body = document(
            '<meta name="description" content="Аннотация, которую шаблон обрывает до упоминания…">',
            '<article><time datetime="2026-12-12T10:20:00+03:00">12 декабря</time>'
            '<div class="rbb-copy"><section class="rbb-article-summary">'
            '<p>В этом блоке показано типовое сообщение редакции.</p></section>'
            '<p hidden>Скрытые сведения с формы обратной связи.</p>'
            '<p style="display:none">Второй скрытый абзац с шаблонным содержанием.</p>'
            f'<p>{DESCRIPTION} <a href="https://docs.eaeunion.org/documents/17/">'
            'Читать опубликованный акт.</a> <a href="https://redico.ru/uslugi/">Подробнее.</a></p>'
            '<p>Второй абзац сохраняет условие применения методики к образцу.</p></div></article>',
        )
        page = parse_page(NEWS, body, NEWS)
        row = saved(NEWS, section="blog")
        self.assertTrue(fill_from_page(row, page))
        self.assertTrue(row["summary"].startswith(DESCRIPTION))
        self.assertIn("Второй абзац сохраняет условие", row["summary"])
        self.assertEqual(row["official_source_urls"], ["https://docs.eaeunion.org/documents/17/"])
        self.assertEqual(row["summary_source_kind"], "page_excerpt")
        self.assertEqual(row["summary_source_url"], NEWS)
        self.assertEqual(row["published_on"], "2026-12-12")

    def test_selects_only_schema_for_the_same_page(self):
        body = document(
            '<script type="application/ld+json">{"@graph":['
            '{"@type":"Organization","description":"Общие сведения о компании и условиях обслуживания."},'
            '{"@type":"Article","url":"https://redico.ru/other/",'
            '"description":"Описание совсем другой статьи о подаче заявки."},'
            '{"@type":"NewsArticle","mainEntityOfPage":{"@id":"#webpage"},'
            f'"description":"{DESCRIPTION}","datePublished":"2026-12-10"'
            '}]}</script>',
        )
        row = saved(NEWS, section="blog")
        self.assertTrue(fill_from_page(row, parse_page(NEWS, body, NEWS)))
        self.assertEqual(row["summary"], DESCRIPTION)
        self.assertEqual(row["summary_source_kind"], "page_schema")
        self.assertEqual(row["published_on"], "2026-12-10")

    def test_rejects_redirect_mismatched_canonical_noindex_and_soft_404(self):
        for body, final, reason in (
            (document(), HOME + "blog/", "redirected"),
            (document('<link rel="canonical" href="/blog/">'), NEWS, "different_canonical"),
            (document('<meta name="robots" content="noindex,follow">'), NEWS, "noindex"),
            (document(title="Страница не найдена | REDICO"), NEWS, "invalid_page"),
        ):
            with self.subTest(reason=reason), self.assertRaisesRegex(Unavailable, reason):
                parse_page(NEWS, body, final)

    def test_accepts_equivalent_canonical_and_ignores_navigation_text(self):
        body = document(
            f'<link rel="canonical" href="{NEWS}?utm_source=example#start">',
            '<nav><div class="entry-content"><p>Общее меню содержит много ссылок сайта.</p></div></nav>'
            '<aside><p class="ai-summary">Дополнительный текст из рекламной панели сайта.</p></aside>',
        )
        page = parse_page(NEWS, body, NEWS.rstrip("/"))
        self.assertEqual(list(page.candidates(NEWS)), [])

    def test_fetcher_stops_on_rate_limit_and_rejects_header_noindex(self):
        site = PublicSite()
        site.opener = Mock()
        site.opener.open.side_effect = HTTPError(NEWS, 429, "Too Many Requests", {}, None)
        with self.assertRaisesRegex(Unavailable, "http_429") as raised:
            site.page(NEWS)
        self.assertTrue(raised.exception.stop)

        headers = Message()
        headers["Content-Type"] = "text/html"
        headers["X-Robots-Tag"] = "noindex"
        context = Mock()
        context.geturl.return_value = NEWS
        context.status = 200
        context.headers = headers
        context.read = io.BytesIO(document().encode()).read
        with self.assertRaisesRegex(Unavailable, "site_backoff"):
            site.page(NEWS)
        site = PublicSite()
        site.opener = Mock()
        manager = site.opener.open.return_value
        manager.__enter__ = Mock(return_value=context)
        manager.__exit__ = Mock(return_value=False)
        with self.assertRaisesRegex(Unavailable, "noindex"):
            site.page(NEWS)


class SynchronizationTests(unittest.TestCase):
    def test_keeps_legacy_descriptions_when_feed_and_page_stop_providing_one(self):
        seen = HOME + "staryy-material/"
        missing = HOME + "novyy-adres-materiala/"
        previous = [
            saved(seen, DESCRIPTION, summary_source_kind="page_metadata", summary_source_url=seen),
            saved(missing, DESCRIPTION),
        ]
        raw = FEED_FIXTURE + f"\n- [Новый заголовок без описания]({seen}?utm_medium=share)\n"

        def load_page(url):
            raise Unavailable("http_503", stop=True)

        rows, diagnostics = build_library(raw, [], [], {}, previous, load_page, 10, DAY)
        revised = {row["url"]: row for row in rows}
        self.assertEqual(revised[seen]["summary_source_url"], seen)
        self.assertEqual(revised[seen]["summary"], DESCRIPTION)
        self.assertEqual(revised[missing]["summary"], DESCRIPTION)
        self.assertEqual(diagnostics["carried_forward"], 1)
        self.assertEqual(diagnostics["listing_http_503"], 1)

    def test_clipped_feed_does_not_replace_a_more_complete_published_summary(self):
        prior = DESCRIPTION + " Предусмотрены отдельные условия для некоторых моделей."
        raw = FEED_FIXTURE + f"\n- [Испытания продукции]({SERVICE}): {DESCRIPTION} Для ряда моделей…"

        def load_page(url):
            raise Unavailable("http_404")

        records, _ = build_library(raw, [], [], {}, [saved(SERVICE, prior)], load_page, 0, DAY)
        rows = {row["url"]: row for row in records}
        self.assertEqual(rows[SERVICE]["summary"], prior)

    def test_fills_product_from_exact_snapshot_and_ignores_unrelated_snapshot(self):
        raw = FEED_FIXTURE + f"\n- [Прибор]({PRODUCT})"
        cache = {
            PRODUCT.rstrip("/") + "?yclid=1": {"summary": DESCRIPTION},
            HOME + "produkciya/elec/other/": {"summary": "Другая карточка описывает другой товар."},
        }

        def load_page(url):
            raise Unavailable("http_404")

        rows, _ = build_library(raw, [], [], cache, [], load_page, 0, DAY)
        revised = {row["url"]: row for row in rows}
        self.assertEqual(revised[PRODUCT]["summary_source_kind"], "product_snapshot")
        self.assertEqual(revised[PRODUCT]["summary_source_url"], PRODUCT)
        self.assertNotIn(HOME + "produkciya/elec/other/", revised)
        self.assertEqual(statistics(rows)["summary_coverage_by_section"]["produkciya"]["coverage_percent"], 100)

    def test_page_batch_handles_priority_materials_before_products_and_stops_at_budget(self):
        raw = FEED_FIXTURE + f"\n- [Новый материал]({NEWS})\n- [Прибор]({PRODUCT})\n- [Испытания]({SERVICE})"
        calls = []

        def load_page(url):
            if url not in (NEWS, PRODUCT, SERVICE):
                raise Unavailable("http_404")
            calls.append(url)
            return response(url)

        records, _ = build_library(raw, [], [], {}, [], load_page, 2, DAY)
        self.assertCountEqual(calls, [NEWS, SERVICE])
        self.assertEqual(statistics(records)["summary_coverage_by_section"]["produkciya"]["missing_summaries"], 1)

    def test_supplemental_feed_fills_empty_and_retains_saved_description(self):
        url = HOME + "kalkulyator/"
        old = [saved(SERVICE, DESCRIPTION), saved(url)]
        supplemental_url = HOME + "llms-services.txt"
        feed = (
            f"- [Калькулятор работ]({url}): {DESCRIPTION}\n"
            f"- [Услуга испытаний]({SERVICE}): Другое описание на странице каталога услуг."
        )
        def load_page(url):
            raise Unavailable("request_failed")

        records, _ = build_library(
            FEED_FIXTURE, [], [], {}, old, load_page, 0, DAY,
            supplemental=[(supplemental_url, feed)],
        )
        rows = {row["url"]: row for row in records}
        self.assertEqual(rows[url]["summary_source_url"], supplemental_url)
        self.assertEqual(rows[SERVICE]["summary"], DESCRIPTION)

    def test_fails_if_a_previously_annotated_url_would_be_removed(self):
        with self.assertRaisesRegex(ValueError, "Previously annotated URL"):
            build_library(
                FEED_FIXTURE, [], [], {}, [saved("https://other.example/item/", DESCRIPTION)],
                Mock(), 0, DAY,
            )

    def test_short_feed_fails_before_looking_up_pages(self):
        load_page = Mock()
        with self.assertRaisesRegex(ValueError, "feed format"):
            build_library("", [], [], {}, [], load_page, 2, DAY)
        load_page.assert_not_called()

    def test_add_deduplicates_forms_by_normalized_url(self):
        rows = {}
        relative = "/wp-content/uploads/forms/blank.xlsx"
        first = add(rows, relative + "?yclid=1", "Бланк лаборатории", section="forms", document=True)
        second = add(rows, HOME.rstrip("/") + relative + "#section", "Повторный бланк", document=True)
        self.assertIs(first, second)
        self.assertEqual(len(rows), 1)

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from email.message import Message
from email.utils import format_datetime
from http import HTTPStatus
from http.client import IncompleteRead
from io import BytesIO
from pathlib import Path
from urllib.error import URLError
from urllib.response import addinfourl
from urllib.request import HTTPSHandler, ProxyHandler, build_opener
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import enrich
import library_sync
import render

SECTION = "https://redico.ru/produkciya/food/"
CARD = SECTION + "mineralnaya-voda/"
OTHER_CARD = SECTION + "ryba/"
DESCRIPTION = "Сведения о составе продукции и документах, необходимых для оценки соответствия."


def document(head="", title="Питьевая вода", heading="Декларация на питьевую воду"):
    return (
        f'<html><head><title>{title}</title><meta name="description" content="{DESCRIPTION}">'
        f'{head}</head><body><h1>{heading}</h1></body></html>'
    )


def reply(status=200, *, headers=(), body=None):
    fields = Message()
    fields["Content-Type"] = "text/html; charset=utf-8"
    for name, value in headers:
        if name.lower() == "content-type":
            del fields["Content-Type"]
        fields[name] = value
    if body is None:
        body = document()
    return status, fields, body.encode("utf-8") if isinstance(body, str) else body


class FixtureHTTPS(HTTPSHandler):
    def __init__(self, replies):
        self.replies = replies
        self.requested = []

    def https_open(self, request):
        url = request.full_url
        self.requested.append(url)
        code, headers, body = self.replies[url]
        response = addinfourl(BytesIO(body), headers, url, code)
        response.msg = HTTPStatus(code).phrase
        return response


class ProductTests(unittest.TestCase):
    def test_description_with_identifier_uses_clean_lead_from_same_response(self):
        body = document().replace(DESCRIPTION, "Уточните код продукции 1234567890 по документам.")
        body = body.replace("</body>", '<main><section class="gt-hero"><aside><p>Стоимость и сроки работ рассчитываются отдельно.</p></aside><p>'
                            + DESCRIPTION + '</p></section></main></body>')
        self.assertEqual(self.fetch({CARD: reply(body=body)})["summary"], DESCRIPTION)
        self.assertEqual(self.transport.requested, [CARD])

    def test_no_contact_data_or_other_product_schema_as_fallback(self):
        schema = ('<script type="application/ld+json">{"@type":"Product","url":"' + OTHER_CARD
                  + '","description":"' + DESCRIPTION + '"}</script>')
        body = document(schema).replace(DESCRIPTION, "Пишите нам по адресу contact@example.org", 1)
        self.assertEqual(self.fetch({CARD: reply(body=body)})["summary"], "")

    def fetch(self, replies, url=CARD):
        self.transport = FixtureHTTPS(replies)
        with patch.object(enrich, "time") as clock, patch.object(
            enrich, "build_opener",
            side_effect=lambda *handlers: build_opener(ProxyHandler({}), self.transport, *handlers),
        ):
            item = enrich.product(url)
            self.sleeps = clock.sleep.call_count
            return item

    def test_equivalent_redirect_and_relative_canonical(self):
        without_slash = CARD.removesuffix("/")
        pages = {
            without_slash: reply(308, headers=[("Location", "/produkciya/food/mineralnaya-voda/")]),
            CARD: reply(
                headers=[("Link", f'<{without_slash}>; rel="canonical"')],
                body=document('<base href="../"><link rel="CANONICAL" href="mineralnaya-voda">'),
            ),
        }
        self.assertEqual(self.fetch(pages, without_slash)["summary"], DESCRIPTION)
        self.assertEqual(self.transport.requested, [without_slash, CARD])
        self.assertEqual(self.sleeps, 1)

    def test_redirect_to_other_host_product_or_listing_is_never_requested(self):
        for target in ("https://example.com/product/", "http://redico.ru/produkciya/food/mineralnaya-voda/",
                       OTHER_CARD, SECTION, CARD + "?variant=other"):
            with self.subTest(target=target):
                with self.assertRaises(enrich.ProductRejected) as caught:
                    self.fetch({CARD: reply(302, headers=[("Location", target)])})
                self.assertEqual(caught.exception.reason, "redirect_target")
                self.assertEqual(self.transport.requested, [CARD])

    def test_redirect_without_location_and_loop(self):
        with self.assertRaises(enrich.ProductRejected) as caught:
            self.fetch({CARD: reply(301)})
        self.assertEqual(caught.exception.reason, "redirect_missing_location")
        without_slash = CARD.removesuffix("/")
        with self.assertRaises(enrich.ProductRejected) as caught:
            self.fetch({
                CARD: reply(301, headers=[("Location", without_slash)]),
                without_slash: reply(301, headers=[("Location", CARD)]),
            })
        self.assertEqual(caught.exception.reason, "redirect_loop_or_limit")
        self.assertEqual(self.transport.requested, [CARD, without_slash])

    def test_http_status_is_preserved_and_errors_do_not_become_cards(self):
        for status in (204, 401, 403, 404, 408, 410, 429, 500, 503, 504):
            with self.subTest(status=status), self.assertRaises(enrich.ProductRejected) as caught:
                self.fetch({CARD: reply(status, headers=[("Retry-After", "180")])})
            self.assertEqual(caught.exception.reason, f"http_{status}")
            self.assertEqual(caught.exception.status, status)
            self.assertEqual(caught.exception.retry_after, "180")

    def test_redirect_retry_after_defers_only_this_target(self):
        with self.assertRaises(enrich.ProductRejected) as caught:
            self.fetch({CARD: reply(302, headers=[
                ("Location", CARD.removesuffix("/")), ("Retry-After", "180"),
            ])})
        self.assertEqual(caught.exception.reason, "redirect_retry_after")
        self.assertEqual(self.transport.requested, [CARD])

    def test_checks_conflicting_html_and_http_canonicals(self):
        cases = [
            (reply(body=document(f'<link rel="canonical" href="{CARD}">'
                                 f'<link rel="canonical" href="{OTHER_CARD}">')), "canonical_html"),
            (reply(headers=[("Link", f'<{CARD}>; rel=alternate; title="a, b", '
                            f'<{OTHER_CARD}>; rel=canonical')]), "canonical_header"),
        ]
        for response, reason in cases:
            with self.subTest(reason=reason), self.assertRaises(enrich.ProductRejected) as caught:
                self.fetch({CARD: response})
            self.assertEqual(caught.exception.reason, reason)
            self.assertEqual(caught.exception.detail, OTHER_CARD)

    def test_ignores_noncanonical_links(self):
        links = f'<{OTHER_CARD}>; rel=alternate; title="example, rel=canonical"'
        body = document('<link rel="stylesheet" href="/style.css">')
        self.assertEqual(self.fetch({CARD: reply(headers=[("Link", links)], body=body)})["summary"], DESCRIPTION)

    def test_noindex_meta_and_headers_with_multiple_rules(self):
        cases = [
            (reply(body=document('<meta name="robots" content="index, follow">'
                                 '<meta name="ROBOTS" content="noindex">')), "noindex_meta"),
            (reply(body=document('<meta name="yandex" content="none">')), "noindex_meta"),
            (reply(headers=[("X-Robots-Tag", "index"), ("X-Robots-Tag", "googlebot: NoIndex")]),
             "noindex_header"),
            (reply(headers=[("X-Robots-Tag", "none, nosnippet")]), "noindex_header"),
        ]
        for response, reason in cases:
            with self.subTest(reason=reason), self.assertRaises(enrich.ProductRejected) as caught:
                self.fetch({CARD: response})
            self.assertEqual(caught.exception.reason, reason)

    def test_checks_response_type_encoding_and_soft_errors(self):
        cases = [
            (reply(headers=[("Content-Type", "application/json")]), "content_type"),
            (reply(body=b"\xff"), "invalid_encoding"),
            (reply(body=document(title="Страница не найдена")), "soft_error_page"),
            (reply(body=document(title="404 Not Found | REDICO")), "soft_error_page"),
            (reply(body=document(heading="")), "invalid_h1"),
        ]
        for response, reason in cases:
            with self.subTest(reason=reason), self.assertRaises(enrich.ProductRejected) as caught:
                self.fetch({CARD: response})
            self.assertEqual(caught.exception.reason, reason)
        with patch.object(enrich, "MAX_BYTES", 10), self.assertRaises(enrich.ProductRejected) as caught:
            self.fetch({CARD: reply()})
        self.assertEqual(caught.exception.reason, "response_too_large")
        encoded = reply(headers=[("Content-Type", "text/html; charset=windows-1251")],
                        body=document().encode("cp1251"))
        self.assertEqual(self.fetch({CARD: encoded})["summary"], DESCRIPTION)


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.root / "data").mkdir()
        (self.root / "products").mkdir()
        for module in (enrich, library_sync, render):
            self.enterContext(patch.object(module, "ROOT", self.root))
        self.enterContext(patch.object(enrich.time, "sleep"))
        self.enterContext(patch.dict(os.environ, {"GITHUB_RUN_ID": "local-check"}))
        self.now = datetime(2026, 12, 20, 10, 30, tzinfo=timezone.utc)
        clock = self.enterContext(patch.object(enrich, "datetime", wraps=datetime))
        clock.now.side_effect = lambda zone: self.now.astimezone(zone)
        self.existing = {
            "title": "Сохранённая карточка",
            "summary": "Аннотация, опубликованная до сбоя.",
            "observed_on": "2026-12-18",
        }
        self.new = {"title": "Новая карточка", "summary": DESCRIPTION}
        render.dump("product-pages", {CARD: self.existing})
        render.dump("product-retry", {})
        render.dump("product-last-batch", [dict(url=CARD, **self.existing)])
        self.previous = {
            "updated_at": "2026-12-17T23:09:54+00:00", "workflow_run_id": "previous",
            "batch": 1, "batch_with_summary": 1, "total": 1, "remaining": 0, "retry": 0,
        }
        render.dump("product-progress", self.previous)
        for name in ("README.md", "llms.txt"):
            (self.root / name).write_text("- [Товарные карточки](products/README.md)\n", encoding="utf-8")
        (self.root / "products/latest.md").write_text("Опубликованная партия\n", encoding="utf-8")
        self.fetch = self.enterContext(patch.object(enrich, "product"))

    def directory(self, *urls):
        render.dump("directory", [
            {"url": url, "section": "products", "in_library": False} for url in (CARD, *urls)
        ])
        render.dump("hubs", [])

    def run_import(self):
        with self.assertLogs(enrich.LOG, level="INFO") as logs:
            enrich.run()
        return "\n".join(logs.output)

    def test_empty_batch_persists_retry_without_replacing_prior_publication(self):
        last_good_paths = [
            self.root / "data" / f"product-{name}.json" for name in ("pages", "progress", "last-batch")
        ] + [self.root / "products/latest.md"]
        snapshot = {path: path.read_bytes() for path in last_good_paths}
        later = SECTION + "zamorozhennaya-ryba/"
        self.directory(OTHER_CARD, later)
        render.dump("product-retry", {OTHER_CARD: "2026-12-20", later: "2026-12-21"})
        self.fetch.side_effect = enrich.ProductRejected("noindex_header", status=200)

        log = self.run_import()

        self.fetch.assert_called_once_with(OTHER_CARD)
        self.assertEqual(render.read("product-retry"), {OTHER_CARD: "2026-12-27", later: "2026-12-21"})
        self.assertEqual({path: path.read_bytes() for path in last_good_paths}, snapshot)
        self.assertIn(f"url={OTHER_CARD} status=200 reason=noindex_header", log)
        self.assertIn("checked=1 added=0", log)
        self.fetch.reset_mock()
        self.run_import()
        self.fetch.assert_not_called()

    def test_six_page_rejections_do_not_block_the_valid_card(self):
        rejected = [SECTION + f"broken-{i}/" for i in range(6)]
        self.directory(*rejected, OTHER_CARD)
        self.fetch.side_effect = [enrich.ProductRejected("http_404", status=404)] * 6 + [self.new]

        log = self.run_import()

        self.assertEqual(self.fetch.call_count, 7)
        self.assertEqual(render.read("product-retry"), {url: "2026-12-27" for url in rejected})
        self.assertEqual(render.read("product-pages"), {
            CARD: self.existing, OTHER_CARD: dict(self.new, observed_on="2026-12-20"),
        })
        self.assertEqual(render.read("product-progress")["batch_with_summary"], 1)
        self.assertEqual(render.read("product-last-batch")[0]["url"], OTHER_CARD)
        self.assertIn("previous", render.read("product-history"))
        self.assertIn("checked=7 added=1", log)

    def test_rate_limit_persists_cooldown_and_recovers_in_later_run(self):
        later = SECTION + "zamorozhennaya-ryba/"
        self.directory(OTHER_CARD, later)
        self.fetch.side_effect = enrich.ProductRejected("http_429", status=429, retry_after="7200")
        self.run_import()
        self.fetch.assert_called_once_with(OTHER_CARD)
        retry_at = (self.now + timedelta(hours=2)).isoformat()
        self.assertEqual(render.read("product-retry"), {OTHER_CARD: retry_at})
        self.assertEqual(render.read("product-backoff"), {"not_before": retry_at, "reason": "http_429"})

        self.now += timedelta(hours=1)
        self.fetch.reset_mock()
        log = self.run_import()
        self.fetch.assert_not_called()
        self.assertIn("stop=origin_backoff", log)
        self.assertEqual(render.read("product-pages"), {CARD: self.existing})

        self.now += timedelta(hours=1)
        self.fetch.side_effect = None
        self.fetch.return_value = self.new
        self.run_import()
        self.assertEqual([call.args[0] for call in self.fetch.call_args_list], [later, OTHER_CARD])
        self.assertEqual(render.read("product-retry"), {})
        self.assertEqual(render.read("product-backoff"), {})
        self.assertEqual(render.read("product-pages")[CARD], self.existing)

    def test_server_backoff_uses_http_date(self):
        retry_at = self.now + timedelta(hours=3)
        self.directory(OTHER_CARD)
        self.fetch.side_effect = enrich.ProductRejected("http_503", status=503, retry_after=format_datetime(retry_at))
        self.run_import()
        self.assertEqual(render.read("product-backoff"), {"not_before": retry_at.isoformat(), "reason": "http_503"})

    def test_forbidden_url_does_not_permanently_block_other_cards(self):
        later = SECTION + "zamorozhennaya-ryba/"
        self.directory(OTHER_CARD, later)
        self.fetch.side_effect = enrich.ProductRejected("http_403", status=403)
        self.run_import()
        self.fetch.assert_called_once_with(OTHER_CARD)
        self.now += timedelta(hours=2)
        self.fetch.reset_mock()
        self.fetch.side_effect = None
        self.fetch.return_value = self.new
        self.run_import()
        self.fetch.assert_called_once_with(later)
        self.assertIn(OTHER_CARD, render.read("product-retry"))
        self.assertIn(later, render.read("product-pages"))

    def test_timeout_and_server_failures_stop_after_three_in_a_row(self):
        candidates = [SECTION + f"pending-{i}/" for i in range(4)]
        self.directory(*candidates)
        self.fetch.side_effect = [URLError(TimeoutError()), IncompleteRead(b""),
                                  enrich.ProductRejected("http_502", status=502)]
        log = self.run_import()
        self.assertEqual(set(render.read("product-retry")), set(candidates[:3]))
        self.assertIn("reason=timeout", log)
        self.assertIn("reason=transport_error", log)
        self.assertIn("stop=origin_backoff", log)

    def test_success_resets_the_transient_failure_count(self):
        candidates = [SECTION + f"pending-{i}/" for i in range(5)]
        self.directory(*candidates)
        transient = enrich.ProductRejected("http_504", status=504)
        self.fetch.side_effect = [transient, self.new, transient, transient, self.new]
        log = self.run_import()
        self.assertEqual(self.fetch.call_count, 5)
        self.assertEqual(set(render.read("product-retry")), {candidates[0], candidates[2], candidates[3]})
        self.assertIn("stop=queue_exhausted", log)

    def test_request_limit_leaves_unchecked_pages_for_the_next_run(self):
        candidates = [SECTION + f"pending-{i}/" for i in range(4)]
        self.directory(*candidates)
        self.fetch.side_effect = enrich.ProductRejected("http_404", status=404)
        with patch.object(enrich, "BATCH_SIZE", 2):
            log = self.run_import()
        self.assertIn("stop=batch_limit", log)
        self.assertEqual(set(render.read("product-retry")), set(candidates[:2]))
        self.fetch.reset_mock()
        self.run_import()
        self.assertEqual([call.args[0] for call in self.fetch.call_args_list], candidates[2:])

    def test_missing_published_data_is_a_real_error(self):
        self.directory(OTHER_CARD)
        (self.root / "data/product-pages.json").unlink()
        with self.assertRaises(FileNotFoundError):
            enrich.run()
        self.fetch.assert_not_called()

    def test_fill_only_missing_summary_without_counting_a_new_card(self):
        self.directory(OTHER_CARD)
        blank = dict(self.existing, summary="", note="keep")
        render.dump("product-pages", {CARD: self.existing, OTHER_CARD: blank})
        self.fetch.return_value = self.new
        log = self.run_import()
        self.fetch.assert_called_once_with(OTHER_CARD)
        self.assertEqual(render.read("product-pages"), {
            CARD: self.existing, OTHER_CARD: dict(blank, summary=DESCRIPTION, observed_on="2026-12-20"),
        })
        stats = render.read("product-progress")
        self.assertEqual((stats["batch"], stats["batch_backfilled"], stats["target_without_summary"]), (0, 1, 0))
        self.assertIn("backfilled=1 pending=0", log)
        self.fetch.reset_mock()
        self.run_import()
        self.fetch.assert_not_called()

    def test_empty_summary_gets_a_delayed_retry_even_after_initial_add(self):
        self.directory(OTHER_CARD)
        self.fetch.return_value = dict(self.new, summary="")
        self.run_import()
        self.assertEqual(render.read("product-retry"), {OTHER_CARD: "2026-12-27"})
        self.assertEqual(render.read("product-progress")["target_without_summary"], 1)
        self.fetch.reset_mock()
        self.run_import()
        self.fetch.assert_not_called()
        self.now += timedelta(days=7)
        self.fetch.return_value = self.new
        self.run_import()
        self.fetch.assert_called_once_with(OTHER_CARD)
        self.assertEqual(render.read("product-retry"), {})
        self.assertEqual(render.read("product-pages")[OTHER_CARD]["summary"], DESCRIPTION)

    def test_new_card_first_and_never_request_cards_outside_active_queue(self):
        self.directory(OTHER_CARD)
        excluded = SECTION + "archive/"
        blank = dict(self.existing, summary="")
        render.dump("product-pages", {CARD: blank, excluded: blank})
        self.fetch.return_value = self.new
        with patch.object(enrich, "BATCH_SIZE", 1):
            self.run_import()
        self.fetch.assert_called_once_with(OTHER_CARD)
        self.fetch.reset_mock()
        self.fetch.side_effect = enrich.ProductRejected("http_429", status=429, retry_after="3600")
        self.run_import()
        self.fetch.assert_called_once_with(CARD)
        self.assertEqual(render.read("product-pages")[CARD], blank)
        self.assertEqual(render.read("product-pages")[excluded], blank)
        self.assertEqual(render.read("product-backoff")["reason"], "http_429")


if __name__ == "__main__":
    unittest.main()

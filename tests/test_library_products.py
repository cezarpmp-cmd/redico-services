"""Public product admission and coverage regression tests, entirely offline."""
from datetime import date, timedelta
from email.message import Message
from pathlib import Path
import json
import re
import sys
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from discover import category, include_map
from library_products import ProductRetry, Products, product_key, product_queue, ROOT as PRODUCTS
from library_sources import PublicSite, Unavailable, parse_page, public_url
from library_sync import HOME, build_library, checked_summary, clean, extract, original_rows, statistics, validate_directory
from render import read, ROOT

DAY = date(2026, 12, 30)
P = PRODUCTS + "cosm/mylo/"
Q = PRODUCTS + "tools/instrument/"
TEXT = "Для туалетного мыла укажите возраст пользователя, состав основы и назначение каждого артикула."
RAW = "\n".join(f"- [Статья {i}]({HOME}article-{i}/): {TEXT}" for i in range(100))


def card(title="Мыло для рук", summary=TEXT, **kwargs):
    return {"title": title, "summary": summary, "observed_on": DAY.isoformat(), **kwargs}


def directory(*urls):
    return [{"section": "products", "url": url, "in_library": True} for url in urls]


def build(urls, cards, previous=(), reviewed=None, load=None, limit=0, raw=RAW):
    return build_library(raw, [], [], cards, previous, load, limit, DAY, directory=directory(*urls),
                         reviewed=reviewed, offline=load is None)


def html_page(url, canonical=True):
    link = f'<link rel="canonical" href="{url}">' if canonical else ""
    html = f'<html><head>{link}<meta name="description" content="{TEXT}"></head><body><h1>Мыло для рук</h1></body></html>'
    return parse_page(url, html, url), html


class AdmissionTests(unittest.TestCase):
    def test_exact_join_and_alias_dedup_without_network(self):
        variant = "http://www.redico.ru/produkciya/cosm/mylo?utm_source=a#info"
        rows, run = build([variant, P], {P: card(), Q: card()})
        added = {r["url"]: r for r in rows if r["section"] == "produkciya"}
        self.assertEqual(set(added), {P})
        self.assertEqual(added[P]["summary_source_url"], P)
        self.assertEqual(added[P]["summary_source_kind"], "product_snapshot")
        self.assertEqual(added[P]["summary_observed_on"], DAY.isoformat())
        self.assertEqual(run["products_after"]["snapshots_outside_catalog"], 1)
        self.assertEqual(run["products_after"]["coverage_percent"], 100)
        self.assertEqual(build([P], {P: card(), Q: card()}, rows)[0], rows)

    def test_second_run_is_byte_stable(self):
        rows, _ = build([P, Q], {P: card()})
        replay, _ = build([P, Q], {P: card()}, rows)
        self.assertEqual(json.dumps(rows, ensure_ascii=False), json.dumps(replay, ensure_ascii=False))

    def test_title_conflict_requires_page_verification(self):
        index = directory(P)
        index[0]["title"] = "Другой товар"
        products = Products(index, {P: card()}, {}, {}, DAY, clean, checked_summary)
        products.merge({}, {})
        self.assertEqual(products.pending, {P: "title_mismatch"})

    def test_offline_never_calls_the_page_loader(self):
        load = Mock(side_effect=AssertionError("network"))
        rows, _ = build_library(RAW, [], [], {P: card()}, [], load, 40, DAY, directory=directory(P, Q), offline=True)
        load.assert_not_called()
        self.assertIn(P, {r["url"] for r in rows})

    def test_conflict_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            build([P], {P: card(), P + "#variant": card("Другой продукт")})

    def test_stops_empty_repeated_truncated_stale_private_or_wrong_content(self):
        for bad in (card(summary=""), card(summary=TEXT + " Но при…"), card(summary=TEXT + " 12 000 ₽."),
                    card(summary=TEXT + " example@example.org."), card(summary=TEXT + " ИНН 1234567890."),
                    card(summary="Мыло. УТОЧНИТЕ: нужна ли декларация? Какие требования действуют для модели."),
                    card(title="404 Not Found"), card(canonical=Q), card(status=404), card(noindex=True),
                    card(robots="none"), card(final_url=Q), card(url=Q), card(http_status=503),
                    card(observed_on="2025-01-02"), card(observed_on="2099-01-02"), card(observed_on=None)):
            with self.subTest(bad=bad):
                rows, run = build([P], {P: bad}, raw=RAW + f"\n- [Мыло для рук]({P})")
                self.assertNotIn(P, {r["url"] for r in rows})
                self.assertEqual(run["products_after"]["missing"], 1)
                self.assertEqual(sum(run["products_after"]["pending_by_reason"].values()), 1)
        for texts in [(TEXT, TEXT), ("Мыло. " + TEXT, "Крем. " + TEXT)]:
            _, run = build([P, Q], {P: card("Мыло", texts[0]), Q: card("Крем", texts[1])})
            self.assertEqual(run["products_after"]["pending_by_reason"], {"duplicate": 2})

    def test_preserves_previous_and_never_uses_an_unrelated_snapshot(self):
        old = dict(url=P, section="produkciya", **card())
        rows, run = build([P, Q], {P: card(summary=TEXT + " Новые данные.")}, [old])
        self.assertEqual({r["url"]: r for r in rows}[P]["summary"], TEXT)
        self.assertEqual(run["products_after"]["pending_by_reason"], {"no_snapshot": 1})
        self.assertNotIn(Q, {r["url"] for r in rows})

    def test_explicit_migration_requires_verified_replacement(self):
        old = dict(url=Q, section="produkciya", **card("Старая карточка", "Старая аннотация о товаре."))
        rows, run = build([P, Q], {}, [old], {P: card(replaces=Q)})
        self.assertEqual({r["url"] for r in rows if r["section"] == "produkciya"}, {P})
        self.assertEqual(run["products_after"]["catalog"], 1)
        rows, run = build([P, Q], {}, [old], {P: card(replaces=Q, observed_on="2025-01-02")})
        self.assertIn(Q, {r["url"] for r in rows})
        self.assertEqual(run["products_after"]["missing"], 1)

    def test_catches_silent_loss(self):
        products = Products(directory(P), {P: card()}, {}, {}, DAY, clean, checked_summary)
        rows = {}
        products.merge(rows, {})
        del rows[P]
        with self.assertRaisesRegex(ValueError, "coverage"):
            products.validate(rows, {})

    def test_incomplete_or_duplicate_denominator_fails_before_publication(self):
        validate_directory(directory(P, Q), 2, 2)
        for rows, expected, last in ((directory(P), 2, 2), (directory(P, P), 2, 2), (directory(P), 1, 2)):
            with self.assertRaisesRegex(ValueError, "directory"):
                validate_directory(rows, expected, last)

    def test_recovery_limit_and_source_do_not_depend_on_success_count(self):
        urls = [PRODUCTS + f"cosm/item-{i}/" for i in range(25)]
        calls = []

        def lookup(url):
            if url in urls:
                calls.append(url)
            raise Unavailable("http_404")

        rows, run = build(urls, {}, load=lookup, limit=40)
        self.assertEqual(len(set(calls)), 20)
        self.assertEqual(run["products_after"]["missing"], 25)
        self.assertFalse(set(urls) & {r["url"] for r in rows})

    def test_long_delay_can_resolve_a_reviewed_move_from_a_live_page(self):
        old = dict(url=Q, section="produkciya", **card("Старая карточка", "Старая аннотация о товаре."))

        def lookup(url):
            if url == P:
                return html_page(P)
            raise Unavailable("http_404")

        rows, _ = build([P, Q], {}, [old], {P: card(replaces=Q, observed_on="2025-01-02")}, lookup, 1)
        self.assertEqual([r["url"] for r in rows if r["section"] == "produkciya"], [P])

    def test_valid_slugs_without_opening_private_or_registry_paths(self):
        for path in ("sport/raketka-dlya-badmintona/", "sport/volany-dlya-badmintona/", "sgr/5-gidroksitriptofan/"):
            self.assertEqual(product_key(PRODUCTS + path), PRODUCTS + path)
        for path in ("wp-admin/", "admin/", "admin-panel/", "sgr/123/", "private/", "account/", "user/"):
            self.assertIsNone(public_url(HOME + path))
        for url in (PRODUCTS + "cosm/page/2/", "https://example.com/produkciya/cosm/", HOME + "uslugi/", P + "?p=1"):
            self.assertIsNone(product_key(url))
        self.assertTrue(include_map(HOME + "redico-coverage-registry-products-sitemap.xml"))
        self.assertFalse(include_map(HOME + "registry-sitemap.xml"))
        self.assertIsNone(category(HOME + "reestr-sertifikatov/deklaraciya/123/"))

    def test_feed_navigation_and_id_terms(self):
        rows = extract(f"- [Компания]({HOME}istoriya/) · [Реквизиты]({HOME}rekvizity/) · [Карта]({HOME}llms.txt)")
        self.assertEqual(set(rows), {HOME + "istoriya/", HOME + "rekvizity/"})
        self.assertTrue(clean("Как отличить ИНН от ОГРН"))
        self.assertFalse(clean("ИНН 1234567890"))

    def test_priority_and_nonpriority_both_progress(self):
        featured = PRODUCTS + "tools/new/"
        order = list(product_queue([Q, P, featured, PRODUCTS + "light/dress/"], {featured}, DAY))
        self.assertEqual(order[0], featured)
        self.assertIn(P, order[:3])
        self.assertEqual(order[3], Q)

    def test_page_recovery_requires_canonical_and_respects_limits(self):
        for valid in (False, True):
            calls = []
            def lookup(url):
                if url not in (P, Q):
                    raise Unavailable("http_404")
                calls.append(url)
                return html_page(url, valid)
            rows, run = build([P, Q], {}, load=lookup, limit=1)
            self.assertEqual(calls, [P])
            self.assertEqual(P in {r["url"] for r in rows}, valid)
            self.assertEqual(run["products_after"]["missing"], 2 - int(valid))
        def stop(url):
            if url not in (P, Q):
                raise Unavailable("http_404")
            raise Unavailable("http_429", stop=True)
        _, run = build([P, Q], {}, load=stop, limit=50)
        self.assertEqual(run["product_lookups"], 1)

    def test_global_budget_and_http_backoff(self):
        for code in (403, 429, 500, 502, 503, 504):
            site = PublicSite()
            site.opener = Mock()
            site.opener.open.side_effect = HTTPError(P, code, "busy", {}, None)
            with self.assertRaises(Unavailable) as err:
                site.page(P)
            self.assertTrue(err.exception.stop)
            with self.assertRaisesRegex(Unavailable, "site_backoff"):
                site.page(Q)
            self.assertEqual(site.opener.open.call_count, 1)
        site = PublicSite()
        site.remaining = 0
        site.opener = Mock()
        with self.assertRaisesRegex(Unavailable, "request_budget"):
            site.page(P)
        site.opener.open.assert_not_called()

    def test_rejects_header_conflict_even_with_html_canonical(self):
        site = PublicSite()
        site.opener = Mock()
        response = Mock(status=200, headers=Message())
        response.headers["Content-Type"] = "text/html"
        response.headers["Link"] = f'<{Q}>; rel="canonical"'
        response.geturl.return_value = P
        site.opener.open.return_value.__enter__ = Mock(return_value=response)
        site.opener.open.return_value.__exit__ = Mock(return_value=False)
        with self.assertRaisesRegex(Unavailable, "different_canonical"):
            site.page(P)

    def test_preserves_live_base_and_noindex_none_rules(self):
        for tag in ('<base href="https://example.com/">', '<meta name="robots" content="none">'):
            html = f'<head>{tag}<link rel="canonical" href="/produkciya/cosm/mylo/"></head><h1>Мыло</h1>'
            with self.assertRaises(Unavailable):
                parse_page(P, html, P)


class ProductRetryTests(unittest.TestCase):
    def replay(self, state, lookup, *, urls=(P, Q), day=DAY, limit=1, hubs=()):
        def load(url):
            if url not in urls:
                raise Unavailable("http_404")
            return lookup(url)

        return build_library(RAW, [], hubs, {}, [], load, limit, day,
                             directory=directory(*urls), product_retry=state)

    def test_featured_rejection_yields_slot_for_seven_calendar_days(self):
        state = ProductRetry({})
        hubs = [{"url": PRODUCTS + "tools/", "name": "Инструменты", "product_urls": [Q]}]
        lookup = Mock(side_effect=Unavailable("http_404"))
        self.replay(state, lookup, hubs=hubs)
        lookup.assert_called_once_with(Q)
        self.assertEqual(state.attempts, {Q: DAY.isoformat()})
        lookup.reset_mock()
        _, run = self.replay(state, lookup, hubs=hubs)
        lookup.assert_called_once_with(P)
        self.assertEqual(run["product_lookups_deferred"], 1)
        lookup.reset_mock()
        self.replay(state, lookup, day=DAY + timedelta(days=6), hubs=hubs)
        lookup.assert_not_called()
        self.replay(state, lookup, day=DAY + timedelta(days=7), hubs=hubs)
        lookup.assert_called_once_with(Q)
        self.assertEqual(state.attempts, {Q: "2027-01-06"})

    def test_no_usable_description_is_deferred_but_success_is_not(self):
        state = ProductRetry({})
        rows, run = self.replay(state, lambda u: html_page(u, canonical=u == Q), limit=2)
        self.assertEqual({r["url"] for r in rows if r["section"] == "produkciya"}, {Q})
        self.assertEqual(state.attempts, {P: DAY.isoformat()})
        self.assertEqual(run["product_lookups_postponed"], 1)

    def test_stops_and_transient_failures_never_defer_unseen_or_failed_urls(self):
        for reason, stop in [("http_404", True), ("http_429", True), ("site_backoff", True),
                             ("request_failed", True), ("time_budget", True), ("request_budget", True),
                             ("request_failed", False), ("http_408", False), ("http_503", False)]:
            with self.subTest(reason=reason, stop=stop):
                state = ProductRetry({})
                lookup = Mock(side_effect=Unavailable(reason, stop=stop))
                self.replay(state, lookup, limit=2)
                self.assertEqual(state.attempts, {})
                self.assertEqual(lookup.call_count, 1 if stop else 2)

    def test_backoff_retains_only_prior_permanent_failures(self):
        state = ProductRetry({})
        lookup = Mock(side_effect=[Unavailable("noindex"), Unavailable("request_failed", stop=True)])
        self.replay(state, lookup, limit=2)
        self.assertEqual(state.attempts, {P: DAY.isoformat()})

    def test_only_twenty_attempts_even_when_many_urls_are_deferred(self):
        urls = [PRODUCTS + f"cosm/item-{i}/" for i in range(45)]
        state = ProductRetry({})
        lookup = Mock(side_effect=Unavailable("different_canonical"))
        for n in (20, 40, 45, 45):
            self.replay(state, lookup, urls=urls, limit=40)
            self.assertEqual(len(state.attempts), n)
            self.assertEqual(lookup.call_count, n)
        self.assertEqual({c.args[0] for c in lookup.call_args_list}, set(urls))

    def test_offline_cards_and_reviews_override_cooldown_without_new_attempts(self):
        for field in ("snapshot", "reviewed"):
            with self.subTest(field=field):
                removed = PRODUCTS + "cosm/gone/"
                stale = PRODUCTS + "cosm/stale/"
                state = ProductRetry({P: DAY.isoformat(), Q: DAY.isoformat(), removed: DAY.isoformat(),
                                      stale: (DAY - timedelta(days=7)).isoformat()})
                load = Mock(side_effect=AssertionError("network"))
                rows, _ = build_library(RAW, [], [], {P: card()} if field == "snapshot" else {}, [], load, 40,
                                        DAY, directory=directory(P, Q, stale), offline=True, product_retry=state,
                                        reviewed={P: card()} if field == "reviewed" else {})
                load.assert_not_called()
                self.assertIn(P, {r["url"] for r in rows})
                self.assertEqual(state.attempts, {Q: DAY.isoformat()})

    def test_wrong_retry_file_is_rejected(self):
        for state in [None, [], {P: None}, {P: "2026-02-31"}, {P: "20261229"},
                      {P + "?utm_medium=test": DAY.isoformat()}, {HOME: DAY.isoformat()}]:
            with self.subTest(state=state), self.assertRaises(ValueError):
                ProductRetry(state)

    def test_dry_run_does_not_save_network_failures(self):
        import library_sync
        # Simulate the command-line boundary and test writes without touching the actual data.
        data = {"library-product-retry": {}, "library": [], "directory": directory(P),
                "library-stats": {}, "directory-stats": {"sections": {"products": 1}, "total": 1},
                "library-reviewed": {"products": {}, "pages": {}}, "services": [], "hubs": [], "product-pages": {}}
        site = Mock()
        site.feed.return_value = RAW
        site.page.side_effect = Unavailable("http_404")
        for args in (["--dry-run"], []):
            site.page.reset_mock()
            with patch.object(sys, "argv", ["library_sync.py", *args]), patch("builtins.print"), \
                    patch.object(library_sync, "PublicSite", return_value=site), \
                    patch.object(library_sync, "read", side_effect=data.__getitem__), \
                    patch.object(library_sync, "write_library") as write, patch.object(library_sync, "dump") as dump:
                library_sync.main()
            site.page.assert_any_call(P)
            self.assertEqual(data["library-product-retry"], {})
            if args:
                dump.assert_not_called()
                write.assert_not_called()
            else:
                write.assert_called_once()
                self.assertIn(("library-product-retry", {P: unittest.mock.ANY}),
                              [c.args for c in dump.call_args_list])


class DirectoryMembershipTests(unittest.TestCase):
    def test_exact_membership_preserves_metadata_and_is_idempotent(self):
        from library_sync import directory_membership
        directory_rows = directory(P, Q)
        directory_rows[0].update(in_library=False, title="Мыло")
        directory_rows.append({"url": HOME + "blog/", "section": "blog", "in_library": False})
        report = {"total": 3, "sections": {"products": 2, "blog": 1},
                  "additional": 2, "maps": ["original"], "topics": {"lab": 9}}
        library = [{"url": P}, {"url": HOME + "blog/"}]
        rows, stats = directory_membership(directory_rows, report, library)
        self.assertEqual([r["in_library"] for r in rows], [True, False, True])
        self.assertEqual(rows[0]["title"], "Мыло")
        self.assertFalse(directory_rows[0]["in_library"])
        self.assertEqual(stats, dict(report, additional=1))
        self.assertEqual(directory_membership(rows, stats, library), (rows, stats))

    def test_incomplete_or_duplicate_input_stops_publication(self):
        from library_sync import directory_membership
        report = {"total": 2, "sections": {"products": 2}}
        for rows, records in [(directory(P), [{"url": P}]), (directory(P, Q), []),
                              (directory(P, Q), [{"url": P}, {"url": P}])]:
            with self.assertRaises(ValueError):
                directory_membership(rows, report, records)


class RepositoryTests(unittest.TestCase):
    def test_product_library_matches_generated_files(self):
        rows = read("library")
        stats = read("library-stats")
        self.assertEqual(statistics(rows), {k: stats[k] for k in statistics(rows)})
        self.assertEqual(len(original_rows(rows)), len(rows))
        product_urls = [r["url"] for r in rows if r["section"] == "produkciya"]
        self.assertEqual(product_urls, [product_key(u) for u in product_urls])
        links = []
        for file in sorted((ROOT / "library").glob("produkciya-???.md")):
            links += re.findall(r"^## .*?\]\((https://redico[.]ru/[^)]+)\)", file.read_text(), re.M)
        self.assertEqual(links, product_urls)
        if "product_coverage" in stats:
            c = stats["product_coverage"]
            self.assertEqual(c["in_library"] + c["library_outside_catalog"], len(product_urls))
            self.assertEqual(c["in_library"] + c["missing"], c["catalog"])
            self.assertEqual(sum(c["pending_by_reason"].values()), c["missing"])

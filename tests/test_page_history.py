import copy
import csv
import io
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import sync_redico as sync
from page_history import REVIEW, change_kind, observe, summary
from restore_page_history import replay, snapshots
from render import read

URL = sync.HOME + "sgr/"
KEY = (REVIEW, None, URL)
FIRST = "2026-12-20"
LAST = "2026-12-27"


def html(extra="", tag="main"):
    return ('<html><head><title>REDICO</title></head><body>'
            f'<{tag}><h1>СГР</h1><p>' + "Условия оформления. " * 7 +
            f'</p>{extra}</{tag}></body></html>')


def page(extra="", tag="main"):
    return sync.snapshot(sync.parse(html(extra, tag)))


class Observations(unittest.TestCase):
    def setUp(self):
        self.pages = {}
        self.queue = {}

    def visit(self, extra, day=FIRST):
        observe(self.pages, self.queue, URL, page(extra), day)

    def test_baseline_and_repeated_checks(self):
        self.visit("A")
        self.visit("A")
        self.assertEqual(self.queue, {})
        self.assertNotIn("history", self.pages[URL])
        self.visit("B")
        old = copy.deepcopy((self.pages, self.queue))
        self.visit("B", LAST)
        self.assertEqual((self.pages, self.queue), old)

    def test_revert_and_two_changes_in_one_day(self):
        for text in ("A", "B", "A"):
            self.visit(text)
        self.visit("C", LAST)
        item = self.queue[KEY]
        self.assertEqual((item["first_observed_on"], item["last_observed_on"]), (FIRST, LAST))
        self.assertEqual((item["revision_count"], item["content_revision_count"]), (3, 3))
        self.assertEqual(self.pages[URL]["history"]["last_content_observed_on"], LAST)

    def test_manual_review_closure_preserves_history(self):
        self.visit("A")
        self.visit("B")
        del self.queue[KEY]
        self.visit("B", LAST)
        self.assertFalse(self.queue)
        self.visit("C", LAST)
        self.assertEqual(self.queue[KEY]["first_observed_on"], FIRST)
        self.assertEqual(self.queue[KEY]["revision_count"], 2)

    def test_title_and_h1_alone(self):
        before = page()
        for key in ("title", "h1"):
            with self.subTest(key=key):
                self.assertEqual(change_kind(before, {**before, key: "Новое"}), "content")

    def test_marked_dynamic_text_in_main_article_and_body(self):
        for tag in ("main", "article", "div"):
            for attr in ('role="timer"', 'class="x post-views-count"', 'data-redico-dynamic'):
                with self.subTest(tag=tag, attr=attr):
                    a, b = [page(f'<div {attr}><span>{n}</span></div>', tag) for n in (1, 2)]
                    self.assertNotEqual(a["sha256"], b["sha256"])
                    self.assertEqual(change_kind(a, b), "dynamic")

    def test_dynamic_change_does_not_open_or_refresh_review(self):
        timer = '<span role="timer">{}</span>'
        self.visit(timer.format(1))
        self.visit(timer.format(2))
        self.assertFalse(self.queue)
        self.visit("Цена 5000 ₽" + timer.format(3))
        pending = copy.deepcopy(self.queue)
        self.visit("Цена 5000 ₽" + timer.format(4), LAST)
        self.visit("Цена 5000 ₽" + timer.format(4), LAST)
        self.assertEqual(self.queue, pending)
        h = self.pages[URL]["history"]
        self.assertEqual((h["dynamic_change_count"], h["last_dynamic_on"]), (2, LAST))
        self.assertEqual((h["last_observed_on"], h["revision_count"]), (FIRST, 1))

    def test_prices_dates_regulations_and_mixed_changes(self):
        for text in ("5 500 ₽", "<time>01.01.2027</time>", "ТР ТС 007/2011",
                     '<span aria-live="polite">7 дней</span>',
                     '<div data-redico-dynamic="false">состав</div>'):
            with self.subTest(text=text):
                self.assertEqual(change_kind(page('<i role="timer">1</i>'),
                                             page(text + '<i role="timer">2</i>')), "content")

    def test_legacy_first_comparison_does_not_invent_edits(self):
        legacy = page("A")
        del legacy["content_sha256_v1"]
        self.pages[URL] = legacy
        self.visit("A")
        self.assertFalse(self.queue)
        self.assertEqual(change_kind(legacy, page("B")), "unclassified")
        self.assertEqual(change_kind(legacy, {**page("B"), "title": "СГР"}), "content")

    def test_legacy_pending_record_retains_earliest_evidence(self):
        legacy = page("A")
        del legacy["content_sha256_v1"]
        self.pages[URL] = legacy
        self.queue[KEY] = {"kind": REVIEW, "source_url": URL, "first_observed_on": FIRST}
        self.visit("B", LAST)
        self.assertEqual(self.queue[KEY]["first_observed_on"], FIRST)
        self.assertEqual(self.queue[KEY]["revision_count"], 2)
        self.assertEqual(self.queue[KEY]["content_revision_count"], 0)

    def test_homepage_not_added_to_detail_queue(self):
        for extra in ("A", "B"):
            observe(self.pages, self.queue, sync.HOME, page(extra), FIRST, review=False)
        self.assertFalse(self.queue)
        self.assertEqual(self.pages[sync.HOME]["history"]["revision_count"], 1)


class Recovery(unittest.TestCase):
    def test_dishes_replay_and_idempotence(self):
        url = sync.HOME + "enciklopediya-sertifikacii-produkcii/sgr-detskaya-posuda-i-izdeliya-po-uhodu/"
        versions = [("init", "2026-12-16", {"pages": {}, "review_queue": []})]
        tariff = {"kind": "tariff_scope_changed", "id": "test", "source_url": sync.HOME}
        for day, digest, heading in [(16, "a", "A"), (20, "b", "A"), (21, "c", "A"),
                                     (23, "d", "B"), (26, "d", "B"), (27, "e", "B")]:
            date = f"2026-12-{day}"
            p = {"title": heading, "h1": heading, "sha256": digest}
            queue = [{"kind": REVIEW, "source_url": url, "first_observed_on": date}] if day > 16 else []
            if day == 26:
                queue.append({"kind": "page_unavailable", "source_url": url})
            versions.append((str(day), date, {"pages": {url: p}, "review_queue": queue + [tariff]}))
        output = io.StringIO()
        state = replay(copy.deepcopy(versions), csv.writer(output))
        self.assertEqual(len(output.getvalue().splitlines()), 4)
        h = state["pages"][url]["history"]
        self.assertEqual((h["first_observed_on"], h["last_observed_on"]), (FIRST, LAST))
        self.assertEqual((h["revision_count"], h["content_revision_count"]), (4, 1))
        self.assertEqual(h["first_content_observed_on"], "2026-12-23")
        self.assertEqual(h["last_change_kind"], "unclassified")
        self.assertEqual(state["review_queue"][1], tariff)
        self.assertEqual(state["review_queue"][0], {"kind": REVIEW, "source_url": url, **summary(h)})
        again = replay(versions + [("migration", LAST, copy.deepcopy(state))])
        self.assertEqual(again, state)

    def test_replay_title_only_and_closed_queue(self):
        versions = [("init", FIRST, {"pages": {}, "review_queue": []})]
        for i, title in enumerate(("A", "B", "B")):
            p = {**page(), "title": title}
            versions.append((str(i), LAST, {"pages": {URL: p}, "review_queue": []}))
        state = replay(versions)
        self.assertEqual(state["review_queue"], [])
        self.assertEqual(state["pages"][URL]["history"]["content_revision_count"], 1)

    def test_replay_dynamic_then_editorial_with_observation_date(self):
        versions = [("init", FIRST, {"pages": {}, "review_queue": []})]
        pages, pending = {}, {}
        for i, text in enumerate(("A", "B", "C")):
            extra = f'<b role="timer">{text}</b>' + ("Изменение" if i == 2 else "")
            observe(pages, pending, URL, page(extra), FIRST)
            versions.append((str(i), LAST, {"pages": copy.deepcopy(pages),
                                            "review_queue": list(pending.values())}))
        state = replay(versions)
        self.assertEqual(pages, state["pages"])
        self.assertEqual(state["pages"][URL]["history"]["last_dynamic_on"], FIRST)
        self.assertEqual(state["review_queue"][0]["last_observed_on"], FIRST)

    def test_snapshot_queue_consistent_with_saved_history(self):
        data = read("site_snapshot")
        for item in data["review_queue"]:
            if item["kind"] == REVIEW:
                with self.subTest(url=item["source_url"]):
                    h = data["pages"][item["source_url"]]["history"]
                    self.assertLessEqual(h["first_observed_on"], h["last_observed_on"])
                    self.assertLessEqual(h["content_revision_count"], h["revision_count"])
                    self.assertGreater(h["revision_count"], 0)
                    self.assertEqual(summary(item), summary(h))

    def test_git_uses_moscow_day(self):
        empty = '{"pages": {}, "review_queue": []}'
        with patch("restore_page_history.git", side_effect=["false", "abc 75600", empty]):
            self.assertEqual(next(snapshots())[1], "1970-01-02")

    def test_refuse_incomplete_history(self):
        with patch("restore_page_history.git", return_value="true\n"), self.assertRaises(ValueError):
            list(snapshots())
        for versions in ([], [("late", LAST, {"pages": {URL: page()}, "review_queue": []})]):
            with self.assertRaises(ValueError):
                replay(versions)


class SyncIntegration(unittest.TestCase):
    def run_sync(self, details, dry=False):
        pages, pending = {}, {}
        for extra in ("A", "B"):
            observe(pages, pending, URL, page(extra), FIRST)
        state = {"pages": pages, "review_queue": list(pending.values())}
        data = {"site_snapshot": state, "services": [{"service_url": URL}], "hubs": [], "pricing": []}
        argv = ["sync_redico.py"] + (["--dry-run"] if dry else [])
        with (patch.object(sys, "argv", argv), patch.object(sync.time, "sleep"),
              patch.object(sys, "stdout", io.StringIO()),
              patch.object(sync, "read", side_effect=data.__getitem__),
              patch.object(sync, "fetch", side_effect=[html(), *details]),
              patch.object(sync, "reconcile", return_value=([], 0)),
              patch.object(sync, "dump") as dump, patch.object(sync, "render") as render):
            failed = all(isinstance(item, Exception) for item in details)
            if failed:
                with self.assertRaises(RuntimeError):
                    sync.main()
            else:
                sync.main()
            if dry or failed:
                dump.assert_not_called()
                render.assert_not_called()
                return
            render.assert_called_once_with()
            self.assertEqual(dump.call_args.args[0], "site_snapshot")
            return state, dump.call_args.args[1]

    def test_failed_page_in_partial_run(self):
        before, after = self.run_sync([OSError(), html()])
        self.assertEqual(before["pages"][URL], after["pages"][URL])
        self.assertIn(before["review_queue"][0], after["review_queue"])
        self.assertIn({"kind": "page_unavailable", "source_url": URL}, after["review_queue"])

    def test_successful_run_updates_existing_queue(self):
        _, after = self.run_sync([html("C"), html()])
        self.assertEqual(after["review_queue"][0]["first_observed_on"], FIRST)
        self.assertEqual(after["review_queue"][0]["revision_count"], 2)

    def test_backoff_preserves_earlier_observations(self):
        # The second target fails after the first page was fetched.
        error = sync.HTTPError(sync.CASES, 429, "backoff", {}, None)
        before, after = self.run_sync([html("B"), error])
        self.assertEqual(before["pages"][URL], after["pages"][URL])
        self.assertIn({"kind": "page_unavailable", "source_url": sync.CASES}, after["review_queue"])

    def test_dry_run_and_total_failure_no_writes(self):
        self.run_sync([html("C"), html()], dry=True)
        self.run_sync([OSError(), OSError()])

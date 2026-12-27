"""Per-URL change history, independent of the editorial queue."""
from datetime import timedelta, timezone

MSK = timezone(timedelta(hours=3))
REVIEW = "page_content_changed"
SUMMARY = ("first_observed_on", "last_observed_on", "revision_count",
           "content_revision_count", "last_change_kind")


def change_kind(previous, fresh):
    if previous is None:
        return None  # The first successful fetch is a baseline.
    if any(previous[key] != fresh[key] for key in ("title", "h1")):
        return "content"
    if previous["sha256"] == fresh["sha256"]:
        return None
    # Compare only fingerprints produced by the same filter version.
    key = "content_sha256_v1"
    if key not in previous or key not in fresh:
        return "unclassified"
    return "dynamic" if previous[key] == fresh[key] else "content"


def record(history, kind, day):
    if kind == "dynamic":
        history["dynamic_change_count"] = history.get("dynamic_change_count", 0) + 1
        history["last_dynamic_on"] = day
        return
    history.setdefault("first_observed_on", day)
    history["last_observed_on"] = day
    history["revision_count"] = history.get("revision_count", 0) + 1
    history.setdefault("content_revision_count", 0)
    history["last_change_kind"] = kind
    if kind == "content":
        history["content_revision_count"] += 1
        history.setdefault("first_content_observed_on", day)
        history["last_content_observed_on"] = day


def summary(history):
    return {key: history[key] for key in SUMMARY}


def observe(pages, pending, url, fresh, day, *, review=True):
    previous = pages.get(url)
    kind = change_kind(previous, fresh)
    history = dict(previous.get("history", {})) if previous else {}
    key = (REVIEW, None, url)
    item = pending.get(key)
    if item and "revision_count" not in history:
        # Legacy snapshot without a Git backfill: retain the one known event.
        record(history, "unclassified", item["first_observed_on"])
    if kind:
        record(history, kind, day)
    if history:
        fresh["history"] = history
    pages[url] = fresh
    if item or (review and kind in ("content", "unclassified")):
        pending[key] = {**(item or {}), "kind": REVIEW, "source_url": url, **summary(history)}

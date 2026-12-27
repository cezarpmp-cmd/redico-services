"""Replay committed page snapshots offline. Write only to stdout."""
import argparse
import csv
import io
import json
import subprocess
import sys
from datetime import datetime

from page_history import MSK, REVIEW, change_kind, record, summary
from render import ROOT

PATH = "data/site_snapshot.json"


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, encoding="utf-8")


def snapshots():
    if git("rev-parse", "--is-shallow-repository").strip() != "false":
        raise ValueError("A full Git history is required")
    log = git("log", "--first-parent", "--reverse", "--format=%H %ct", "HEAD", "--", PATH)
    for line in log.splitlines():
        sha, timestamp = line.split()
        day = datetime.fromtimestamp(int(timestamp), MSK).date().isoformat()
        yield sha, day, json.loads(git("show", f"{sha}:{PATH}"))


def replay(versions, events=None):
    """Count transitions, not commits, first fetches or repeated queue items."""
    previous = {}
    histories = {}
    latest = None
    for sha, day, state in versions:
        if latest is None and (state["pages"] or state["review_queue"]):
            raise ValueError("Missing initial empty REDICO snapshot")
        latest = state
        for url, page in state["pages"].items():
            old = previous.get(url)
            previous[url] = page
            kind = change_kind(old, page)
            if not kind:
                continue
            # Legacy snapshots predate reliable observation fields. New ones
            # carry the sync day even if a run crossed Moscow midnight.
            field = "last_dynamic_on" if kind == "dynamic" else "last_observed_on"
            observed = page.get("history", {}).get(field, day)
            history = histories.setdefault(url, {})
            record(history, kind, observed)
            if events is not None:
                fields = [k for k in ("title", "h1", "sha256") if old[k] != page[k]]
                events.writerow([observed, url, kind, ",".join(fields), sha,
                                 old["sha256"], page["sha256"]])
    if latest is None:
        raise ValueError("No REDICO snapshots in Git")
    for url, page in latest["pages"].items():
        if url in histories:
            page["history"] = histories[url]
    for item in latest["review_queue"]:
        if item["kind"] == REVIEW:
            item.update(summary(histories[item["source_url"]]))
    return latest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--events", action="store_true", help="emit event CSV instead of JSON")
    args = parser.parse_args()
    buffer = io.StringIO() if args.events else None
    writer = None
    if args.events:
        writer = csv.writer(buffer)
        writer.writerow(["observed_on", "source_url", "kind", "changed_fields",
                         "commit", "previous_sha256", "sha256"])
    result = replay(snapshots(), writer)
    if args.events:
        sys.stdout.write(buffer.getvalue())
    else:
        print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()

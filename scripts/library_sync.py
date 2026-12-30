"""Build the public REDICO library from published pages and website snapshots."""

import argparse
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import html
from html.parser import HTMLParser
from pathlib import Path
import json
import re
from urllib.parse import unquote, urlsplit

from library_products import (
    PAGE_REJECTIONS, PRODUCT_LIMIT, ProductRetry, Products, dated, product_key, product_queue,
)
from library_sources import PublicSite, Unavailable, public_url
from render import ROOT, dump, read
from sync_redico import HOME

FEED = HOME + "llms-full.txt"
SUPPLEMENTAL_FEEDS = (HOME + "llms-services.txt", HOME + "llms-products.txt")
REPOSITORY = "https://github.com/cezarpmp-cmd/redico-services/blob/main/"
DEFAULT_PAGE_LIMIT = 40
MAX_SUMMARY_LENGTH = 650
SUMMARY_FIELDS = ("summary", "summary_source_url", "summary_source_kind", "summary_observed_on")
MSK = timezone(timedelta(hours=3))
GROUPS = {
    "enciklopediya-sertifikacii-produkcii": "Энциклопедия",
    "produkciya": "Каталог продукции",
    "blog": "Блог",
    "tests": "Испытания",
    "guides": "Инструкции и услуги",
    "resources": "Сервисы и справочники",
    "forms": "Бланки и образцы",
    "regions": "Регионы",
    "training": "Обучение",
    "regulations": "Технические регламенты",
}
LISTING_PATHS = (
    "", "blog/", "uslugi/", "produkciya/", "enciklopediya-sertifikacii-produkcii/",
    "dokumenty/", "obuchenie/", "tr-ts/", "perechni-tr-ts/",
)
MARKDOWN_ENTRY = re.compile(r"^\s*(?:[-*+]\s+)?\[([^\]]+)\]\(([^) \t]+)\)\s*(.*)$")
BARE_LINK = re.compile(r"https?://(?:www\.)?redico\.ru/[^\s<>\])]+", re.I)
CONTACT_OR_ID = re.compile(
    r"@|https?://|\+7[ (]|\b\d{10,}\b|(?:паспортные данные|ИНН(?=\b.{0,18}\d{4})|СНИЛС)\b", re.I
)
BOILERPLATE = re.compile(
    r"уточните, (?:нуж(?:ен|на|но) ли|требуется ли).{0,90}какие требования действуют"
    r"|^(?:архив канала redico|редакция redico|получить расч[её]т|оставьте заявку)\b"
    r"|^(?:описание (?:отсутствует|не указано)|страница временно недоступна)\b",
    re.I,
)
SENTENCE_END = re.compile(r"""[.!?](?:[»”"])?(?=\s+[А-ЯЁA-Z«“]|\Z)""")


def group(path):
    first = path.strip("/").split("/")[0]
    if first in GROUPS:
        return first
    if first == "tr-ts":
        return "regulations"
    if first == "geografiya-raboty":
        return "regions"
    for pattern, key in (
        ("ispytan", "tests"), ("blank|obrazc|obrazec|zayavk", "forms"),
        ("obuchen|kurs|vebinar", "training"),
        ("tehnicheskie-reglament|tr-ts-|tr-eaes-", "regulations"),
        ("region|goroda|sertifikaciya-v-", "regions"),
        ("proverka|reestr|tnved|okpd|kalkulyator|perechni", "resources"),
    ):
        if re.search(pattern, path):
            return key
    return "guides"


def clean(text):
    """Keep the text filter used by the product and directory scripts."""
    text = html.unescape(re.sub(r"<[^>]*>", " ", text))
    text = " ".join(text.split()).strip(" -*#:—•")
    if CONTACT_OR_ID.search(text):
        return ""
    return re.sub(r"[\[\]<>*|\x60\\]", "", text)


def checked_summary(value, title):
    if not isinstance(value, str):
        return ""
    # A Markdown link can cite an act without making its URL part of the excerpt.
    value = re.sub(r"\[([^\]\n]+)\]\(https?://[^)\s]+\)", r"\1", value, flags=re.I)
    value = html.unescape(value)
    value = re.sub(r"</?[A-Za-z][A-Za-z0-9]*(?:\s+[^<>]*)?\s*/?>", " ", value)
    value = " ".join(value.split()).strip(" -*#:—•")
    if CONTACT_OR_ID.search(value) or BOILERPLATE.search(value):
        return ""
    if value.endswith(("…", "...")):
        value = re.sub(r"(?:…|\.{3})$", "", value).rstrip()
        boundary = max((match.end() for match in SENTENCE_END.finditer(value)), default=0)
        value = value[:boundary].strip()
    if len(value) > MAX_SUMMARY_LENGTH:
        boundary = max(
            (m.end() for m in SENTENCE_END.finditer(value) if m.end() <= MAX_SUMMARY_LENGTH),
            default=0,
        )
        value = value[:boundary].strip()
    if len(value) < 25 or len(re.findall(r"[^\W\d_]{2,}", value)) < 4:
        return ""
    if re.sub(r"\W+", "", value.casefold()) == re.sub(r"\W+", "", title.casefold()):
        return ""
    return value


def add(rows, url, title, *, base=HOME, section=None, document=False):
    key = public_url(url, base, document=document)
    if key is None:
        return None
    title = clean(title)
    if not 4 <= len(title) <= 240:
        return None
    if key not in rows:
        rows[key] = {
            "title": title, "url": key, "summary": "",
            "section": section or group(unquote(urlsplit(key).path)),
        }
    return rows[key]


def fill(row, description, source_kind, source_url):
    if row is None or row["summary"]:
        return False
    summary = checked_summary(description, row["title"])
    if not summary:
        return False
    row.update(summary=summary, summary_source_url=source_url, summary_source_kind=source_kind)
    return True


def extract(raw, source=FEED):
    rows = {}
    for line in raw.splitlines():
        # A navigation row may contain several separate links, not a description.
        links = re.findall(r"\[([^\]]+)\]\((https?://[^) \t]+)\)", line)
        if len(links) > 1 and re.search(r"\)\s*[·|]\s*\[", line):
            for title, url in links:
                if not url.lower().endswith(".txt"):
                    add(rows, url, title)
            continue
        link = MARKDOWN_ENTRY.match(line)
        if link:
            title, url, description = link.groups()
            row = add(rows, url, title)
            fill(row, description, "public_feed", source)
            continue
        link = BARE_LINK.search(line)
        if link:
            title = line[:link.start()].strip() or line[link.end():]
            add(rows, link[0], title)
    return rows


class Links(HTMLParser):
    """Read visible anchor labels for discovery and the topic directory."""

    def __init__(self):
        super().__init__()
        self.links = []
        self.href = None
        self.txt = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.href = dict(attrs).get("href")
            self.txt = []

    def handle_data(self, data):
        if self.href:
            self.txt.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.href:
            self.links.append((self.href, " ".join(self.txt)))
            self.href = None


def original_rows(records):
    rows = {}
    for item in records:
        document = item["section"] == "forms" and "/wp-content/uploads/" in item["url"]
        row = add(rows, item["url"], item["title"], section=item["section"], document=document)
        if row is None:
            if item["summary"].strip():
                raise ValueError(f"Previously annotated URL is outside the public index: {item['url']}")
            continue
        if not row["summary"] and item["summary"].strip():
            for field in SUMMARY_FIELDS:
                if field in item:
                    row[field] = item[field]
        for field in ("published_on", "official_source_urls"):
            if item.get(field):
                row[field] = item[field]
    return rows


def restore_previous(rows, previous):
    carried = 0
    for url, old in previous.items():
        if url not in rows:
            rows[url] = old.copy()
            carried += 1
            continue
        row = rows[url]
        fresh_feed = row.get("summary_source_kind") == "public_feed"
        shortened = row["summary"] != old["summary"] and old["summary"].startswith(row["summary"])
        if old["summary"] and (not fresh_feed or shortened):
            for field in SUMMARY_FIELDS:
                if field in old:
                    row[field] = old[field]
                else:
                    row.pop(field, None)
        row["section"] = old["section"]
        for field in ("published_on", "official_source_urls"):
            if old.get(field):
                row.setdefault(field, old[field])
    return carried


def fill_from_page(row, page):
    if row["section"] == "blog":
        published_on = page.published_on(row["url"])
        if published_on:
            row.setdefault("published_on", published_on)
        if page.official_source_urls:
            row.setdefault("official_source_urls", list(page.official_source_urls))
    if row["url"].startswith(HOME + "blog/material/"):
        # Adjacent complete paragraphs retain the scope and conditions of published news.
        parts = []
        for paragraph in page.leads[:3]:
            excerpt = checked_summary(paragraph, row["title"])
            if not excerpt or paragraph.rstrip().endswith(("…", "...")):
                break
            if len(paragraph) > MAX_SUMMARY_LENGTH or len(" ".join([*parts, excerpt])) > MAX_SUMMARY_LENGTH:
                break
            parts.append(excerpt)
        if parts and fill(row, " ".join(parts), "page_excerpt", row["url"]):
            return True
    candidates = list(page.candidates(row["url"]))
    # Use complete metadata or prose before considering a clipped description.
    candidates.sort(key=lambda candidate: isinstance(candidate[1], str) and candidate[1].rstrip().endswith(("…", "...")))
    for source_kind, description in candidates:
        if fill(row, description, source_kind, row["url"]):
            return True
    return False


def add_listing(rows, url, page, body):
    path = urlsplit(url).path
    title = next(iter(page.headings), page.document_title)
    row = add(rows, url, title, section="forms" if path == "/dokumenty/" else None)
    if row is not None:
        fill_from_page(row, page)

    anchors = Links()
    anchors.feed(body)
    anchors.close()
    for href, title in anchors.links:
        if path == "/dokumenty/":
            item = add(rows, href, title[:150], base=url, section="forms", document=True)
            fill(item, "Публичный шаблон со страницы REDICO «Бланки и образцы».", "public_forms", url)
        key = public_url(href, url)
        if key is None or href.startswith("#") or key == url:
            continue
        target_path = urlsplit(key).path
        in_catalog = path.startswith("/produkciya/") and target_path.startswith("/produkciya/")
        if (in_catalog and len(title) < 190) or (target_path.startswith(path) and len(title) < 160):
            add(rows, key, title)


def priority(row, service_urls):
    section, url = row["section"], row["url"]
    if (
        url in service_urls or url.startswith((HOME + "uslugi/", HOME + "tr-ts/"))
        or section in {"blog", "regulations", "tests"}
    ):
        return 0
    if section == "produkciya":
        return 1
    return 2


def build_library(raw, services, hubs, product_pages, previous_records, load_page, page_limit, day, *, supplemental=(),
                  directory=None, reviewed=None, offline=False, reviewed_pages=None, product_retry=None):
    rows = extract(raw)
    if len(rows) < 100:
        raise ValueError("Unexpected public feed format")
    feed_urls = set(rows)
    previous = original_rows(previous_records)
    products = None
    featured = {public_url(u) for hub in hubs for u in hub.get("product_urls", ())}
    if directory is not None:
        products = Products(directory, product_pages, reviewed or {}, previous, day, clean, checked_summary)
        if not products.catalog or len(products.catalog) < 0.9 * sum(
            r["section"] == "produkciya" for r in previous.values()
        ):
            raise ValueError("Unexpected product directory shrinkage")
    outcomes = Counter()
    service_urls = {public_url(item["service_url"]) for item in services}
    service_urls.discard(None)
    for service in services:
        add(rows, service["service_url"], service["name"])
    for hub in hubs:
        add(rows, hub["url"], hub["name"])

    listing_urls = dict.fromkeys([HOME + path for path in LISTING_PATHS] + [public_url(hub["url"]) for hub in hubs])
    checked = set()
    product_listings = {}
    paused = False
    for url in (() if offline else listing_urls):
        if url is None:
            continue
        try:
            page, body = load_page(url)
        except Unavailable as error:
            outcomes["listing_" + error.reason] += 1
            if error.stop:
                paused = True
                break
            continue
        checked.add(url)
        if products is not None and url in products.catalog and url not in previous:
            product_listings[url] = page
        outcomes["listing_ok"] += 1
        add_listing(rows, url, page, body)

    # Missing discoveries can reflect a blocked or removed source. Keep the last published records.
    discovered = len(rows)
    carried = restore_previous(rows, previous)
    for source, text in supplemental:
        for url, item in extract(text, source).items():
            if url not in rows:
                rows[url] = item
            else:
                fill(rows[url], item["summary"], "public_feed", source)
    retained_summaries = {url for url, row in rows.items() if row["summary"]}
    previous_summaries = {url for url, row in previous.items() if row["summary"]}
    if len(rows) < 0.9 * len(previous_records) or not previous_summaries <= retained_summaries:
        raise ValueError("Index lost published records or annotations")

    for url, card in (reviewed_pages or {}).items():
        if url in rows and rows[url]["section"] != "produkciya" and dated(card, day):
            if fill(rows[url], card["summary"], "reviewed_page", url):
                rows[url]["summary_observed_on"] = card["observed_on"]
    if products is not None:
        products.merge(rows, previous)
        for url, page in product_listings.items():
            if url in products.pending:
                products.from_page(rows, url, page)

    # Compatibility for callers without a full directory. Only fill already discovered rows.
    for url, snapshot in (product_pages.items() if products is None else ()):
        row = rows.get(public_url(url))
        if row and row["section"] == "produkciya" and not row["summary"]:
            if fill(row, snapshot["summary"], "product_snapshot", row["url"]) and snapshot.get("observed_on"):
                row["summary_observed_on"] = snapshot["observed_on"]

    def order(row):
        # Rotating order within each priority gives retriable gaps a chance without a separate queue.
        return priority(row, service_urls), sha256(f"{day} {row['url']}".encode()).digest()

    queue = sorted(
        (row for url, row in rows.items() if not row["summary"] and url not in checked
         and public_url(url) == url),
        key=order,
    )
    due = set()
    if products is not None:
        if product_retry is None:
            product_retry = ProductRetry({})
        candidates = products.pending.keys() - checked - listing_urls.keys()
        due = product_retry.eligible(candidates, day)
        outcomes["product_lookups_deferred"] = len(candidates) - len(due)

    used = 0
    if not paused and not offline:
        reserve = min(10, len(due), page_limit // 2)
        # The global budget leaves 28 requests after the feeds and all listings.
        general_limit = min(page_limit, 28) - reserve if products is not None else page_limit
        for row in queue[:general_limit]:
            used += 1
            try:
                page, _ = load_page(row["url"])
            except Unavailable as error:
                outcomes[error.reason] += 1
                if error.stop:
                    paused = True
                    break
                continue
            if fill_from_page(row, page):
                outcomes["filled_from_page"] += 1
            else:
                outcomes["no_usable_description"] += 1

    if products is not None and not paused and not offline:
        budget = min(PRODUCT_LIMIT, page_limit - used)
        for url in product_queue(due, featured, day):
            if budget <= 0:
                break
            budget -= 1
            outcomes["product_lookups"] += 1
            try:
                page, _ = load_page(url)
            except Unavailable as error:
                outcomes["product_" + error.reason] += 1
                if error.stop:
                    break
                if error.reason not in PAGE_REJECTIONS:
                    continue
            else:
                if products.from_page(rows, url, page):
                    outcomes["product_page_added"] += 1
                    continue
            product_retry.attempts[url] = day.isoformat()
            outcomes["product_lookups_postponed"] += 1

    # This reviewed repository text is a fallback for service/hub pages without a usable description.
    for item in services:
        if item.get("source_status") == "page_retrieved":
            fill(rows.get(public_url(item["service_url"])), item["description"], "reviewed_services",
                 REPOSITORY + "data/services.json")
    for item in hubs:
        if item.get("source_status") == "page_retrieved":
            fill(rows.get(public_url(item["url"])), item["summary"], "reviewed_hubs",
                 REPOSITORY + "data/hubs.json")

    diagnostics = {"discovered": discovered, "carried_forward": carried, "pending_before_page_lookup": len(queue)}
    if products is not None:
        products.apply_moves(rows)
        reasons = products.validate(rows, previous)
        diagnostics["products_before"] = products.coverage(previous, feed_urls, featured)
        diagnostics["products_after"] = products.coverage(rows, feed_urls, featured)
        diagnostics["products_after"]["pending_by_reason"] = reasons
        diagnostics["llms_full"] = {
            "parsed": len(feed_urls), "in_library": len(feed_urls & rows.keys()),
            "missing": len(feed_urls - rows.keys()),
        }
    diagnostics.update(outcomes)
    return sorted(rows.values(), key=lambda row: (row["section"], row["url"])), diagnostics


def coverage(total, annotated):
    return {
        "total": total, "summaries": annotated, "missing_summaries": total - annotated,
        "coverage_percent": round(100 * annotated / total, 2) if total else 0,
    }


def statistics(records):
    sections = Counter(row["section"] for row in records)
    summaries = Counter(row["section"] for row in records if row["summary"].strip())
    sources = Counter(row.get("summary_source_kind", "previous") for row in records if row["summary"].strip())
    return {
        **coverage(len(records), sum(summaries.values())),
        "sections": dict(sections),
        "summary_coverage_by_section": {
            key: coverage(count, summaries[key]) for key, count in sections.items()
        },
        "summary_sources": dict(sorted(sources.items())),
        "source": FEED,
    }


def write_library(records, stats):
    folder = ROOT / "library"
    folder.mkdir(exist_ok=True)
    index = [
        "# Библиотека REDICO", "",
        f"В каталоге {len(records)} уникальных ссылок. Аннотации отражают материалы REDICO на дату их публикации "
        "или получения. Источник каждой новой аннотации указан в JSON. "
        "Для проверки действующих требований используйте [официальные источники](../normative/README.md).",
        "", "[Услуги](../README.md) · [Хабы](../hubs/README.md) · [JSON](../data/library.json)", "",
    ]
    if "product_coverage" in stats:
        products = stats["product_coverage"]
        index.extend([f"В библиотеке {products['in_library']} из {products['catalog']} адресов каталога "
                      f"продукции ({products['coverage_percent']}%). "
                      f"Ожидают проверки — {products['missing']}.", ""])
    for key, label in GROUPS.items():
        subset = [row for row in records if row["section"] == key]
        if subset:
            index.append(f"- [{label}]({key}.md) — {len(subset)}")
        links = ["# " + label, "", "[К оглавлению](README.md)", ""]
        for start in range(0, len(subset), 100):
            batch = subset[start:start + 100]
            name = f"{key}-{start // 100 + 1:03}.md"
            links.append(f"- [{start + 1}–{start + len(batch)} · {batch[0]['title'][:65]}]({name})")
            parts = ["# " + label, f"\n[Все разделы](README.md) · [Список страниц]({key}.md)\n"]
            for row in batch:
                parts.extend([f"## [{row['title']}]({row['url']})", "", html.escape(row["summary"], quote=False), ""])
            (folder / name).write_text("\n".join(parts), encoding="utf-8")
        (folder / (key + ".md")).write_text("\n".join(links) + "\n", encoding="utf-8")
        for old in folder.glob(key + "-[0-9][0-9][0-9].md"):
            if int(old.stem.split("-")[-1]) > (len(subset) + 99) // 100:
                old.unlink()
    (folder / "README.md").write_text("\n".join(index) + "\n", encoding="utf-8")
    dump("library", records)
    dump("library-stats", stats)


def optional(name, default):
    return read(name) if (ROOT / "data" / (name + ".json")).exists() else default


def validate_directory(directory, expected, last_count):
    urls = [product_key(r["url"]) for r in directory if r["section"] == "products"]
    if not urls or None in urls or len(set(urls)) != expected or len(urls) != expected or expected < 0.9 * last_count:
        raise ValueError("Product directory incomplete or inconsistent with statistics")


def directory_membership(directory, report, records):
    """Update exact URL membership without a new sitemap or page fetch."""
    if len(directory) != report["total"] or Counter(r["section"] for r in directory) != report["sections"]:
        raise ValueError("Directory section counts do not match statistics")
    urls = {row["url"] for row in records}
    if not urls or len(urls) != len(records):
        raise ValueError("Empty or duplicate library URLs")
    updated = [dict(row, in_library=row["url"] in urls) for row in directory]
    additional = sum(not row["in_library"] for row in updated)
    return updated, dict(report, additional=additional)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="collect and report without writing the library")
    parser.add_argument("--page-limit", type=int, default=DEFAULT_PAGE_LIMIT, help="maximum extra page lookups")
    parser.add_argument("--offline-feeds", type=Path, help="directory with the three feeds, no HTTP")
    parser.add_argument("--as-of", type=date.fromisoformat, help="date for a reproducible offline replay")
    args = parser.parse_args()
    if args.as_of and not args.offline_feeds:
        parser.error("--as-of requires --offline-feeds")
    if args.page_limit < 0:
        parser.error("--page-limit must be at least zero")

    saved_retry = read("library-product-retry")
    product_retry = ProductRetry(saved_retry)
    site = PublicSite()

    def feed(url):
        if args.offline_feeds:
            return (args.offline_feeds / url.rsplit("/", 1)[-1]).read_text(encoding="utf-8-sig")
        return site.feed(url)

    raw = feed(FEED)
    supplemental = []
    for source in SUPPLEMENTAL_FEEDS:
        try:
            supplemental.append((source, feed(source)))
        except Unavailable as error:
            print(f"Supplemental feed unavailable: {source} ({error.reason})")
            if error.stop:
                break
    previous = read("library")
    directory = read("directory")
    previous_total = read("library-stats").get("product_coverage", {}).get("catalog", 0)
    report = read("directory-stats")
    validate_directory(directory, report["sections"]["products"], previous_total)
    reviewed = read("library-reviewed")
    records, diagnostics = build_library(
        raw, read("services"), read("hubs"), read("product-pages"),
        previous, site.page, args.page_limit, args.as_of or datetime.now(MSK).date(),
        supplemental=supplemental, directory=directory, reviewed=reviewed["products"],
        reviewed_pages=reviewed["pages"], offline=bool(args.offline_feeds), product_retry=product_retry,
    )
    stats = statistics(records)
    if diagnostics["products_after"]["catalog"] < 0.9 * previous_total:
        raise ValueError("Unexpected product coverage denominator change")
    stats["product_coverage"] = diagnostics["products_after"]
    stats["llms_full"] = diagnostics["llms_full"]
    updated, updated_report = directory_membership(directory, report, records)
    diagnostics["directory_flags_changed"] = sum(x != y for x, y in zip(directory, updated))
    if not args.dry_run:
        write_library(records, stats)
        if product_retry.attempts != saved_retry:
            dump("library-product-retry", dict(sorted(product_retry.attempts.items())))
        if updated != directory:
            dump("directory", updated)
        if updated_report != report:
            dump("directory-stats", updated_report)
    print(json.dumps({"before": statistics(previous), "after": stats, "run": diagnostics}, ensure_ascii=False))


if __name__ == "__main__":
    main()

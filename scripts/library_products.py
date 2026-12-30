"""Conservative product admission. Never infer a summary from a slug or a sibling."""
from collections import Counter, defaultdict
from datetime import date
from hashlib import sha256
import html
import re
import unicodedata

from library_sources import UNAVAILABLE_TITLE, noindex, public_url
from sync_redico import HOME

ROOT = HOME + "produkciya/"
PRIORITY_GROUPS = {"cosm", "sgr", "light", "kids", "home", "elec", "equip", "pack"}
PRODUCT_LIMIT = 20
RETRY_DAYS = 7
# Only page-specific, non-transient rejections. Never defer transport errors or budget stops.
PAGE_REJECTIONS = {
    "http_301", "http_308", "http_400", "http_404", "http_410", "noindex", "different_canonical",
    "invalid_base", "unexpected_type", "response_too_large", "redirected",
}
MAX_AGE = 30  # days, only for previously unpublished descriptions
PRICE = re.compile(r"₽|\bруб(?:лей|ля|ль)?\b|\brub\b", re.I)
PLACEHOLDER = re.compile(
    r"уточните (?:нуж\w+|требуется) ли .{0,90}какие требования действуют"
    r"|проверьте нужна ли сертификация уточните требования"
    r"|как определить форму сертификации какие сведения и образцы"
    r"|в исходных материалах указаны разные|что влияет на оформление"
    r"|как оформить требования распространяющиеся|после проверки товара и объ[её]ма работ"
    r"|срок сертификата [0-9]+ рабочих дней|как оформить подтверждение соответствия какие образцы"
    r"|требования к (?:заявке и )?образцам (?:программа испытаний|(?:применимые )?испытания) стоимость"
)
SOFT_ERROR = re.compile(r"^(?:404\b|not found|service unavailable|bad gateway|forbidden|доступ запрещ)", re.I)


def product_key(url):
    key = public_url(url)
    if key and key.startswith(ROOT) and re.fullmatch(r"(?:[a-z0-9_-]+/){0,2}", key[len(ROOT):]):
        return key
    return None


class ProductRetry:
    """Track only the date of the last failed individual product lookup, in Moscow time."""

    def __init__(self, attempts):
        if not isinstance(attempts, dict):
            raise ValueError("Invalid library retry state")
        self.attempts = {}
        for url, stamp in attempts.items():
            if not isinstance(url, str) or product_key(url) != url:
                raise ValueError("Invalid library retry URL")
            if not isinstance(stamp, str) or date.fromisoformat(stamp).isoformat() != stamp:
                raise ValueError("Invalid library retry date")
            self.attempts[url] = stamp

    def eligible(self, pending, day):
        # A local import can resolve an address even during its network cooldown.
        self.attempts = {
            url: stamp for url, stamp in self.attempts.items()
            if url in pending and 0 <= (day - date.fromisoformat(stamp)).days < RETRY_DAYS
        }
        return set(pending) - self.attempts.keys()


def normalized(text):
    text = unicodedata.normalize("NFKC", html.unescape(text)).casefold()
    return " ".join(re.findall(r"[^\W_]+", text))


def signatures(title, text):
    # A different product name before the same boilerplate is still a duplicate.
    full = normalized(text)
    name = normalized(title.split(" — ")[0])
    tail = full.removeprefix(name + " ") if name else full
    return {full, tail}


def dated(card, day):
    try:
        observed = date.fromisoformat(card.get("observed_on", ""))
    except (ValueError, TypeError):
        return False
    return 0 <= (day - observed).days <= MAX_AGE


def commercial(url, featured):
    return url in featured or url[len(ROOT):].split("/")[0] in PRIORITY_GROUPS


def product_queue(pending, featured, day):
    # Reserve one slot in four for other categories, even with a large priority backlog.
    def key(url):
        return (sha256(f"{day} {url}".encode()).digest(), url)

    examples, high, rest = [], [], []
    for url in sorted(pending, key=key):
        if url in featured:
            examples.append(url)
        else:
            (high if commercial(url, featured) else rest).append(url)
    for i in range(max(len(examples), (len(high) + 1) // 2, len(rest))):
        yield from examples[i:i + 1]
        yield from high[2 * i:2 * i + 2]
        yield from rest[i:i + 1]


class Products:
    def __init__(self, directory, snapshots, reviewed, previous, day, clean, checked_summary):
        self.day = day
        self.clean = clean
        self.check = checked_summary
        self.catalog = set()
        self.titles = {}
        self.snapshots = {}
        self.reviewed = reviewed
        self.moves = {}
        self.owners = defaultdict(set)
        self.pending = {}
        self.ready = {}
        for item in directory:
            if item["section"] == "products":
                url = product_key(item["url"])
                if not url:
                    raise ValueError(f"Invalid catalog product: {item['url']}")
                self.catalog.add(url)
                if item.get("title"):
                    self.titles[url] = item["title"]
        for url, card in reviewed.items():
            if product_key(url) != url or not card.get("observed_on"):
                raise ValueError(f"Invalid reviewed URL: {url}")
            if card.get("sitemap") == HOME + "redico-coverage-registry-products-sitemap.xml":
                self.catalog.add(url)
            if old := card.get("replaces"):
                if not product_key(old) or old != product_key(old) or url not in self.catalog or old == url:
                    raise ValueError(f"Invalid reviewed redirect: {old}")
                self.moves[old] = url
        if self.moves.keys() & set(self.moves.values()):
            raise ValueError("Chained product aliases")
        self.catalog.difference_update(self.moves)
        for raw, card in snapshots.items():
            url = product_key(raw)
            if not url:
                continue
            if url in self.snapshots and self.snapshots[url] != card:
                raise ValueError(f"Conflicting snapshots: {url}")
            self.snapshots[url] = card
            if url in self.catalog:
                self.remember(url, card)
        for url, row in previous.items():
            if row["section"] == "produkciya":
                self.remember(url, row)

    def remember(self, url, card):
        title, text = card.get("title"), card.get("summary")
        if isinstance(title, str) and isinstance(text, str) and text:
            for sig in signatures(title, text):
                self.owners[sig].add(url)

    def candidate(self, url, card, kind):
        if not card:
            return None, "no_snapshot"
        if (card.get("noindex") or noindex(str(card.get("robots", ""))) or card.get("status", 200) != 200
                or card.get("http_status", 200) != 200
                or any(product_key(card.get(field, url)) != url for field in ("canonical", "final_url", "url"))):
            return None, "indexability"
        if not dated(card, self.day):
            return None, "stale_or_undated"
        title, text = card.get("title"), card.get("summary")
        title = self.clean(title) if isinstance(title, str) else ""
        if not 4 <= len(title) <= 240 or UNAVAILABLE_TITLE.search(title) or SOFT_ERROR.search(title):
            return None, "invalid_title"
        if kind == "product_snapshot" and normalized(self.titles.get(url, title)) != normalized(title):
            return None, "title_mismatch"
        if not isinstance(text, str) or not text.strip():
            return None, "empty"
        if PLACEHOLDER.search(normalized(text)):
            return None, "template"
        if text.rstrip().endswith(("…", "...")) or not re.search(r'[.!?][»”"]?$', text.rstrip()):
            return None, "incomplete"
        if PRICE.search(text) or PRICE.search(title):
            return None, "price"
        summary = self.check(text, title)
        if not summary or len(summary) < 60 or re.search(r"@|<[^>]*>|\]\(|\+?\d[\d ()-]{8,}\d", summary):
            return None, "quality"
        if any(self.owners[sig] - {url} for sig in signatures(title, summary)):
            return None, "duplicate"
        return dict(title=title, url=url, summary=summary, section="produkciya",
                    summary_source_url=url, summary_source_kind=kind,
                    summary_observed_on=card["observed_on"]), None

    def merge(self, rows, previous):
        # Listing anchors, feeds and the in_library flag alone are not verification.
        for url in list(rows):
            if rows[url]["section"] == "produkciya":
                if url in previous:
                    rows[url] = previous[url].copy()
                else:
                    del rows[url]
        for url in sorted(self.catalog - rows.keys()):
            reviewed = url in self.reviewed
            card = self.reviewed.get(url) if reviewed else self.snapshots.get(url)
            kind = "reviewed_product" if reviewed else "product_snapshot"
            record, reason = self.candidate(url, card, kind)
            if record:
                rows[url] = record
                self.ready[url] = record.copy()
                self.remember(url, record)
            else:
                self.pending[url] = reason

    def apply_moves(self, rows):
        # A reviewed move is the only allowed removal. Never copy text across addresses.
        for old, url in self.moves.items():
            if old in rows and rows.get(url, {}).get("summary"):
                del rows[old]

    def from_page(self, rows, url, page):
        if len(page.canonicals) != 1 or len(page.headings) != 1:
            return False
        for kind, text in page.candidates(url):
            card = dict(title=page.headings[0], summary=text, observed_on=self.day.isoformat())
            item, _ = self.candidate(url, card, kind)
            if item:
                rows[url] = item
                self.ready[url] = item.copy()
                self.remember(url, item)
                del self.pending[url]
                return True
        return False

    def coverage(self, rows, feed_urls, featured):
        urls = {url for url, row in rows.items() if row["section"] == "produkciya"}
        included = self.catalog & urls
        missing = self.catalog - urls
        priority = {u for u in self.catalog if commercial(u, featured)}
        cards = self.snapshots.keys()
        return {
            "catalog": len(self.catalog), "in_library": len(included),
            "coverage_percent": round(100 * len(included) / len(self.catalog), 2) if self.catalog else 0,
            "missing": len(missing), "library_outside_catalog": len(urls - self.catalog),
            "snapshots": len(cards), "snapshots_in_catalog": len(cards & self.catalog),
            "snapshots_outside_catalog": len(cards - self.catalog),
            "llms_full_in_catalog": len(feed_urls & self.catalog),
            "priority": len(priority), "priority_missing": len(priority & missing),
        }

    def validate(self, rows, previous):
        missing = self.catalog - {u for u, row in rows.items() if row["section"] == "produkciya"}
        if missing != self.pending.keys() or not self.ready.keys() <= rows.keys():
            raise ValueError("Unaccounted product coverage gap")
        for old in previous.keys() - rows.keys():
            if not rows.get(self.moves.get(old), {}).get("summary"):
                raise ValueError(f"Published URL lost: {old}")
        for url, row in rows.items():
            if row["section"] == "produkciya" and url not in previous:
                if url not in self.ready or row != self.ready[url] or not row["summary"]:
                    raise ValueError(f"Unverified new product: {url}")
        return dict(sorted(Counter(self.pending.values()).items()))

"""Read public REDICO URLs and extract text that REDICO has published."""

import json
import re
import time
from datetime import date
from html.parser import HTMLParser
from typing import NamedTuple
from urllib.error import HTTPError
from urllib.parse import parse_qsl, quote, unquote, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from sync_redico import HOME, MAX_BYTES, UA, allowed

TRACKING = {"gclid", "dclid", "fbclid", "msclkid", "yclid", "ysclid", "_openstat"}
FILE_TYPES = (".doc", ".docx", ".xls", ".xlsx", ".pdf")
BACKOFF_HTTP = {403, 429, 503}
UNAVAILABLE_TITLE = re.compile(
    r"страница не найдена|ошибка 404|captcha|access denied|just a moment|проверка браузера",
    re.I,
)
OFFICIAL_HOSTS = {"docs.eaeunion.org", "eec.eaeunion.org", "publication.pravo.gov.ru", "pravo.gov.ru"}
VOID_TAGS = frozenset("area base br col embed hr img input link meta param source track wbr".split())


def public_url(value, base=HOME, *, document=False):
    """Return a REDICO page key. Queries that can select different content are excluded."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or len(value) > 2048 or re.search(r"[\x00-\x20\\]", value):
        return None
    try:
        raw_path = urlsplit(value).path
        if re.search(r"%(?:2f|5c)", raw_path, re.I):
            return None
        if {".", ".."} & set(unquote(raw_path, errors="strict").split("/")):
            return None

        parts = urlsplit(urljoin(base, value))
        ports = {"http": (None, 80), "https": (None, 443)}
        if (
            parts.scheme not in ports or parts.hostname not in {"redico.ru", "www.redico.ru"}
            or parts.port not in ports[parts.scheme] or parts.username is not None
            or parts.password is not None
        ):
            return None
        if any(
            key.lower() not in TRACKING and not key.lower().startswith("utm_")
            for key, _ in parse_qsl(parts.query, keep_blank_values=True, max_num_fields=20)
        ):
            return None
        path = unquote(parts.path or "/", errors="strict")
    except (UnicodeError, ValueError):
        return None

    segments = [segment for segment in path.split("/") if segment]
    if any(
        segment in {".", ".."} or not re.fullmatch(r"[\w.-]+", segment)
        for segment in segments
    ):
        return None
    slug = "/".join(segments)
    if document:
        if not slug.startswith("wp-content/uploads/") or not slug.lower().endswith(FILE_TYPES):
            return None
        return HOME + quote(slug)
    if re.search(
        r"wp-|login|private|(?:^|[/_-])admin(?:istrator|panel)?(?:$|[/_.-]|\d)"
        r"|(?:^|/)(?:author|page|tag|feed|documents|user|account)(?:/|$)"
        r"|(?:^|/)(?:reestr[^/]*|tnved|okpd[^/]*)/.+|^sgr/\d|(?:^|/)sgr/\d+(?:/|$)",
        slug, re.I,
    ) or slug.lower().endswith(FILE_TYPES):
        return None
    if not slug:
        return HOME
    suffix = "" if slug.lower().endswith((".htm", ".html")) else "/"
    return HOME + quote(slug) + suffix


def noindex(value):
    return bool(re.search(r"\bnoindex\b|(?:^|[\s,:])none(?=$|[\s,])", value or "", re.I))


class Unavailable(ValueError):
    def __init__(self, reason, *, stop=False):
        super().__init__(reason)
        self.reason = reason
        self.stop = stop


class NoRedirect(HTTPRedirectHandler):
    # Redirects must not spend unmetered requests or supply a different page.
    def redirect_request(self, *args):
        return None


class PublicSite:
    def __init__(self):
        self.deadline = time.monotonic() + 18 * 60
        self.opener = build_opener(NoRedirect())
        self.remaining = 100  # feeds, listings and individual lookups combined
        self.last_request = 0.0
        self.backoff = False

    def read(self, url, content_type, max_bytes):
        if self.backoff:
            raise Unavailable("site_backoff", stop=True)
        if time.monotonic() >= self.deadline:
            raise Unavailable("time_budget", stop=True)
        if not allowed(url):
            raise Unavailable("invalid_url")
        if self.remaining <= 0:
            raise Unavailable("request_budget", stop=True)
        time.sleep(max(0, 2 - (time.monotonic() - self.last_request)))
        self.last_request = time.monotonic()
        if self.last_request >= self.deadline:
            raise Unavailable("time_budget", stop=True)
        self.remaining -= 1
        request = Request(
            url, headers={"User-Agent": UA, "Accept": content_type, "Accept-Encoding": "identity"}
        )
        try:
            with self.opener.open(request, timeout=15) as response:
                final_url = response.geturl()
                if not allowed(final_url) or response.status != 200:
                    raise Unavailable("unexpected_response")
                if response.headers.get_content_type() != content_type:
                    raise Unavailable("unexpected_type")
                if content_type == "text/html" and any(
                    noindex(value) for value in response.headers.get_all("X-Robots-Tag", [])
                ):
                    raise Unavailable("noindex")
                if content_type == "text/html":
                    for header in response.headers.get_all("Link", []):
                        for href, params in re.findall(r"<([^>]*)>([^,]*)", header):
                            if re.search(r"\brel\s*=.*?\bcanonical\b", params, re.I) and (
                                not href or public_url(href, url) != url
                            ):
                                raise Unavailable("different_canonical")
                body = response.read(max_bytes + 1)
                if len(body) > max_bytes:
                    raise Unavailable("response_too_large")
                return body.decode(response.headers.get_content_charset() or "utf-8-sig"), final_url
        except HTTPError as error:
            self.backoff = error.code in BACKOFF_HTTP or 500 <= error.code < 600
            raise Unavailable(f"http_{error.code}", stop=self.backoff) from error
        except (OSError, UnicodeError, LookupError, ValueError) as error:
            if isinstance(error, Unavailable):
                raise
            self.backoff = isinstance(error, OSError)
            raise Unavailable("request_failed", stop=self.backoff) from error

    def feed(self, url):
        body, final_url = self.read(url, "text/plain", 16_000_000)
        if final_url != url or re.search(r"<(?:!doctype\s+html|html)\b", body[:500], re.I):
            raise Unavailable("unexpected_feed")
        return body

    def page(self, url):
        body, final_url = self.read(url, "text/html", MAX_BYTES)
        return parse_page(url, body, final_url), body


class Scope(NamedTuple):
    tag: str
    hidden: bool
    head: bool
    main: bool
    editorial: bool


class PageText(HTMLParser):
    """Collect page metadata and editorial leads from known content containers."""

    HIDDEN_TAGS = {"aside", "footer", "form", "header", "iframe", "nav", "noscript", "style", "svg", "template"}
    HIDDEN_CLASSES = {"rbb-article-summary", "rbb-card", "rd-test-files", "rxpd-related"}
    EDITORIAL = {"entry-content", "rbb-copy", "rbb-hero", "rr-box"}
    LEADS = {"ai-summary", "rdph-snippet"}
    DESCRIPTION_KEYS = ("description", "og:description", "twitter:description")
    SCHEMA_TYPES = {"Article", "BlogPosting", "NewsArticle", "Product", "Service", "TechArticle", "WebPage"}
    MAX_CANDIDATES = 8

    def __init__(self):
        super().__init__()
        self.stack = []
        self.capture = None
        self.descriptions = {}
        self.canonicals = []
        self.base = None
        self.noindex = False
        self.headings = []
        self.leads = []
        self.schema = []
        self.publication_dates = []
        self.document_title = ""
        self.official_source_urls = {}

    def handle_starttag(self, tag, attrs):
        attr = {key: value or "" for key, value in attrs}
        parent = self.stack[-1] if self.stack else Scope("", False, False, False, False)
        _, hidden, head, main, editorial = parent
        classes = set(attr.get("class", "").split())
        if tag == "meta" and head:
            key = (attr.get("name") or attr.get("property") or "").lower()
            value = attr.get("content", "")
            if key in self.DESCRIPTION_KEYS and value:
                self.descriptions.setdefault(key, []).append(value)
            if key in {"robots", "googlebot", "bingbot", "yandex", "yandexbot"}:
                self.noindex |= noindex(value)
            if key == "article:published_time" and value:
                self.publication_dates.append(value)
        if tag == "base" and head and self.base is None:
            self.base = attr.get("href")
        if tag == "link" and head and "canonical" in attr.get("rel", "").lower().split():
            self.canonicals.append(attr.get("href", ""))
        if tag in VOID_TAGS:
            if tag == "br" and self.capture and not hidden:
                self.capture[2].append(" ")
            return

        hidden = (
            hidden or tag in self.HIDDEN_TAGS or bool(classes & self.HIDDEN_CLASSES)
            or "hidden" in attr or attr.get("aria-hidden", "").lower() == "true"
            or bool(re.search(r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\b", attr.get("style", ""), re.I))
        )
        head = head or tag == "head"
        main = main or tag in {"main", "article"} or attr.get("role") == "main"
        editorial = editorial or bool(classes & self.EDITORIAL)
        self.stack.append(Scope(tag, hidden, head, main, editorial))
        if tag == "a" and main and editorial and not hidden:
            self.add_reference(attr.get("href", ""))
        if hidden or self.capture:
            return

        field = None
        if tag == "title" and head:
            field = "title"
        elif tag == "h1":
            field = "heading"
        elif tag == "script" and attr.get("type", "").lower() == "application/ld+json":
            field = "schema"
        elif main and tag in {"p", "div"} and (classes & self.LEADS or tag == "p" and editorial):
            field = "lead"
        elif main and tag == "time" and attr.get("datetime") and any(frame.tag == "article" for frame in self.stack):
            self.publication_dates.append(attr["datetime"])
        if field:
            self.capture = (len(self.stack), field, [])

    def add_reference(self, url):
        if url in self.official_source_urls or len(url) > 2048 or re.search(r"[\x00-\x20\\]", url):
            return
        try:
            parts = urlsplit(url)
        except ValueError:
            return
        if parts.scheme == "https" and parts.netloc.lower() in OFFICIAL_HOSTS and parts.path:
            self.official_source_urls[url] = None

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID_TAGS:
            self.handle_endtag(tag)

    def handle_data(self, data):
        if self.capture and not self.stack[-1].hidden and self.stack[-1].tag not in {"script", "style"}:
            self.capture[2].append(data)
        elif self.capture and self.capture[1] == "schema":
            self.capture[2].append(data)

    def handle_endtag(self, tag):
        index = next((i for i in range(len(self.stack) - 1, -1, -1) if self.stack[i].tag == tag), None)
        if index is None:
            return
        del self.stack[index:]
        if self.capture and self.capture[0] > index:
            _, field, chunks = self.capture
            self.capture = None
            value = "".join(chunks).strip()
            if not value:
                return
            if field == "title":
                self.document_title = value
            elif field == "heading":
                self.headings.append(value)
            elif field == "schema":
                self.schema.append(value)
            elif len(self.leads) < self.MAX_CANDIDATES:
                self.leads.append(value)

    def schema_fields(self, url):
        for text in self.schema:
            try:
                data = json.loads(text)
            except (RecursionError, ValueError):
                continue
            objects = data.get("@graph", [data]) if isinstance(data, dict) else data
            if not isinstance(objects, list):
                continue
            for node in objects:
                if not isinstance(node, dict):
                    continue
                types = node.get("@type", [])
                types = [types] if isinstance(types, str) else types
                if not isinstance(types, list) or not any(
                    isinstance(kind, str) and kind in self.SCHEMA_TYPES for kind in types
                ):
                    continue
                main_entity = node.get("mainEntityOfPage")
                if isinstance(main_entity, dict):
                    main_entity = main_entity.get("@id") or main_entity.get("url")
                identity = node.get("url") or main_entity or node.get("@id")
                if public_url(identity, url) == url:
                    yield node

    def candidates(self, url):
        for key in self.DESCRIPTION_KEYS:
            for description in self.descriptions.get(key, ()):
                yield "page_metadata", description
        for node in self.schema_fields(url):
            yield "page_schema", node.get("description")
        for paragraph in self.leads:
            yield "page_excerpt", paragraph

    def published_on(self, url):
        dates = self.publication_dates + [node.get("datePublished") for node in self.schema_fields(url)]
        for value in dates:
            if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:T[^\s]+)?", value):
                try:
                    return date.fromisoformat(value[:10]).isoformat()
                except ValueError:
                    continue
        return None


def parse_page(url, body, final_url):
    if public_url(final_url) != url:
        raise Unavailable("redirected")
    page = PageText()
    page.feed(body)
    page.close()
    if page.noindex:
        raise Unavailable("noindex")
    try:
        base = urljoin(url, page.base or "")
    except ValueError as exc:
        raise Unavailable("invalid_base") from exc
    if any(public_url(value, base) != url for value in page.canonicals):
        raise Unavailable("different_canonical")
    if (
        not (page.headings or page.document_title)
        or UNAVAILABLE_TITLE.search(page.document_title)
        or any(UNAVAILABLE_TITLE.search(value) for value in page.headings)
    ):
        raise Unavailable("invalid_page")
    return page

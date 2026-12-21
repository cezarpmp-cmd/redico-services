"""Read a bounded batch of public REDICO product pages, one at a time."""

import logging
import os
import re
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from library_sources import BACKOFF_HTTP, UNAVAILABLE_TITLE, PageText, noindex
from library_sync import checked_summary, clean, optional
from render import ROOT, dump, read
from sync_redico import HOME, HOST, MAX_BYTES, UA

LOG = logging.getLogger(__name__)
MOSCOW = timezone(timedelta(hours=3))
BATCH_SIZE = 500
RUN_BUDGET_SECONDS = 2700
REQUEST_INTERVAL = 2
PAGE_RETRY = timedelta(days=7)
TRANSIENT_RETRY = timedelta(hours=1)
MAX_CONSECUTIVE_TRANSIENT_ERRORS = 3
MAX_REDIRECTS = 3
REDIRECT_STATUS = {301, 302, 303, 307, 308}
PRODUCT_PATH = re.compile(r"/produkciya/[a-z0-9_-]+/(?:[a-z0-9_-]+/)+")
ROBOTS_META = {"robots", "googlebot", "googlebot-news", "bingbot", "yandex", "yandexbot"}
LINK_VALUE = re.compile(r'<([^>]*)>((?:[^,"]|"(?:\\.|[^"\\])*")*)')
LINK_PARAM = re.compile(r';\s*([^=;\s]+)\s*=\s*(?:"((?:\\.|[^"\\])*)"|([^;\s]+))')
ERROR_HEADING = re.compile(
    r"^\s*(?:404(?:\s+not found)?|not found|service unavailable|bad gateway|forbidden|доступ запрещ[её]н)"
    r"(?:\s*$|\s*[|–—-])",
    re.I,
)


class ProductRejected(ValueError):
    def __init__(self, reason, *, status=None, detail=None, retry_after=None):
        super().__init__(reason)
        self.reason = reason
        self.status = status
        self.detail = detail
        self.retry_after = retry_after


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Inspect the Location before fetching any redirect target.
        return None


def product_url(url):
    """Return the directory key for a product URL on the public HTTPS origin."""
    if not url or re.search(r"[\x00-\x20\\]", url):
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme != "https" or parts.netloc.lower() not in {HOST, f"{HOST}:443"}:
        return None
    if parts.query or parts.fragment:
        return None
    path = parts.path.removesuffix("/") + "/"
    if PRODUCT_PATH.fullmatch(path):
        return HOME + path.lstrip("/")
    return None


def resolve_reference(base, value):
    try:
        return urljoin(base, value.strip()) if value.strip() else ""
    except ValueError:
        return ""


def blocks_indexing(value):
    # "none" is equivalent to "noindex, nofollow".
    return noindex(value) or bool(re.search(r"(?:^|[\s,:])none(?=$|[\s,])", value, re.I))


def link_canonicals(headers):
    for header in headers.get_all("Link", []):
        for href, parameters in LINK_VALUE.findall(header):
            for name, quoted, unquoted in LINK_PARAM.findall(parameters):
                if name.lower() == "rel" and "canonical" in (quoted or unquoted).lower().split():
                    yield href


class ProductFields(PageText):
    # The product lead is inside the hero. PageText excludes pricing asides,
    # forms, navigation and hidden elements even within this scope.
    EDITORIAL = PageText.EDITORIAL | {"gt-hero"}


class Product(HTMLParser):
    def __init__(self):
        super().__init__()
        self.heading = []
        self.document_title = []
        self.capturing = None
        self.description = ""
        self.canonicals = []
        self.base = ""
        self.in_head = True
        self.blocked = False

    def handle_starttag(self, tag, attrs):
        attr = {name: value or "" for name, value in attrs}
        if tag == "body":
            self.in_head = False
        if tag in {"h1", "title"}:
            self.capturing = tag
        if tag == "meta":
            name, content = attr.get("name", "").strip().lower(), attr.get("content", "")
            if name == "description":
                self.description = content
            if name in ROBOTS_META:
                self.blocked |= blocks_indexing(content)
        if self.in_head and tag == "link" and "canonical" in attr.get("rel", "").lower().split():
            if attr.get("href"):
                self.canonicals.append(attr["href"])
        if self.in_head and tag == "base" and not self.base:
            self.base = attr.get("href", "")

    def handle_endtag(self, tag):
        if tag == "head":
            self.in_head = False
        if tag == self.capturing:
            self.capturing = None

    def handle_data(self, data):
        if self.capturing == "h1":
            self.heading.append(data)
        elif self.capturing == "title":
            self.document_title.append(data)


def read_product(response, expected_url):
    status = response.status
    if status != 200:
        raise ProductRejected(f"http_{status}", status=status, retry_after=response.headers.get("Retry-After"))
    final_url = response.geturl()
    if product_url(final_url) != expected_url:
        raise ProductRejected("unexpected_final_url", status=status)
    if response.headers.get_content_type() != "text/html":
        raise ProductRejected("content_type", status=status, detail=response.headers.get_content_type())
    if any(blocks_indexing(value) for value in response.headers.get_all("X-Robots-Tag", [])):
        raise ProductRejected("noindex_header", status=status)
    raw = response.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ProductRejected("response_too_large", status=status)
    try:
        body = raw.decode(response.headers.get_content_charset() or "utf-8-sig")
    except (UnicodeError, LookupError) as error:
        raise ProductRejected("invalid_encoding", status=status, detail=type(error).__name__) from error
    page = Product()
    page.feed(body)
    page.close()
    if page.blocked:
        raise ProductRejected("noindex_meta", status=status)
    html_base = resolve_reference(final_url, page.base) if page.base else final_url
    canonicals = [
        ("canonical_html", html_base, href) for href in page.canonicals
    ] + [
        ("canonical_header", final_url, href) for href in link_canonicals(response.headers)
    ]
    for reason, base, href in canonicals:
        canonical = product_url(resolve_reference(base, href))
        if canonical != expected_url:
            raise ProductRejected(reason, status=status, detail=canonical or "outside_product_scope")
    title = clean(" ".join(page.heading))
    document_title = " ".join(page.document_title)
    if any(UNAVAILABLE_TITLE.search(value) or ERROR_HEADING.match(value) for value in (title, document_title)):
        raise ProductRejected("soft_error_page", status=status)
    if not 4 <= len(title) <= 230:
        raise ProductRejected("invalid_h1", status=status)
    description = clean(page.description)
    if not 25 <= len(description) <= 550:
        # Reuse the validated response. Never bypass the contact and ID filter
        # just because the description contains a possible commodity code.
        description = ""
        fields = ProductFields()
        fields.feed(body)
        fields.close()
        for _, candidate in fields.candidates(expected_url):
            fallback = clean(checked_summary(candidate, title))
            if 25 <= len(fallback) <= 550:
                description = fallback
                break
    return {"title": title, "summary": description}


def product(url):
    expected_url = product_url(url)
    if not expected_url:
        raise ProductRejected("outside_product_scope")
    opener = build_opener(NoRedirect())
    visited = {url}
    for hop in range(MAX_REDIRECTS + 1):
        request = Request(url, headers={"User-Agent": UA, "Accept": "text/html", "Accept-Encoding": "identity"})
        try:
            response = opener.open(request, timeout=15)
        except HTTPError as error:
            response = error
        with response:
            status = response.status
            if status not in REDIRECT_STATUS:
                return read_product(response, expected_url)
            location = response.headers.get("Location")
            if not location:
                raise ProductRejected("redirect_missing_location", status=status)
            target = resolve_reference(url, location)
            target_key = product_url(target)
            if target_key != expected_url:
                raise ProductRejected("redirect_target", status=status, detail=target_key or "outside_product_scope")
            if target in visited or hop == MAX_REDIRECTS:
                raise ProductRejected("redirect_loop_or_limit", status=status)
            retry_after = response.headers.get("Retry-After")
            if retry_after_time(retry_after, datetime.now(timezone.utc)):
                raise ProductRejected("redirect_retry_after", status=status, retry_after=retry_after)
        LOG.info("Following redirect status=%d url=%s target=%s", status, url, target)
        visited.add(target)
        url = target
        time.sleep(REQUEST_INTERVAL)


def retry_after_time(value, now):
    if not value:
        return None
    try:
        value = value.strip()
        if re.fullmatch(r"[0-9]+", value):
            retry_at = now + timedelta(seconds=int(value))
        else:
            retry_at = parsedate_to_datetime(value)
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=timezone.utc)
    except (ValueError, OverflowError):
        return None
    return retry_at if retry_at > now else None


def retry_time(value):
    at = datetime.fromisoformat(value)
    # Legacy retry entries are calendar dates in Moscow.
    return at if at.tzinfo else at.replace(tzinfo=MOSCOW)


def save_state(name, data):
    scratch = f".{name}-{os.getpid()}"
    temporary = ROOT / "data" / f"{scratch}.json"
    try:
        dump(scratch, data)
        temporary.replace(ROOT / "data" / f"{name}.json")
    finally:
        temporary.unlink(missing_ok=True)


def render_products(folder, records, targets, added, progress):
    links=['# Карточки продукции REDICO','',f'Заполнено {len(targets.intersection(records))} из {len(targets)} карточек очереди ({progress}%). В последней партии добавлено {len(added)}.','','[Последняя партия](latest.md) · [JSON партии](../data/product-last-batch.json) · [Прогресс](../data/product-progress.json) · [История выгрузок](../data/product-history.json)','','Заголовки и описания из открытых страниц сайта. Суммы и требования в аннотациях относятся к конкретному примеру. [Полный указатель адресов](../directory/products.md) · [Все данные](../data/product-pages.json)','','| Группа | Страниц | В последней партии | Осталось |','|---|---:|---:|---:|']
    batch_counts=Counter(urlsplit(u).path.split('/')[2] for u in added)
    pending_counts=Counter(urlsplit(u).path.split('/')[2] for u in targets-records.keys())
    groups=Counter(urlsplit(u).path.split('/')[2] for u in records)
    hubs = {h["url"]: h for h in read("hubs")}
    examples = defaultdict(list)
    for topic in hubs.values():
        for url in topic["product_urls"]:
            examples[url].append(f'[{topic["name"]}](../hubs/{topic["id"]}.md)')
    for k,n in sorted(groups.items()):
        prefix='https://redico.ru/produkciya/'+k+'/'
        hub = hubs.get(prefix)
        label = hub['name'] if hub else k
        links.append(f'| [{label}]({k}.md) | {n} | {batch_counts[k]} | {pending_counts[k]} |')
        navigation = ['[К списку групп](README.md)']
        if hub:
            navigation.append(f'[Выбор услуги](../hubs/{hub["id"]}.md)')
        else:
            navigation.append('[Все товарные хабы](../hubs/README.md)')
        lines = ['# '+label, '', ' · '.join(navigation), '']
        for u,x in sorted(records.items()):
            if not u.startswith(prefix):
                continue
            lines.extend([f'## [{x["title"]}]({u})', '', x['summary'], ''])
            if u in examples:
                lines.extend(['Выбор услуги по товару — ' + ' · '.join(examples[u]), ''])
            lines.extend([f'Дата просмотра — {x["observed_on"]}', '', ''])
        (folder/(k+'.md')).write_text('\n'.join(lines))
    (folder/'README.md').write_text('\n'.join(links)+'\n')
    return groups, batch_counts, pending_counts


def publish_products(records, targets, added, errors, backfilled=()):
    got = len(added)
    dump('product-last-batch', [dict(url=url, **records[url]) for url in added])
    folder=ROOT/'products';folder.mkdir(exist_ok=True)
    progress=round(100*len(targets.intersection(records))/len(targets),2) if targets else 100
    groups, batch_counts, pending_counts = render_products(folder, records, targets, added, progress)
    for f in ['README.md','llms.txt']:
        p=ROOT/f;s=p.read_text()
        if 'products/README.md' not in s:
            i=s.index('- [');p.write_text(s[:i]+'- [Товарные карточки с сайта](products/README.md) · [Ход заполнения](data/product-progress.json)\n'+s[i:])
    stats=dict(updated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),workflow_run_id=os.getenv("GITHUB_RUN_ID"),batch=got,batch_with_summary=sum(bool(records[u]["summary"]) for u in added),total=len(records),with_summary=sum(bool(x['summary']) for x in records.values()),remaining=len(targets-records.keys()),retry=len(errors),groups=len(groups))
    stats['target_count']=len(targets)
    stats['batch_backfilled']=len(backfilled)
    stats['target_without_summary']=sum(not records[url]['summary'] for url in targets & records.keys())
    stats['completed_percent']=progress
    stats['batch_by_category']=dict(sorted(batch_counts.items()))
    stats['remaining_by_category']=dict(sorted(pending_counts.items()))
    history=optional('product-history', {})
    if not history:
        previous=optional('product-progress', {})
        if previous.get('workflow_run_id'):
            history[previous['workflow_run_id']]={k:previous[k] for k in ('updated_at','batch','batch_with_summary','total','remaining','retry')}
    if stats['workflow_run_id']:
        history[stats['workflow_run_id']]={k:stats[k] for k in ('updated_at','batch','batch_with_summary','total','remaining','retry')}
        dump('product-history',history)
    published_msk=datetime.fromisoformat(stats['updated_at']).astimezone(timezone(timedelta(hours=3))).strftime('%d.%m.%Y %H:%M')
    latest=['# Последняя партия товарных карточек','','[Каталог](README.md) · [JSON](../data/product-last-batch.json) · [Прогресс](../data/product-progress.json) · [История выгрузок](../data/product-history.json) · [Повторная проверка](../data/product-retry.json)','',f'Новых карточек — {got}. С описанием — {stats["batch_with_summary"]}. Категорий — {len(batch_counts)}. Время выгрузки — {published_msk} МСК.','',f'Заполнено {stats["target_count"] - stats["remaining"]} из {stats["target_count"]} карточек очереди ({stats["completed_percent"]}%). Вне очереди сохранено {stats["total"] - stats["target_count"] + stats["remaining"]} карточек. Осталось {stats["remaining"]}. Отложено до повторной проверки — {stats["retry"]}.','']
    latest.extend([f'Карточек очереди без аннотации — {stats["target_without_summary"]}. Дополнено прежних карточек — {len(backfilled)}.', ''])
    if backfilled:
        latest.extend(['## Дополненные карточки', ''])
        latest.extend(f'- [{records[url]["title"]}]({url})' for url in sorted(backfilled))
        latest.append('')
    labels={x['url']:x['name'] for x in read('hubs')}
    current=None
    for u in sorted(added,key=lambda url:(urlsplit(url).path.split('/')[2],records[url]['title'].casefold())):
        key=urlsplit(u).path.split('/')[2]
        if current!=key:
            current=key
            title=labels.get('https://redico.ru/produkciya/'+key+'/',key)
            latest.extend([f'## [{title}]({key}.md) · добавлено {batch_counts[key]} · осталось {pending_counts[key]}',''])
        item=records[u]
        latest.extend([f'### [{item["title"]}]({u})','',item['summary'],''])
    (folder/'latest.md').write_text('\n'.join(latest))
    dump('product-progress',stats)
    save_state('product-pages', dict(sorted(records.items())))


def run():
    started_at = datetime.now(timezone.utc)
    day = started_at.astimezone(MOSCOW).date().isoformat()
    records = read("product-pages")
    targets = {
        url for row in read("directory") if row["section"] == "products" and not row["in_library"]
        if (url := product_url(row["url"]))
    }
    incomplete = {url for url in targets & records.keys() if not records[url]["summary"].strip()}
    pending = (targets - records.keys()) | incomplete
    previous_errors = optional("product-retry", {})
    errors = {url: date for url, date in previous_errors.items() if url in pending}
    due = {url: retry_time(date) for url, date in errors.items()}
    queue = sorted(
        (url for url in pending if due.get(url, started_at) <= started_at),
        key=lambda url: (url in incomplete, url in due, due.get(url, started_at), url.split("/")[-2], url),
    )
    previous_backoff = optional("product-backoff", {})
    backoff = {}
    if previous_backoff and retry_time(previous_backoff["not_before"]) > started_at:
        backoff = previous_backoff

    LOG.info("Import started existing=%d pending=%d due=%d", len(records), len(pending), len(queue))
    added = {}
    backfilled = {}
    reasons = Counter()
    checked = 0
    consecutive_transient = 0
    stop = "queue_exhausted" if len(queue) <= BATCH_SIZE else "batch_limit"
    deadline = time.monotonic() + RUN_BUDGET_SECONDS
    if backoff:
        stop = "origin_backoff"
        LOG.warning("Origin paused until=%s reason=%s", backoff["not_before"], backoff["reason"])
    for url in ([] if backoff else queue[:BATCH_SIZE]):
        if time.monotonic() + REQUEST_INTERVAL >= deadline:
            stop = "time_budget"
            break
        time.sleep(REQUEST_INTERVAL)
        checked += 1
        try:
            item = product(url)
        except ProductRejected as error:
            rejection = error
        except (OSError, HTTPException) as error:
            cause = getattr(error, "reason", error)
            reason = "timeout" if isinstance(cause, TimeoutError) else "transport_error"
            rejection = ProductRejected(reason, detail=type(cause).__name__)
        else:
            if url not in records:
                added[url] = dict(item, observed_on=day)
            elif item["summary"].strip():
                # Only fill an empty field. Keep the published title and any
                # additional fields that the importer does not own.
                backfilled[url] = dict(records[url], summary=item["summary"], observed_on=day)
            if item["summary"].strip():
                errors.pop(url, None)
            else:
                errors[url] = (started_at.astimezone(MOSCOW).date() + PAGE_RETRY).isoformat()
                reasons["empty_summary"] += 1
            consecutive_transient = 0
            if checked % 25 == 0:
                LOG.info("Import in progress checked=%d added=%d", checked, len(added))
            continue

        reasons[rejection.reason] += 1
        now = datetime.now(timezone.utc)
        status = rejection.status or 0
        server_retry = retry_after_time(rejection.retry_after, now)
        throttled = status in BACKOFF_HTTP or status == 401
        transient = status == 408 or 500 <= status <= 599 or rejection.reason in {
            "timeout", "transport_error", "soft_error_page",
        }
        consecutive_transient = consecutive_transient + 1 if transient else 0
        if throttled or transient or rejection.reason == "redirect_retry_after":
            retry_at = server_retry or now + TRANSIENT_RETRY
            url_retry_at = max(retry_at, now + PAGE_RETRY) if status in {401, 403} else retry_at
            errors[url] = url_retry_at.isoformat()
        else:
            errors[url] = (now.astimezone(MOSCOW).date() + PAGE_RETRY).isoformat()
        LOG.warning(
            "Product deferred url=%s status=%s reason=%s detail=%s retry_at=%s",
            url, rejection.status, rejection.reason, rejection.detail, errors[url],
        )
        if throttled or (transient and server_retry) or consecutive_transient >= MAX_CONSECUTIVE_TRANSIENT_ERRORS:
            backoff = {"not_before": retry_at.isoformat(), "reason": rejection.reason}
            stop = "origin_backoff"
            LOG.warning("Origin paused until=%s reason=%s", backoff["not_before"], backoff["reason"])
            break

    if errors != previous_errors:
        save_state("product-retry", dict(sorted(errors.items())))
    if backoff != previous_backoff:
        save_state("product-backoff", backoff)

    if added or backfilled:
        if records.keys() & added.keys():
            raise RuntimeError("The new batch overlaps published product URLs")
        if not backfilled.keys() <= incomplete:
            raise RuntimeError("Cannot replace a published product summary")
        publish_products(records | added | backfilled, targets, added, errors, backfilled)
    annotated = sum(bool(item["summary"]) for item in added.values())
    LOG.info(
        "Import finished checked=%d added=%d annotated=%d backfilled=%d pending=%d retries=%d stop=%s rejected=%s",
        checked, len(added), annotated, len(backfilled),
        len(pending) - annotated - len(backfilled), len(errors), stop, dict(sorted(reasons.items())),
    )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    run()

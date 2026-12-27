"""Synchronize public REDICO tariffs; report other changes for editorial review.
No credentials, no HTML publishing, no automatic legal interpretation."""
import argparse
import datetime
import hashlib
import json
import re
import time
from html.parser import HTMLParser
from urllib.parse import urlparse
from urllib.request import Request, urlopen, HTTPRedirectHandler, build_opener
from urllib.error import HTTPError
from pathlib import Path
from render import read, dump, render, ROOT
from page_history import MSK, observe

HOST = "redico.ru"
HOME = "https://redico.ru/"
CASES = HOME + "kejsy/"
MAX_BYTES = 5_000_000
UA = "REDICO-Services-Sync/0.2 (public documentation; https://github.com/cezarpmp-cmd/redico-services)"

def normalize(x):
    return " ".join(x.replace("\u200b", "").split())

def allowed(url):
    p=urlparse(url)
    return p.scheme=="https" and p.hostname==HOST and not p.username and not p.password and p.port in (None,443)

class SafeRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not allowed(newurl): raise ValueError("Unexpected redirect outside REDICO")
        return super().redirect_request(req,fp,code,msg,headers,newurl)

def fetch(url):
    if not allowed(url): raise ValueError("URL outside allowlist")
    req=Request(url,headers={"User-Agent":UA,"Accept":"text/html,application/xhtml+xml","Accept-Encoding":"identity"})
    with build_opener(SafeRedirect()).open(req,timeout=22) as r:
        if not allowed(r.geturl()) or r.status!=200 or r.headers.get_content_type()!="text/html":
            raise ValueError("Unexpected response")
        raw=r.read(MAX_BYTES+1)
        if len(raw)>MAX_BYTES: raise ValueError("Response too large")
        return raw.decode(r.headers.get_content_charset() or "utf-8",errors="strict")

def dynamic_element(attrs):
    # Only explicit markers. Dates, prices, legal references and ordinary
    # aria-live regions can carry editorial information.
    return (("data-redico-dynamic" in attrs and
             (attrs["data-redico-dynamic"] or "").lower() in {"", "true", "1"})
            or (attrs.get("role") or "").lower() == "timer"
            or "post-views-count" in (attrs.get("class") or "").split())


class PageParser(HTMLParser):
    VOID={"area","base","br","col","embed","hr","img","input","link","meta","param","source","track","wbr"}
    SKIP={"script","style","noscript","svg","template","iframe","footer","nav","form"}
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stable_content = []
        self.stable_body = []
        self.stack=[];self.cards=[];self.current=None;self.title=[];self.h1=[];self.headings=[];self.content=[];self.body=[];self.has_main=False
    def handle_starttag(self,tag,attrs):
        a=dict(attrs)
        if tag in self.VOID:return
        self.stack.append((tag,a))
        if tag=="main":self.has_main=True
        if tag=="a" and a.get("data-ra-tariff"):
            if self.current is not None: raise ValueError("Nested tariff links")
            self.current={"id":a["data-ra-tariff"],"label":[],"scope":[],"price":[],"depth":len(self.stack)}
    def handle_startendtag(self,tag,attrs):
        if tag not in self.VOID:
            self.handle_starttag(tag,attrs);self.handle_endtag(tag)
    def handle_endtag(self,tag):
        idx=next((i for i in range(len(self.stack)-1,-1,-1) if self.stack[i][0]==tag),None)
        if idx is None:return
        if self.current and tag=="a" and idx+1==self.current["depth"]:
            q=self.current
            self.cards.append({k:normalize("".join(q[k])) if k!="id" else q[k] for k in ("id","label","scope","price")})
            self.current=None
        del self.stack[idx:]
    def handle_data(self,data):
        tags=[x[0] for x in self.stack]
        if set(tags)&self.SKIP:return
        t=normalize(data)
        if not t:return
        if "title" in tags:self.title.append(data)
        if "h1" in tags:self.h1.append(data)
        if self.current:
            c=self.current
            if any("ra-price-value" in a.get("class","").split() for _,a in self.stack):c["price"].append(data)
            elif "strong" in tags:c["label"].append(data)
            elif "small" in tags:c["scope"].append(data)
        stable = not any(dynamic_element(attrs) for _, attrs in self.stack)
        if "body" in tags:
            self.body.append(t)
            if stable:
                self.stable_body.append(t)
        if "main" in tags or "article" in tags:
            self.content.append(t)
            if stable:
                self.stable_content.append(t)

def parse(html):
    p=PageParser();p.feed(html);p.close()
    if not p.title or not p.h1:raise ValueError("Page missing title or H1")
    return p

def extract_cards(html):
    p=parse(html)
    result={}
    for card in p.cards:
        if card["id"] in result: raise ValueError("Duplicate tariff identifier")
        amount=re.fullmatch(r"(от\s+)?([0-9][0-9 ]*)\s*₽",card["price"],re.I)
        if not amount or not card["label"]:raise ValueError("Unrecognized tariff format")
        result[card["id"]]={**card,"amount_rub":int(amount[2].replace(" ","")),"price_type":"from" if amount[1] else "example"}
    return result

def reconcile(prices,actual,day):
    baseline={p["source_tariff_id"]:p for p in prices if p.get("source_tariff_id")}
    if not baseline or set(actual)!=set(baseline):
        raise ValueError("Tariff identities changed; no publication")
    review=[];updates=0
    for ident,p in baseline.items():
        a=actual[ident]
        if a["label"]!=p["source_label"] or a["scope"]!=p["source_scope"] or a["price_type"]!=p["price_type"]:
            review.append({"kind":"tariff_scope_changed","id":ident,"source_url":HOME});continue
        old=p["amount_rub"];new=a["amount_rub"]
        if not 100<=new<=10_000_000 or abs(new-old)*2>old:
            review.append({"kind":"tariff_large_change","id":ident,"source_url":HOME,"previous_rub":old,"observed_rub":new});continue
        if new!=old:
            p.update(amount_rub=new,observed_on=day);updates+=1
    return review,updates

def snapshot(p):
    # Keep the original text digest comparable with old snapshots.
    title=normalize("".join(p.title)); h1=normalize("".join(p.h1))
    content=" ".join(p.content or p.body)
    if len(content)<100:raise ValueError("Page content too short")
    if len(title)>400 or len(h1)>400:raise ValueError("Unexpected heading")
    stable = " ".join(p.stable_content if p.content else p.stable_body)
    result = {"title": title, "h1": h1, "sha256": hashlib.sha256(content.encode()).hexdigest()}
    if stable:
        result["content_sha256_v1"] = hashlib.sha256(stable.encode()).hexdigest()
    return result

def main():
    parser=argparse.ArgumentParser();parser.add_argument("--dry-run",action="store_true");args=parser.parse_args()
    day=datetime.datetime.now(MSK).date().isoformat()
    prices=read("pricing");services=read("services")
    state=read("site_snapshot"); pages=dict(state.get("pages",{}))
    pending=state.get("review_queue",[])
    # Main page is mandatory. Network/HTTP/structure failure -> no file changes.
    html=fetch(HOME)
    actual=extract_cards(html)
    reviews, count=reconcile(prices,actual,day)
    old_pending={ (x["kind"],x.get("id"),x.get("source_url")):x for x in pending if x["kind"] not in {"tariff_scope_changed","tariff_large_change","page_unavailable"} }
    for r in reviews:old_pending[(r["kind"],r.get("id"),r.get("source_url"))]=r
    targets=list(dict.fromkeys([s["service_url"] for s in services]+[CASES]+[h["url"] for h in read("hubs")]))
    observe(pages, old_pending, HOME, snapshot(parse(html)), day, review=False)
    successes=0
    succeeded=set()
    for url in targets:
        time.sleep(1.2)
        try:
            fresh=snapshot(parse(fetch(url)))
        except HTTPError as e:
            # Back off without hammering a protected or overloaded site.
            if e.code in (403,429,503):
                print(f"Stopped after HTTP {e.code}: {url}")
                break
            print(f"Skipped HTTP {e.code}: {url}")
            old_pending[("page_unavailable",None,url)]={"kind":"page_unavailable","source_url":url}
            continue
        except (OSError,ValueError,UnicodeError) as e:
            print(f"Skipped {url}: {type(e).__name__}")
            old_pending[("page_unavailable",None,url)]={"kind":"page_unavailable","source_url":url}
            continue
        successes+=1
        succeeded.add(url)
        observe(pages, old_pending, url, fresh, day)
    if not successes:raise RuntimeError("No detail pages retrieved; baseline preserved")
    # Keep previously unavailable entries for pages not processed in a partial run.
    if successes<len(targets):
        for url in targets:
            if url not in succeeded:
                old_pending[("page_unavailable",None,url)]={"kind":"page_unavailable","source_url":url}
    out={"source_url":HOME,"policy":"Public page metadata/digests; editorial review for content changes; confirmed homepage price identities only.", "pages":dict(sorted(pages.items())), "review_queue":sorted(old_pending.values(),key=lambda x:(x["kind"],x.get("source_url",""),x.get("id","")))}
    print(f"Matched {len(actual)} tariffs; {count} changed; {successes}/{len(targets)} detail pages; {len(out['review_queue'])} review items")
    if args.dry_run:return
    dump("pricing",prices);dump("site_snapshot",out);render()

if __name__=="__main__":main()

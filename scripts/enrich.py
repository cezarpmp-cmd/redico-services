"""Read a bounded batch of public REDICO product pages, one at a time."""
from datetime import datetime,timezone,timedelta
from html.parser import HTMLParser
from urllib.parse import urlsplit,urljoin
from urllib.request import build_opener,Request
from urllib.error import HTTPError
from collections import Counter, defaultdict
import re,time
from render import read,dump,ROOT
from sync_redico import SafeRedirect,UA,allowed,MAX_BYTES
from library_sync import clean

BATCH_SIZE=500
RUN_BUDGET_SECONDS=2700
PRODUCT_URL=re.compile(r'https://redico[.]ru/produkciya/[a-z0-9_-]+/[a-z0-9_/-]+/')

class Product(HTMLParser):
    def __init__(self):
        super().__init__()
        self.h=[];self.inside=False;self.desc='';self.canon='';self.block=False
    def handle_starttag(self,tag,attrs):
        a=dict(attrs)
        if tag=='h1':self.inside=True
        if tag=='meta':
            name=(a.get('name') or '').lower()
            if name=='description':self.desc=a.get('content') or ''
            if name=='robots' and 'noindex' in (a.get('content') or '').lower():self.block=True
        if tag=='link' and a.get('rel')=='canonical':self.canon=a.get('href') or ''
    def handle_endtag(self,t):
        if t=='h1':self.inside=False
    def handle_data(self,t):
        if self.inside:self.h.append(t)

def product(u):
    if not allowed(u) or not PRODUCT_URL.fullmatch(u):raise ValueError('scope')
    with build_opener(SafeRedirect()).open(Request(u,headers={'User-Agent':UA,'Accept-Encoding':'identity'}),timeout=15) as r:
        if r.geturl()!=u or r.status!=200 or r.headers.get_content_type()!='text/html':raise ValueError('redirect')
        raw=r.read(MAX_BYTES+1)
        if len(raw)>MAX_BYTES:raise ValueError('size')
        p=Product();p.feed(raw.decode('utf-8'));p.close()
    if p.block or (p.canon and urljoin(u,p.canon)!=u):raise ValueError('canonical')
    title=clean(' '.join(p.h));desc=clean(p.desc)
    if not 4<=len(title)<=230 or re.search('страница не найдена|ошибка 404|captcha|access denied|проверка браузера',title,re.I):raise ValueError('title')
    return {'title':title,'summary':desc if 25<=len(desc)<=550 else ''}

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

def run():
    import os
    day=datetime.now(timezone(timedelta(hours=3))).date()
    def load(n):return read(n) if (ROOT/'data'/(n+'.json')).exists() else {}
    records=load('product-pages');errors=load('product-retry')
    targets={x['url'] for x in read('directory') if x['section']=='products' and not x['in_library'] and PRODUCT_URL.fullmatch(x['url'])}
    errors={u:retry_on for u,retry_on in errors.items() if u in targets}
    queue=sorted((u for u in targets if u not in records and errors.get(u,'')<=day.isoformat()),key=lambda u:(u in errors,u.split('/')[-2],u))
    if not queue:return
    previous_urls=set(records)
    added=[]
    got=0;failures=0
    deadline=time.monotonic()+RUN_BUDGET_SECONDS
    for u in queue:
        if got>=BATCH_SIZE or time.monotonic()>=deadline:break
        time.sleep(2)
        try:
            item=product(u)
        except (OSError,ValueError) as e:
            if isinstance(e,HTTPError) and e.code in (403,429,503):print('Backoff',e.code);break
            errors[u]=(day+timedelta(days=7)).isoformat()
            failures+=1
            if failures>=5:break
            continue
        records[u]=dict(**item,observed_on=day.isoformat());errors.pop(u,None);got+=1;added.append(u)
        if got%25==0:print("Processed",got,flush=True)
    if not got:raise RuntimeError('No valid pages in batch')
    if len(set(added))!=got or set(records)-previous_urls!=set(added) or previous_urls.intersection(added):
        raise RuntimeError('Batch contains duplicate or unexpected URLs')
    dump('product-pages',dict(sorted(records.items())));dump('product-retry',errors)
    folder=ROOT/'products';folder.mkdir(exist_ok=True)
    progress=round(100*len(targets.intersection(records))/len(targets),2) if targets else 100
    groups, batch_counts, pending_counts = render_products(folder, records, targets, added, progress)
    for f in ['README.md','llms.txt']:
        p=ROOT/f;s=p.read_text()
        if 'products/README.md' not in s:
            i=s.index('- [');p.write_text(s[:i]+'- [Товарные карточки с сайта](products/README.md) · [Ход заполнения](data/product-progress.json)\n'+s[i:])
    stats=dict(updated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),workflow_run_id=os.getenv("GITHUB_RUN_ID"),batch=got,batch_with_summary=sum(bool(records[u]["summary"]) for u in added),total=len(records),with_summary=sum(bool(x['summary']) for x in records.values()),remaining=len(targets-records.keys()),retry=len(errors),groups=len(groups))
    stats['target_count']=len(targets)
    stats['completed_percent']=progress
    stats['batch_by_category']=dict(sorted(batch_counts.items()))
    stats['remaining_by_category']=dict(sorted(pending_counts.items()))
    history=load('product-history')
    if not history:
        previous=load('product-progress')
        if previous.get('workflow_run_id'):
            history[previous['workflow_run_id']]={k:previous[k] for k in ('updated_at','batch','batch_with_summary','total','remaining','retry')}
    if stats['workflow_run_id']:
        history[stats['workflow_run_id']]={k:stats[k] for k in ('updated_at','batch','batch_with_summary','total','remaining','retry')}
        dump('product-history',history)
    published_msk=datetime.fromisoformat(stats['updated_at']).astimezone(timezone(timedelta(hours=3))).strftime('%d.%m.%Y %H:%M')
    latest=['# Последняя партия товарных карточек','','[Каталог](README.md) · [JSON](../data/product-last-batch.json) · [Прогресс](../data/product-progress.json) · [История выгрузок](../data/product-history.json) · [Повторная проверка](../data/product-retry.json)','',f'Добавлено {got} карточек. С описанием — {stats["batch_with_summary"]}. Категорий — {len(batch_counts)}. Время выгрузки — {published_msk} МСК.','',f'Заполнено {stats["target_count"] - stats["remaining"]} из {stats["target_count"]} карточек очереди ({stats["completed_percent"]}%). Вне очереди сохранено {stats["total"] - stats["target_count"] + stats["remaining"]} карточек. Осталось {stats["remaining"]}. Отложено до повторной проверки — {stats["retry"]}.','']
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
    dump('product-last-batch',[dict(url=u,**records[u]) for u in added])
    dump('product-progress',stats);print(stats)
if __name__=='__main__':run()

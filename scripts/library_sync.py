"""Index the public REDICO editorial feed and public resource links."""
import re, json, time, html
from urllib.request import build_opener,Request
from urllib.parse import urljoin,urlsplit,unquote
from collections import Counter
from html.parser import HTMLParser
from sync_redico import HOME,SafeRedirect,UA,allowed,fetch
from render import ROOT,dump,read
feed=HOME+'llms-full.txt'
groups={'enciklopediya-sertifikacii-produkcii':'Энциклопедия','produkciya':'Каталог продукции','blog':'Блог','tests':'Испытания','guides':'Инструкции и услуги','resources':'Сервисы и справочники','forms':'Бланки и образцы','regions':'Регионы','training':'Обучение','regulations':'Технические регламенты'}
def group(path):
    first=path.strip('/').split('/')[0]
    if first in groups:return first
    for pattern,key in [('ispytan','tests'),('blank|obrazc|obrazec|zayavk','forms'),('obuchen|kurs|vebinar','training'),('tehnicheskie-reglament|tr-ts-|tr-eaes-','regulations'),('region|goroda|sertifikaciya-v-','regions'),('proverka|reestr|tnved|okpd|kalkulyator|perechni','resources')]:
        if re.search(pattern,path):return key
    return 'guides'
def clean(t):
    t=html.unescape(re.sub('<[^>]*>',' ',t))
    t=' '.join(t.split()).strip(' -*#:—•')
    if re.search(r'@|https?://|\+7[ (]|\b\d{10,}\b|(?:паспортные данные|ИНН|СНИЛС)\b',t,re.I):return ''
    return re.sub(r'[\[\]<>*|`\\]','',t)
def add(rows,url,title,desc='',kind=None):
    url=urljoin(HOME,url)
    u=urlsplit(url)
    if not allowed(url) or u.query or u.fragment or u.netloc!='redico.ru':return
    path=unquote(u.path)
    if not re.fullmatch(r'/[\w/.-]+',path) or '..' in path or re.search(r'wp-|login|private|admin|author/|/page/|/tag/|/feed/|/documents/|/reestr[^/]*/.+|/tnved/.+|/okpd[^/]*/.+|/sgr/\d|/user/|/account/',path,re.I):return
    title=clean(title)
    if not 4<=len(title)<=240:return
    rows.setdefault(url,dict(title=title,url=url,summary=clean(desc)[:650],section=kind or group(path)))
def extract(raw):
    rows={}
    for line in raw.splitlines():
        m=re.search(r'\[([^\]]+)\]\((https://redico\.ru/[^) ]*)\)(.*)',line)
        if m:add(rows,m[2],m[1],m[3]);continue
        m=re.search(r'(https://redico\.ru/[\w./%-]+)',line)
        if m:add(rows,m[1],line[:m.start()] or line[m.end():])
    return rows
class Links(HTMLParser):
    def __init__(self):super().__init__();self.links=[];self.href=None
    def handle_starttag(self,t,a):
        if t=='a':self.href=dict(a).get('href');self.txt=[]
    def handle_data(self,d):
        if self.href:self.txt.append(d)
    def handle_endtag(self,t):
        if t=='a' and self.href:self.links.append((self.href,' '.join(self.txt)));self.href=None
def main():
    with build_opener(SafeRedirect()).open(Request(feed,headers={'User-Agent':UA,'Accept-Encoding':'identity'}),timeout=45) as r:
        raw=r.read(16000001).decode('utf-8-sig')
        if len(raw.encode())>16000000 or '<html' in raw[:500].lower():raise ValueError('unexpected feed')
    rows=extract(raw)
    print('Feed size',len(raw),'entries',len(rows),'first headings', [clean(l)[:90] for l in raw.splitlines() if l.startswith('#')][:6])
    if len(rows)<100:raise ValueError('Unexpected public feed format')
    for s in read('services'):add(rows,s['service_url'],s['name'],s['description'])
    for h in read('hubs'):add(rows,h['url'],h['name'],h['summary'])
    paths=['','blog/','produkciya/','enciklopediya-sertifikacii-produkcii/','dokumenty/','obuchenie/','tr-ts/','perechni-tr-ts/']
    paths.extend(urlsplit(h['url']).path.lstrip('/') for h in read('hubs'))
    for path in dict.fromkeys(paths):
        time.sleep(2)
        p=Links()
        page=fetch(HOME+path)
        p.feed(page)
        for url,t in p.links:
            absolute=urljoin(HOME+path,url)
            u=urlsplit(absolute)
            if path=='dokumenty/' and u.path.startswith('/wp-content/uploads/') and re.fullmatch(r'/[a-zA-Z0-9_./%-]+',u.path) and u.path.lower().endswith(('.doc','.docx','.xlsx','.pdf','.xls')) and allowed(absolute) and u.netloc=='redico.ru' and not u.query and not u.fragment and '..' not in unquote(u.path) and clean(t):
                rows[absolute]=dict(title=clean(t)[:150],url=absolute,summary='Публичный шаблон со страницы redico.ru/dokumenty/',section='forms')
            if path.startswith('produkciya/') and u.path.startswith('/produkciya/') and len(t)<190:
                add(rows,absolute,t)
            if url.startswith(('/',HOME)) and len(t)<160 and (not path or urlsplit(url).path.startswith('/'+path)):
                add(rows,url,t)
    folder=ROOT/'library';folder.mkdir(exist_ok=True)
    records=sorted(rows.values(),key=lambda x:(x['section'],x['url']))
    if (ROOT/'data/library.json').exists() and len(records)<.9*len(read('library')):raise ValueError('Index shrank by over 10%')
    counts=Counter(x['section'] for x in records)
    index=['# Библиотека REDICO','',f'В каталоге {len(records)} уникальных ссылок. Аннотации из [публичного индекса REDICO]({feed}) отражают содержание сайта на момент выгрузки. Уточняйте актуальность требований по [официальным источникам](../normative/README.md).','','[Услуги](../README.md) · [Хабы](../hubs/README.md) · [JSON](../data/library.json)','']
    for k,n in groups.items():
        subset=[x for x in records if x['section']==k]
        if subset:index.append(f'- [{n}]({k}.md) — {len(subset)}')
        links=['# '+n,'','[К оглавлению](README.md)','']
        for j in range(0,len(subset),100):
            batch=subset[j:j+100];name=f'{k}-{j//100+1:03}.md'
            links.append(f'- [{j+1}–{j+len(batch)} · {batch[0]["title"][:65]}]({name})')
            parts=['# '+n,f'\n[Все разделы](README.md) · [Список страниц]({k}.md)\n']
            for x in batch:parts.extend([f'## [{x["title"]}]({x["url"]})','',x['summary'],''])
            (folder/name).write_text('\n'.join(parts))
        (folder/(k+'.md')).write_text('\n'.join(links)+'\n')
        for old in folder.glob(k+'-[0-9][0-9][0-9].md'):
            if int(old.stem.split('-')[-1])>(len(subset)+99)//100:old.unlink()
    (folder/'README.md').write_text('\n'.join(index)+'\n')
    dump('library',records);stats=dict(total=len(records),summaries=sum(bool(x['summary']) for x in records),sections=dict(counts),source=feed)
    dump('library-stats',stats);print(stats)
if __name__=='__main__':main()

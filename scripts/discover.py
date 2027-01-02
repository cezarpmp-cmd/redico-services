"""Public sitemap discovery and cross-topic index for the REDICO library."""
import re,time,json
from urllib.parse import urlsplit,unquote
from urllib.request import build_opener,Request
from xml.etree import ElementTree as ET
from collections import defaultdict,Counter
from sync_redico import HOME,SafeRedirect,UA,allowed,fetch
from library_sync import Links,clean
from render import read,dump,ROOT
topics={
'lab':('Испытания и протоколы','испытан|лаборатор|протокол'),
'imports':('Импорт и таможня','импорт|тамож|ввоз|тн вэд'),
'notification':('Нотификация и связь','нотификац|шифров|радиоэлектрон|средств.{1,4}связи'),
'registration':('СГР и санитарные требования',r'\bсгр\b|госрегистрац|санитарн'),
'labels':('Маркировка и этикетки','маркиров|этикет|честный знак'),
'markets':('Маркетплейсы','маркетплейс|wildberries|ozon|озон|вайлдберриз'),
'industrial':('Машины и оборудование','оборудован|станк|станок|под давлением'),
'food':('Продукты питания','пищев|питани|молочн|мясн|напитк'),
'kids':('Детские товары','детск|игруш|подростк'),
'beauty':('Косметика и парфюмерия','космет|парфюм'),
'chem':('Химические продукты','химическ|бытовая химия|реагент|лакокрасоч'),
'electro':('Электроника','электрон|электротех|аккумулятор|электрическ'),
'light':('Одежда, обувь и текстиль','одежд|обув|текстил|бельё|белья'),
'docs':('Техническая документация','техническ.{1,4} услови|паспорт безопасности|руководство по эксплуатации|обоснование безопасности'),
'origin':('Происхождение и закупки','происхожден|тендер|госзакуп|ст-1\\b'),
'fire':('Пожарная безопасность','пожарн|огнестойк')}
def xml(url):
    if not allowed(url) or urlsplit(url).query:raise ValueError('invalid sitemap URL')
    time.sleep(2)
    with build_opener(SafeRedirect()).open(Request(url,headers={'User-Agent':UA,'Accept-Encoding':'identity'}),timeout=30) as f:
        b=f.read(12000001)
    if len(b)>12000000 or b'<!DOCTYPE' in b.upper():raise ValueError('unexpected XML')
    root=ET.fromstring(b)
    return [x.text.strip() for x in root.iter() if x.tag.split('}')[-1]=='loc' and x.text and allowed(x.text.strip())]
def category(u):
    p=urlsplit(u)
    if p.query or p.fragment or p.netloc!='redico.ru' or not re.fullmatch(r'/[a-zA-Z0-9_/-]+/',p.path) or re.search('/(page|tag|author|user|wp-admin|feed|attachment|private)/',p.path):return
    if p.path.startswith('/produkciya/'):return 'products'
    if p.path.startswith('/blog/'):return 'blog'
    if re.match('/(sertifikaciya-(v|vo)-|regiony/|goroda/|regions/|geografiya/)',p.path):return 'regions'
    if p.path.startswith(('/ispytaniya/','/ispytaniya-','/ispytanie-')):return 'testing'
    if p.path.startswith(('/tr-ts/','/perechni-tr-ts/','/obuchenie/','/uslugi/')):return 'other'
MIXED_MAP = HOME + 'redico-coverage-registry-products-sitemap.xml'

def include_map(url):
    # This mixed sitemap also contains two products. category() still excludes registry rows.
    if url == MIXED_MAP:
        return True
    return url.endswith('.xml') and not re.search(
        'tnved|reestr|documents|sgr|okpd|author|attachment|post_tag|encycl|enciklop|registry', url, re.I)

def run():
    lib=read('library');known={x['url']:x for x in lib};found=defaultdict(set);folder=ROOT/'directory';folder.mkdir(exist_ok=True)
    cards=read('product-pages') if (ROOT/'data/product-pages.json').exists() else {}
    for u in known:
        if category(u):found[category(u)].add(u)
    sources=[]
    try:
        urls=xml(HOME+'sitemap.xml')
        maps=[u for u in urls if include_map(u)]
        print('map count',len(maps),'sample',[urlsplit(u).path for u in maps[:15]])
        for u in urls:
            if category(u):found[category(u)].add(u)
        for m in sorted(maps,key=lambda x:(not bool(re.search('product|produkci|page|blog|region|post-',x)),x))[:16]:
            for u in xml(m):
                if m == MIXED_MAP and category(u) != 'products':continue
                if category(u):found[category(u)].add(u)
            sources.append(m)
    except (OSError,ValueError,ET.ParseError) as e:
        print('Map scan interrupted',type(e).__name__)
        if (ROOT/'data/directory.json').exists():raise
    titles={}
    for path in ['sertifikaciya-v-rossii/','blog/']:
        time.sleep(2);p=Links();p.feed(fetch(HOME+path))
        for u,t in p.links:
            from urllib.parse import urljoin
            u=urljoin(HOME+path,u)
            if category(u) and allowed(u) and 4<=len(clean(t))<=130:
                titles[u]=clean(t);found[category(u)].add(u)
    names={'products':'Товарные страницы','regions':'Страны и города','blog':'Публикации блога','testing':'Испытания','other':'Услуги, обучение и регламенты'}
    index=['# Навигатор по материалам REDICO','','[Библиотека с аннотациями](../library/README.md) · [Инструменты](../guides/tools.md) · [Товарные хабы](../hubs/README.md)','','## Разделы сайта','','В списках объединены ссылки из библиотеки и карты сайта. Если заголовок неизвестен, показан путь страницы. Доступность каждого адреса отдельно не проверялась.','']
    if (folder / 'protocols' / 'README.md').is_file():
        index[4:4] = [
            '[Каталог протоколов испытаний](protocols/README.md) · [JSON каталога](../data/protocol-catalog.json)',
            '',
        ]
    data=[];written=set()
    def save(name,lines):
        written.add(name);(folder/name).write_text('\n'.join(lines)+'\n')
    def section(k,n,rows):
        if not rows:return
        index.append(f'- [{n}]({k}.md) — {len(rows)}')
        nav=['# '+n,'','[К навигатору](README.md)','']
        for j in range(0,len(rows),150):
            piece=rows[j:j+150];fn=f'{k}-{j//150+1:03}.md'
            nav.append(f'- [{j+1}–{j+len(piece)} · {piece[0][0][:60]}]({fn})')
            save(fn,['# '+n,'',f'[Все страницы раздела]({k}.md) · [Навигатор](README.md)','']+[f'- [{title}]({u})' for title,u in piece])
        save(k+'.md',nav)
    for k,n in names.items():
        listing=[]
        for u in sorted(found[k]):
            title=cards.get(u,{}).get("title") or known.get(u,{}).get('title') or titles.get(u)
            data.append(dict(url=u,title=title,section=k,in_library=u in known))
            listing.append((title or urlsplit(u).path,u))
        section(k,n,listing)
    if (ROOT/'data/directory.json').exists() and len(data)<len(read('directory'))*.9:raise ValueError('Unexpected directory shrinkage')
    index+=['','## Поиск по темам','','Подборки пересекаются. Темы определены по словам в заголовках и аннотациях. Совпадение не устанавливает обязательность оформления документа.','']
    lib.extend(dict(url=u,**x) for u,x in cards.items() if u in found['products'] and u not in known)
    stats={}
    for k,(n,pattern) in topics.items():
        rows=sorted((x['title'],x['url']) for x in lib if re.search(pattern,x['title']+' '+x['summary'],re.I))
        stats[k]=len(rows);section(k,n,rows)
    save('README.md',index)
    for f in folder.glob('*.md'):
        if f.name not in written and re.fullmatch(r'[a-z]+(-[0-9]+)?\.md',f.name):f.unlink()
    for name in ['README.md','llms.txt']:
        file=ROOT/name
        text=file.read_text()
        if 'directory/README.md' not in text:
            at=text.index('- [')
            file.write_text(text[:at]+'- [Тематический навигатор и разделы сайта](directory/README.md) · [Статистика охвата](data/directory-stats.json)\n'+text[at:])
    dump('directory',data)
    report=dict(total=len(data),additional=sum(not x['in_library'] for x in data),sections=dict(Counter(x['section'] for x in data)),topics=stats,maps=sources)
    dump('directory-stats',report);print(str(report)[:850])
if __name__=='__main__':run()

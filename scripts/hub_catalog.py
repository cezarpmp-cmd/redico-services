"""Build the GitHub hub pages and the searchable, offline HTML catalogue."""
import json
from pathlib import Path
from render import read, write, ROOT, esc

def link(h):
    return f'[{h["name"]}]({h["id"]}.md)'


def build():
    hubs = read('hubs')
    by_id = {h['id']: h for h in hubs}
    services = {s['id']: s for s in read('services')}
    cases = {c['id']: c for c in read('cases')}
    children = {key: [h for h in hubs if h['parent'] == key] for key in by_id}
    videos = sum(h.get('format') != 'text' for h in hubs)
    index = ['# REDICO · Товарные хабы',
             f'**Разделов — {len(hubs)}** · В каждом есть примеры продукции. Видеопамяток — {videos}.',
             '[Карточки товаров](../products/README.md) · [Все услуги](../README.md) · [Каталог REDICO](https://redico.ru/produkciya/)',
             '| Товарная группа | Специализированные разделы |\n|---|---|']
    for h in sorted(hubs, key=lambda a:a['name']):
        if not h['parent']:
            index[-1] += '\n| '+link(h)+' | '+(' · '.join(map(link,children[h['id']])) or '—')+' |'
    write('hubs/README.md','\n\n'.join(index)+'\n')
    for h in hubs:
        slug = h['id']
        group = h['url'].split('/')[4]
        parent = by_id.get(h['parent'])
        nav = ['[Все хабы](README.md)']
        if parent:
            nav.append(link(parent))
        nav.append(f'[Карточки группы](../products/{group}.md)')
        page = [' · '.join(nav), '# '+h['name'], '> **С чего начать**<br>\n> '+h['summary']]
        source = f'[Страница на redico.ru]({h["url"]})'
        if h.get('format') == 'text':
            page.append(source)
        else:
            video = f'../media/hubs/{slug}'
            page.extend([f'[![Видеопамятка по теме «{h["name"]}»]({video}.png)]({video}.mp4)',
                         f'**[Видеопамятка · 35 секунд]({video}.mp4)** · ' + source])
        if children[slug]:
            page.extend(['## Подразделы',' · '.join(map(link,children[slug]))])
        if slug in ('sport','protection'):
            page.append('См. также '+link(by_id['sport' if slug=='protection' else 'protection']))
        if slug == 'sport':
            page.append('Детский ассортимент — '+link(by_id['kids']))
        if slug == 'gostr':
            page.append('Само присутствие товара в каталоге не подтверждает, что изделие входит в перечень.')
        page += ['## Примеры комплектующих' if slug=='storage' else '## Карточки по теме',
                 '\n'.join(f'- [{title}]({url})' for title,url in zip(h['product_labels'],h['product_urls'])),
                 '## Выбор услуги',
                 '| Направление | Что проверить |\n|---|---|\n'+'\n'.join(
                     f'| [{esc(services[k]["name"])}](../services/{k}.md) | {esc(h["guidance"][k])} |' for k in h['service_ids'])]
        if h['case_ids']:
            page += ['## Примеры из портфолио REDICO','\n'.join(
                f'- [{cases[k]["company"]} · {cases[k]["title"]}](../cases/{k}.md)' for k in h['case_ids'])]
        page += ['## Расчёт проекта',h['request'],
                 '**[Запросить расчёт](https://redico.ru/kontakty/)** · [Примеры стоимости](../PRICING.md) · [Нормативные источники](../normative/README.md)',
                 'По теме — '+' · '.join(h['keywords'])]
        write(f'hubs/{slug}.md','\n\n'.join(page)+'\n')
    payload = dict(hubs=hubs,services={k:[s['name'],s['service_url']] for k,s in services.items()},
                   cases={k:[c['company']+' · '+c['title'],c['source_url']] for k,c in cases.items()})
    template = (ROOT/'scripts/catalog.template.html').read_text()
    write('index.html',template.replace('/*DATA*/',json.dumps(payload,ensure_ascii=False).replace('</','<\\/')))


if __name__ == '__main__':
    build()

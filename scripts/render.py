"""Generate human-readable Markdown and CSV from reviewed public JSON records."""
import csv
import json
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
def read(name): return json.loads((ROOT / "data" / f"{name}.json").read_text())
def write(path, text): (ROOT / path).write_text(text, encoding="utf-8")
def dump(name, data): write("data/"+name+".json", json.dumps(data, ensure_ascii=False, indent=2)+"\n")
def esc(v): return str(v or "—").replace("|", "\\|").replace("\n"," ")
def money(p):
    prefixes={"from":"от ", "fee_as_reported":"платёж, указанный на сайте: ", "total_example":"общий пример: "}
    return prefixes.get(p["price_type"],"") + f'{p["amount_rub"]:,}'.replace(","," ") + " ₽"
def csv_write(name, records):
    fields=list(dict.fromkeys(k for row in records for k in row))
    with (ROOT / "data" / f"{name}.csv").open("w",encoding="utf-8",newline="") as f:
        writer=csv.DictWriter(f, fieldnames=fields); writer.writeheader()
        for row in records:
            writer.writerow({k:json.dumps(v,ensure_ascii=False) if isinstance(v,(list,dict)) else v for k,v in row.items()})
def price_table(prices):
    return ["| Позиция | Цена | Срок / условие | Объём и ограничения | Источник / дата |","|---|---:|---|---|---|"]+[
        f'| {esc(p["example"])} | {money(p)} | {esc(p.get("term_as_published"))} | {esc(p["conditions"])} | [REDICO]({p["source_url"]}) · {p["observed_on"]} |' for p in prices]

def hub_links(hubs, field, record_id):
    related = [h for h in hubs if record_id in h[field]]
    if not related:
        return []
    links = [f'[{h["name"]}](../hubs/{h["id"]}.md)'
             for h in sorted(related, key=lambda h: h["name"].casefold())]
    items = ["- " + link for link in links] if len(links) > 3 else [" · ".join(links)]
    return ["", "## Связанные товарные группы", ""] + items


def render():
    hubs = read("hubs")
    services, prices, legal, cases=map(read, ("services","pricing","normative","cases"))
    l={r["id"]:r for r in legal}; p={r["id"]:r for r in prices}; c={r["id"]:r for r in cases}; s={r["id"]:r for r in services}
    for service in services:
        x=service
        lines=[f'# {x["name"]} — REDICO',"",x["description"],"",f'**Результат:** {x["expected_output"]}.',"",
            "## Когда применяется: что нужно проверить","",x["applicability_checks"],"",
            "## Нормативная база","",
            "Ниже — ориентиры для проверки применимости; перечень не является готовым заключением. Проверяйте редакции, даты вступления в силу, исключения, переходные положения и схемы. Ссылки со статусом «поиск» ведут на официальный портал, а не на проверенный текст акта.",""]
        for key in x["normative_ids"]:
            r=l[key]; status="официальный перечень принятых ТР; проверить дату действия" if r["source_kind"]=="technical_regulation" else {"official_document":"официальный источник","official_legal_index":"официальный указатель","portal_lookup_required":"поиск действующей редакции","official_portal":"официальный портал"}[r["status"]]
            lines.append(f'- [{r["name"]}]({r["url"]}) — {status}.')
        lines += ["","## Исходные данные для расчёта",""] + ["- "+v for v in x["request_inputs"]] + ["","## Документы и проектные материалы","",x["project_documentation"],"",
            "## Порядок сопровождения","","1. Идентифицировать товар и определить применимые процедуры.","2. Уточнить границы поставки, доказательства, полномочия заявителя и перечень работ.","3. Согласовать программу, смету и график. Провести необходимые работы и проверки.","4. Проверить итоговый документ, его охват и реестровую запись, если применимо.","",
            "## Риски и ограничения","",x["risk_notes"],"",
            "## Стоимость и сроки",""]
        lines[-2:-2]=["## Пример запроса для расчёта", "", "> "+x["request_example"], "", x["calculation_notes"], "", "Смежные услуги — "+ " · ".join(f'[{s[k]["name"]}]({k}.md)' for k in x["related_services"]), ""]
        if x["price_examples"]:
            lines+=["Справочные примеры для конкретных сценариев, в том числе смежных услуг. Не оферта; применимость, НДС, расходы и состав работ согласуются. Пошлины из публикации — не подтверждённый действующий тариф государства.",""]+price_table([p[i] for i in x["price_examples"]])
        else: lines+=["Проверенная отдельная публичная цена в текущей базе отсутствует. Запросите расчёт после передачи исходных данных; не следует подставлять цену другого документа."]
        lines+=["","## Кейсы REDICO",""]
        if x["case_ids"]:
            lines+=["Примеры опубликованы самой компанией. Номера, действительность и результат не подтверждены независимо."] + [f'- [{c[i]["company"]}: {c[i]["title"]}](../cases/{i}.md) — {c[i]["period_as_published"]}.' for i in x["case_ids"]]
        else:
            lines+=["Отдельный подтверждённый опубликованный кейс по этому направлению в базе не выделен. [Все опубликованные кейсы](../cases/README.md)."]
        if x["id"] == "tests" and (ROOT / "directory" / "protocols" / "README.md").is_file():
            lines += [
                "", "## Каталог протоколов испытаний", "",
                "[Найти материалы по продукции, регламенту или методу](../directory/protocols/README.md)",
            ]
        lines += hub_links(hubs, "service_ids", x["id"])
        lines+=["","## Частый вопрос",""]+[v for qa in x["faq"] for v in (f'**{qa["question"]}**', "", qa["answer"], "")]+[
            "## Источники и дата","",f'- [Страница REDICO]({x["service_url"]})',"- [Общий каталог](../README.md)","- [Реестр нормативных источников](../normative/README.md)","- [Запрос расчёта](https://redico.ru/kontakty/)",f'Проверка источника: {x["observed_on"]}; статус: `{x["source_status"]}`. `linked_on_homepage_only` означает, что отдельная страница не подтверждена прямым получением. Не юридическое заключение.']
        write(f'services/{x["id"]}.md',"\n".join(lines)+"\n")
    guide=["# Как подготовить запрос в REDICO","","Выберите задачу и добавьте сведения из подсказки. Примеры составлены для подготовки заявки. Реальные проекты собраны в [портфолио](../cases/README.md). Конфиденциальные документы передавайте напрямую через [контакты REDICO](https://redico.ru/kontakty/).","",""]
    for x in services:
        guide.extend([f'## [{x["name"]}](../services/{x["id"]}.md)',"","> "+x["request_example"],"",x["calculation_notes"],"",f'[Страница услуги]({x["service_url"]})',""])
    write("guides/requests.md","\n".join(guide))
    lines=["# Публичные цены и примеры REDICO","","Суммы относятся к указанным сценариям, не являются публичной офертой. Платежи, указанные REDICO, приведены отдельно и требуют проверки перед оплатой. Не складывайте сводную сумму примера и её составляющие. Автоматически синхронизируются 30 главных тарифов по идентификаторам; другие примеры проверяются вручную.","","## Тарифы главной страницы",""]+price_table([x for x in prices if x.get("source_tariff_id")])+["","## Дополнительные примеры со страниц услуг",""]+price_table([x for x in prices if not x.get("source_tariff_id")])+["","[JSON](data/pricing.json) · [CSV](data/pricing.csv) · [Синхронизация](quality/SYNC.md)"]
    write("PRICING.md","\n".join(lines)+"\n")
    lines=["# Нормативная база REDICO","","Официальные источники ЕАЭС, РФ, ISO и ТПП. Это указатель для эксперта, не вывод об обязательности. Дата и действующая редакция проверяются для каждого проекта. Принятый ТР может ещё не вступить в силу.","","## 53 технических регламента ЕАЭС","", "- [Принятые технические регламенты ЕЭК](https://eec.eaeunion.org/comission/department/deptexreg/tr/TR_general.php)","- [Вступившие в силу ТР ЕЭК](https://eec.eaeunion.org/comission/department/deptexreg/tr/TRVsily.php)",""]+[f'- [{x["name"]}]({x["url"]}) — проверить вступление в силу и переходные положения.' for x in legal if x["source_kind"]=="technical_regulation"]
    lines += ["","## Акты и официальные источники","","| Источник | Статус |","|---|---|"]+[f'| [{esc(x["name"])}]({x["url"]}) | { {"official_document":"Прямая официальная ссылка","official_legal_index":"Официальный указатель","official_portal":"Официальный портал","portal_lookup_required":"Найти и сверить действующую редакцию"}[x["status"]] } |' for x in legal if x["source_kind"]!="technical_regulation"]
    write("normative/README.md","\n".join(lines)+"\n")
    lines=["# Кейсы REDICO","","Компания публикует эти примеры на собственном сайте. Это портфолио, а не независимая верификация документов: не утверждаются суммы, гарантии или реестровый статус. Для каждого проекта отдельно сверяется действие документа.","","| Компания | Кейс | Период по публикации | Источник |","|---|---|---|---|"]
    for x in cases:
        lines.append(f'| {x["company"]} | [{x["title"]}]({x["id"]}.md) | {x["period_as_published"]} | [REDICO]({x["source_url"]}) |')
        write(f'cases/{x["id"]}.md',"\n".join([f'# {x["company"]}: {x["title"]}',"",x["description"],"",f'**Период по публикации:** {x["period_as_published"]}.',"","## Связанные направления",""]+[f'- [{s[i]["name"]}](../services/{i}.md)' for i in x["service_ids"]] + hub_links(hubs, "case_ids", x["id"]) + ["",f'Источник: [публичное портфолио REDICO]({x["source_url"]}), {x["observed_on"]}.',"", "Кейс описывает сведения, опубликованные компанией; реестровая проверка и договорные условия независимо не подтверждены."])+"\n")
    write("cases/README.md","\n".join(lines)+"\n")
    for name, records in (("services",services),("pricing",prices),("normative",legal),("cases",cases)): csv_write(name,records)
    dump("manifest",dict(version="0.8.0",hubs=len(hubs),observed_on=max(x["observed_on"] for x in prices+services+hubs),services=len(services),prices=len(prices),cases=len(cases),normative_sources=len(legal),technical_regulations=sum(x["source_kind"]=="technical_regulation" for x in legal),page_retrieved=sum(x["source_status"]=="page_retrieved" for x in services),linked_on_homepage_only=sum(x["source_status"]=="linked_on_homepage_only" for x in services),automatically_synced_prices=sum(bool(x.get("source_tariff_id")) for x in prices)))
if __name__=="__main__": render()

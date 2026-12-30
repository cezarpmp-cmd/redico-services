import copy
import re
import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
from sync_redico import extract_cards, reconcile, allowed, parse
from render import read, ROOT

def fixture(prices):
    rows=[]
    for p in prices:
        amount=("от " if p["price_type"]=="from" else "")+format(p["amount_rub"],",").replace(",","&nbsp;")
        rows.append(f'<a data-ra-tariff="{p["source_tariff_id"]}"><span class="ra-price-subject"><strong>{p["source_label"]}</strong><small>{p["source_scope"]}</small></span><span class="ra-price-value rd-tariff-amount"><span>{amount}</span>&nbsp;₽</span></a>')
    return '<html><head><title>REDICO</title></head><body><main><h1>REDICO</h1>'+''.join(rows)+'</main></body></html>'
class Tests(unittest.TestCase):
    def setUp(self): self.prices=[p for p in read("pricing") if p.get("source_tariff_id")]
    def test_links(self):
        services=read("services");prices=read("pricing");legal=read("normative");cases=read("cases")
        for arr in (services,prices,legal,cases):self.assertEqual(len(arr),len({x["id"] for x in arr}))
        self.assertEqual(len(services),67);self.assertEqual(len(self.prices),30)
        for s in services:
            self.assertTrue(set(s["normative_ids"])<={x["id"] for x in legal})
            self.assertTrue(set(s["price_examples"])<={x["id"] for x in prices})
            self.assertTrue(set(s["case_ids"])<={x["id"] for x in cases})
            self.assertTrue((ROOT/"services"/(s["id"]+".md")).exists())
            self.assertTrue(allowed(s["service_url"]))
    def test_hubs(self):
        hubs=read("hubs")
        ids={s["id"] for s in read("services")}
        self.assertEqual(len(hubs), read("manifest")["hubs"])
        self.assertEqual(len({h["id"] for h in hubs}), len(hubs))
        self.assertEqual(len({h["url"] for h in hubs}), len(hubs))
        index = (ROOT / "hubs/README.md").read_text()
        for hub in hubs:
            self.assertIn(f'[{hub["name"]}]({hub["id"]}.md)', index)
        for h in hubs:
            self.assertTrue(allowed(h["url"]))
            self.assertTrue(set(h["service_ids"])<=ids)
            self.assertTrue(set(h["case_ids"])<={c["id"] for c in read("cases")})
        for x in read("services"):
            self.assertTrue(set(x["related_services"])<=ids)
        for path in ROOT.rglob("*.md"):
            for link in re.findall(r'\]\(([^)]+)\)',path.read_text()):
                if not link.startswith(("https:", "http:", "#")):
                    self.assertTrue((path.parent/link.split("#")[0]).exists(),link)
    def test_bidirectional_hub_links(self):
        hubs = read("hubs")
        for folder, field in (("services", "service_ids"), ("cases", "case_ids")):
            for hub in hubs:
                page = (ROOT / "hubs" / (hub["id"] + ".md")).read_text()
                links = re.findall(rf"\]\(\.\./{folder}/([^/)]+)\.md\)", page)
                self.assertCountEqual(links, hub[field], hub["id"])
            for record in read(folder):
                page = (ROOT / folder / (record["id"] + ".md")).read_text()
                links = re.findall(r"\]\(\.\./hubs/([^/)]+)\.md\)", page)
                expected = [h["id"] for h in hubs if record["id"] in h[field]]
                self.assertCountEqual(links, expected, record["id"])

    def test_hub_media_and_search(self):
        hubs = read("hubs")
        narration = read("hub-narration")
        video_ids = {h["id"] for h in hubs if h.get("format") != "text"}
        self.assertGreaterEqual(len(video_ids), 60)
        self.assertEqual(set(narration), video_ids)
        self.assertEqual(video_ids, set(read("hub-voice-text")))
        self.assertEqual({h["id"] for h in hubs} - video_ids, {"tobacco"})
        for h in hubs:
            with self.subTest(hub=h["id"]):
                slug = h["id"]
                page = (ROOT / "hubs" / f"{slug}.md").read_text()
                self.assertEqual(len(h["product_labels"]), len(h["product_urls"]))
                self.assertGreaterEqual(len(set(h["keywords"])), 2)
                for phrase in h["keywords"]:
                    self.assertIn(phrase, page)
                self.assertTrue((ROOT / "media/icons" / (h["icon"] + ".svg")).is_file())
                if slug not in video_ids:
                    self.assertNotIn("media/hubs/", page)
                    self.assertNotIn("Видеопамятка", page)
                    continue
                self.assertEqual(narration[slug], [
                    h["name"] + ".", h["summary"], "Примеры. " + ". ".join(h["product_labels"]) + "."
                ])
                for ext in ("mp4", "png"):
                    path = f"media/hubs/{slug}.{ext}"
                    self.assertIn(path, page)
                    self.assertGreater((ROOT / path).stat().st_size, 1000)

    def test_hub_examples(self):
        cards = read("product-pages")
        for hub in read("hubs"):
            with self.subTest(hub=hub["id"]):
                page = (ROOT / "hubs" / (hub["id"] + ".md")).read_text()
                section = re.search(
                    r"^## (?:Карточки по теме|Примеры комплектующих)\n(.*?)(?=^## |\Z)",
                    page, re.MULTILINE | re.DOTALL,
                )
                self.assertIsNotNone(section)
                urls = re.findall(r"\]\(([^)]+)\)", section.group(1))
                self.assertCountEqual(urls, hub["product_urls"])
                self.assertGreaterEqual(len(urls), 2)
                self.assertEqual(len(urls), len(set(urls)))
                self.assertFalse(set(urls) - cards.keys())

    def test_product_example_backlinks(self):
        expected = {}
        for hub in read("hubs"):
            for url in hub["product_urls"]:
                expected.setdefault(url, set()).add(hub["id"])
        actual = {}
        for path in (ROOT / "products").glob("*.md"):
            if path.name in {"README.md", "latest.md"}:
                continue
            for card in path.read_text().split("\n## ")[1:]:
                heading, _, body = card.partition("\n")
                links = re.findall(r"\]\(\.\./hubs/([^/)]+)\.md\)", body)
                if links:
                    url = heading.rsplit("](", 1)[1].removesuffix(")")
                    self.assertEqual(path.stem, url.split("/")[4])
                    self.assertEqual(len(links), len(set(links)))
                    actual[url] = set(links)
        self.assertEqual(actual, expected)

    def test_product_groups_have_hubs(self):
        groups = {url.split("/")[4] for url in read("product-pages")}
        hubs = {h["url"]: h for h in read("hubs")}
        index = (ROOT / "products/README.md").read_text()
        for group in groups:
            with self.subTest(group=group):
                hub = hubs[f"https://redico.ru/produkciya/{group}/"]
                self.assertIn(f'[{hub["name"]}]({group}.md)', index)
                page = (ROOT / "products" / f"{group}.md").read_text()
                self.assertIn(f'[Выбор услуги](../hubs/{hub["id"]}.md)', page)

    def test_tobacco_import_and_navigation(self):
        from tempfile import TemporaryDirectory
        from enrich import render_products
        root = "https://redico.ru/produkciya/tobacco/"
        hub = next(h for h in read("hubs") if h["url"] == root)
        self.assertEqual((hub["id"], hub["format"]), ("tobacco", "text"))
        self.assertIn(root, {r["url"] for r in read("directory") if r["section"] == "products"})
        records = {u: r for u, r in read("product-pages").items() if u.startswith(root)}
        self.assertGreaterEqual(len(records), 21)
        self.assertTrue(set(hub["product_urls"]) <= records.keys())
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            render_products(folder, records, set(records), records, 100)
            page = (folder / "tobacco.md").read_text()
            self.assertIn(f'[{hub["name"]}](tobacco.md)', (folder / "README.md").read_text())
            self.assertIn("[Выбор услуги](../hubs/tobacco.md)", page)
            self.assertEqual(page.rstrip(), (ROOT / "products/tobacco.md").read_text().rstrip())
            self.assertEqual(page.count("](../hubs/tobacco.md)"), 1 + len(hub["product_urls"]))

    def test_hub_navigation(self):
        from urllib.parse import urljoin
        hubs = {h["url"]: h["id"] for h in read("hubs")}
        for url, slug in hubs.items():
            page = (ROOT / "hubs" / f"{slug}.md").read_text()
            parent = urljoin(url, "../")
            if parent in hubs:
                self.assertIn(f"]({hubs[parent]}.md)", page)
                main = (ROOT / "hubs" / f"{hubs[parent]}.md").read_text()
                self.assertIn(f"]({slug}.md)", main)
            elif parent != "https://redico.ru/produkciya/":
                self.assertIn("](../products/README.md)", page)
                continue
            group = (parent if parent in hubs else url).split("/")[-2]
            self.assertIn(f"](../products/{group}.md)", page)
            cards = (ROOT / "products" / f"{group}.md").read_text()
            self.assertIn(f"](../hubs/{hubs.get(parent, slug)}.md)", cards)

    def test_unchanged(self):
        r,c=reconcile(self.prices,extract_cards(fixture(self.prices)),"2026-12-17")
        self.assertEqual((r,c),([],0))
    def test_increase(self):
        actual=extract_cards(fixture(self.prices)); key=self.prices[0]["source_tariff_id"]
        actual[key]["amount_rub"]+=100
        self.assertEqual(reconcile(self.prices,actual,"2026-12-17"),([],1))
    def test_scope_and_large_change(self):
        actual=extract_cards(fixture(self.prices)); a,b=[p["source_tariff_id"] for p in self.prices[:2]]
        actual[a]["scope"]="other"; actual[b]["amount_rub"]*=2
        old=copy.deepcopy(self.prices)
        r,n=reconcile(self.prices,actual,"2026-12-17")
        self.assertEqual(n,0);self.assertEqual(len(r),2);self.assertEqual(old,self.prices)
    def test_missing_duplicate_malformed(self):
        with self.assertRaises(ValueError):reconcile(self.prices,extract_cards(fixture(self.prices[:-1])),"2026-12-17")
        with self.assertRaises(ValueError):extract_cards(fixture(self.prices+[self.prices[0]]))
        with self.assertRaises(ValueError):extract_cards(fixture(self.prices).replace("₽","EUR"))
        with self.assertRaises(ValueError):parse("<html>challenge</html>")
    def test_allowlist(self):
        self.assertFalse(allowed("http://redico.ru/"));self.assertFalse(allowed("https://redico.ru.example.com/"));self.assertFalse(allowed("https://person@redico.ru/"))
if __name__=="__main__":unittest.main()

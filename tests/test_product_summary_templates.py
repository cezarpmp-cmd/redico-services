"""Flag generic product summaries while the legacy backlog is being edited."""

import json
import re
import unicodedata
import unittest
from html import unescape
from pathlib import Path

CATALOG = Path(__file__).resolve().parents[1] / "data" / "product-pages.json"
LEGACY_PATHS = Path(__file__).with_name("fixtures") / "product-summary-template-legacy.txt"
PRODUCT_ROOT = "https://redico.ru/produkciya/"
TEMPLATE = (
    "уточните нужна ли сертификация какие требования действуют для модели "
    "и как проходит оформление"
)


def has_placeholder(summary):
    normalized = unicodedata.normalize("NFKC", unescape(summary)).casefold()
    words = " ".join(re.findall(r"[^\W_]+", normalized))
    return f" {TEMPLATE} " in f" {words} "


class ProductSummaryTemplateTests(unittest.TestCase):
    def test_detects_placeholder_after_product_name(self):
        for summary in (
            "Пластиковый поддон. Уточните, нужна ли сертификация, какие требования "
            "действуют для модели и как проходит оформление.",
            "Пластиковый поддон — УТОЧНИТЕ: НУЖНА ЛИ СЕРТИФИКАЦИЯ?&nbsp; "
            "КАКИЕ ТРЕБОВАНИЯ действуют для модели — и как проходит оформление!",
        ):
            with self.subTest(summary=summary):
                self.assertTrue(has_placeholder(summary))

    def test_accepts_product_specific_summary(self):
        self.assertFalse(has_placeholder(
            "Нужна ли сертификация компрессорного ингалятора? Для обращения "
            "медицинской модели в России проверьте регистрационное удостоверение "
            "и комплектацию небулайзерной камеры."
        ))

    def test_catalog_has_only_known_legacy_placeholders(self):
        records = json.loads(CATALOG.read_text(encoding="utf-8"))
        legacy_urls = {
            PRODUCT_ROOT + path
            for path in LEGACY_PATHS.read_text(encoding="utf-8").splitlines()
            if path and not path.startswith("#")
        }
        actual_urls = {
            url for url, card in records.items() if has_placeholder(card["summary"])
        }
        unexpected = sorted(actual_urls - legacy_urls)
        resolved = sorted(legacy_urls - actual_urls)
        with self.subTest(check="new placeholders"):
            self.assertFalse(unexpected, f"{len(unexpected)} new placeholders: {unexpected[:12]}")
        with self.subTest(check="resolved legacy placeholders"):
            self.assertFalse(
                resolved,
                f"Remove {len(resolved)} resolved URLs from {LEGACY_PATHS.name}: {resolved[:12]}",
            )


if __name__ == "__main__":
    unittest.main()

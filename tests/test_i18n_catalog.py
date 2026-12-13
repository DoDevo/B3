"""Tests for b3_agent.i18n, the locale tables, catalogs and website.

Written with unittest because that is what B3 CI runs
(``python -m unittest discover -s tests``); no third-party test
dependencies are needed.
"""

from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path

from b3_agent.i18n import (
    available_locales,
    detect_locale,
    get_translator,
    load_locale,
    normalize_locale,
    translate,
)

ROOT = Path(__file__).resolve().parent.parent
PLACEHOLDER = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")
ID_PATTERN = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
PLATFORMS = {"windows", "linux", "termux"}


def read_json(relative: str):
    return json.loads((ROOT / relative).read_text(encoding="utf-8"))


class LocaleSelectionTests(unittest.TestCase):
    def test_normalize_locale(self):
        cases = [
            ("en", "en"),
            ("en_US.UTF-8", "en"),
            ("bn", "bn"),
            ("bn_BD.UTF-8", "bn"),
            ("bn-BD", "bn"),
            ("Bangla", "bn"),
            ("Bengali", "bn"),
            ("fr", "en"),
            ("", "en"),
            (None, "en"),
        ]
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(normalize_locale(value), expected)

    def test_detect_locale_prefers_b3_variables(self):
        env = {"LANG": "en_US.UTF-8", "B3_LOCALE": "bn_BD.UTF-8"}
        self.assertEqual(detect_locale(env), "bn")
        self.assertEqual(detect_locale({"LANG": "bn_BD.UTF-8"}), "bn")
        self.assertEqual(detect_locale({}), "en")


class TranslationTests(unittest.TestCase):
    def test_english_and_bangla_core_messages(self):
        english = get_translator("en")
        bangla = get_translator("bn")
        self.assertIn("ready", english("app.ready"))
        self.assertNotEqual(bangla("app.ready"), english("app.ready"))
        self.assertEqual(bangla.locale, "bn")

    def test_placeholders_are_filled_by_name(self):
        bangla = get_translator("bn")
        rendered = bangla("catalog.found", count=4, kind="skills")
        self.assertIn("4", rendered)
        self.assertNotIn("{count}", rendered)

    def test_missing_placeholder_value_does_not_crash(self):
        self.assertIn("{count}", get_translator("en")("catalog.found"))

    def test_unknown_locale_and_key_fall_back(self):
        translator = get_translator("xx")
        self.assertEqual(translator.locale, "en")
        self.assertEqual(translator("no.such.key"), "no.such.key")
        self.assertEqual(translator("no.such.key", default="Fallback"), "Fallback")
        self.assertEqual(translate("app.goodbye", locale="en"), "Goodbye.")

    def test_available_locales_include_english_and_bangla(self):
        self.assertTrue({"en", "bn"} <= set(available_locales(ROOT / "locales")))

    def test_partial_locale_file_falls_back_to_english(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "en.json").write_text(
                json.dumps({"only.english": "Only in English"}), encoding="utf-8"
            )
            (folder / "bn.json").write_text(
                json.dumps({"app.ready": "প্রস্তুত", "extra": {"deep": "গভীর"}}),
                encoding="utf-8",
            )
            messages = load_locale("bn", directory=folder)
        self.assertEqual(messages["app.ready"], "প্রস্তুত")
        self.assertEqual(messages["only.english"], "Only in English")
        self.assertEqual(messages["extra.deep"], "গভীর")

    def test_broken_locale_file_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "bn.json").write_text("{not json", encoding="utf-8")
            messages = load_locale("bn", directory=folder)
        self.assertTrue(messages["app.goodbye"])


class LocaleTableTests(unittest.TestCase):
    def test_locale_tables_have_matching_keys_and_placeholders(self):
        english = read_json("locales/en.json")
        bangla = read_json("locales/bn.json")
        self.assertEqual(english["_meta"]["code"], "en")
        self.assertEqual(bangla["_meta"]["code"], "bn")
        self.assertEqual(set(english), set(bangla))
        for key, value in english.items():
            if key == "_meta":
                continue
            with self.subTest(key=key):
                self.assertIsInstance(bangla[key], str)
                self.assertTrue(bangla[key].strip())
                self.assertEqual(
                    set(PLACEHOLDER.findall(value)),
                    set(PLACEHOLDER.findall(bangla[key])),
                )


def check_catalog(case: unittest.TestCase, relative: str, kind: str):
    catalog = read_json(relative)
    case.assertEqual(catalog["schema_version"], 1)
    case.assertEqual(catalog["kind"], kind)
    entries = catalog["entries"]
    case.assertTrue(entries)
    ids = [entry["id"] for entry in entries]
    case.assertEqual(len(ids), len(set(ids)), "catalog ids must be unique")
    for entry in entries:
        case.assertRegex(entry["id"], ID_PATTERN)
        for field in (
            "name",
            "description",
            "category",
            "version",
            "source",
            "platforms",
            "requires_env",
            "capabilities",
            "tags",
        ):
            case.assertIn(field, entry, (entry["id"], field))
        case.assertTrue(entry["name"].strip())
        case.assertTrue(entry["description"].strip())
        case.assertRegex(entry["version"], r"^\d+\.\d+\.\d+$")
        case.assertTrue(entry["platforms"])
        case.assertTrue(set(entry["platforms"]) <= PLATFORMS)
        case.assertIsInstance(entry["requires_env"], list)
    return entries


class CatalogTests(unittest.TestCase):
    def test_skill_catalog_entries_point_at_real_skills(self):
        for entry in check_catalog(self, "catalog/skills.json", "skills"):
            self.assertEqual(entry["source"], "builtin")
            self.assertTrue((ROOT / entry["path"]).is_file(), entry["path"])

    def test_plugin_catalog_entries_point_at_real_modules(self):
        for entry in check_catalog(self, "catalog/plugins.json", "plugins"):
            self.assertEqual(entry["source"], "builtin")
            parts = entry["entrypoint"].split(".")
            module_file = ROOT.joinpath(*parts).with_suffix(".py")
            package_file = ROOT.joinpath(*parts) / "__init__.py"
            self.assertTrue(
                module_file.is_file() or package_file.is_file(),
                entry["entrypoint"],
            )


class DocsAndWebsiteTests(unittest.TestCase):
    def test_catalog_docs_cover_format_and_locales(self):
        docs = (ROOT / "docs" / "CATALOG.md").read_text(encoding="utf-8")
        for needle in (
            "catalog/skills.json",
            "catalog/plugins.json",
            "locales/bn.json",
            "B3_LOCALE",
        ):
            self.assertIn(needle, docs)

    def test_website_links_repo_docs_and_install(self):
        page = (ROOT / "website" / "index.html").read_text(encoding="utf-8")
        self.assertIn("<title>B3", page)
        self.assertIn("https://github.com/DoDevo/B3", page)
        self.assertIn("docs/INSTALL.md", page)
        self.assertIn("docs/CATALOG.md", page)


if __name__ == "__main__":
    unittest.main()

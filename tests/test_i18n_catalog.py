"""Tests for b3_agent.i18n, the locale tables, catalogs and website."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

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


# --- locale selection ---------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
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
    ],
)
def test_normalize_locale(value, expected):
    assert normalize_locale(value) == expected


def test_detect_locale_prefers_b3_variables():
    env = {"LANG": "en_US.UTF-8", "B3_LOCALE": "bn_BD.UTF-8"}
    assert detect_locale(env) == "bn"
    assert detect_locale({"LANG": "bn_BD.UTF-8"}) == "bn"
    assert detect_locale({}) == "en"


# --- translation --------------------------------------------------------


def test_english_and_bangla_core_messages():
    english = get_translator("en")
    bangla = get_translator("bn")
    assert "ready" in english("app.ready")
    assert bangla("app.ready") != english("app.ready")
    assert bangla.locale == "bn"


def test_placeholders_are_filled_by_name():
    bangla = get_translator("bn")
    assert "4" in bangla("catalog.found", count=4, kind="skills")
    assert "{count}" not in bangla("catalog.found", count=4, kind="skills")


def test_missing_placeholder_value_does_not_crash():
    assert "{count}" in get_translator("en")("catalog.found")


def test_unknown_locale_and_key_fall_back():
    translator = get_translator("xx")
    assert translator.locale == "en"
    assert translator("no.such.key") == "no.such.key"
    assert translator("no.such.key", default="Fallback") == "Fallback"
    assert translate("app.goodbye", locale="en") == "Goodbye."


def test_available_locales_include_english_and_bangla():
    assert {"en", "bn"} <= set(available_locales(ROOT / "locales"))


def test_partial_locale_file_falls_back_to_english(tmp_path):
    (tmp_path / "en.json").write_text(
        json.dumps({"only.english": "Only in English"}), encoding="utf-8"
    )
    (tmp_path / "bn.json").write_text(
        json.dumps({"app.ready": "প্রস্তুত", "extra": {"deep": "গভীর"}}),
        encoding="utf-8",
    )
    messages = load_locale("bn", directory=tmp_path)
    assert messages["app.ready"] == "প্রস্তুত"
    assert messages["only.english"] == "Only in English"
    assert messages["extra.deep"] == "গভীর"


def test_broken_locale_file_is_ignored(tmp_path):
    (tmp_path / "bn.json").write_text("{not json", encoding="utf-8")
    messages = load_locale("bn", directory=tmp_path)
    assert messages["app.goodbye"]


# --- locale tables ------------------------------------------------------


def test_locale_tables_have_matching_keys_and_placeholders():
    english = read_json("locales/en.json")
    bangla = read_json("locales/bn.json")
    assert english["_meta"]["code"] == "en"
    assert bangla["_meta"]["code"] == "bn"
    assert set(english) == set(bangla)
    for key, value in english.items():
        if key == "_meta":
            continue
        assert isinstance(bangla[key], str) and bangla[key].strip()
        assert set(PLACEHOLDER.findall(value)) == set(
            PLACEHOLDER.findall(bangla[key])
        ), key


# --- catalogs -----------------------------------------------------------


def check_catalog(relative: str, kind: str):
    catalog = read_json(relative)
    assert catalog["schema_version"] == 1
    assert catalog["kind"] == kind
    entries = catalog["entries"]
    assert entries
    ids = [entry["id"] for entry in entries]
    assert len(ids) == len(set(ids)), "catalog ids must be unique"
    for entry in entries:
        assert ID_PATTERN.match(entry["id"]), entry["id"]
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
            assert field in entry, (entry["id"], field)
        assert entry["name"].strip() and entry["description"].strip()
        assert re.match(r"^\d+\.\d+\.\d+$", entry["version"])
        assert entry["platforms"] and set(entry["platforms"]) <= PLATFORMS
        assert isinstance(entry["requires_env"], list)
    return entries


def test_skill_catalog_entries_point_at_real_skills():
    for entry in check_catalog("catalog/skills.json", "skills"):
        assert entry["source"] == "builtin"
        assert (ROOT / entry["path"]).is_file(), entry["path"]


def test_plugin_catalog_entries_point_at_real_modules():
    for entry in check_catalog("catalog/plugins.json", "plugins"):
        assert entry["source"] == "builtin"
        parts = entry["entrypoint"].split(".")
        module_file = ROOT.joinpath(*parts).with_suffix(".py")
        package_file = ROOT.joinpath(*parts) / "__init__.py"
        assert module_file.is_file() or package_file.is_file(), entry["entrypoint"]


# --- docs and website ---------------------------------------------------


def test_catalog_docs_cover_format_and_locales():
    docs = (ROOT / "docs" / "CATALOG.md").read_text(encoding="utf-8")
    for needle in ("catalog/skills.json", "catalog/plugins.json", "locales/bn.json", "B3_LOCALE"):
        assert needle in docs


def test_website_links_repo_docs_and_install():
    page = (ROOT / "website" / "index.html").read_text(encoding="utf-8")
    assert "<title>B3" in page
    assert "https://github.com/DoDevo/B3" in page
    assert "docs/INSTALL.md" in page
    assert "docs/CATALOG.md" in page

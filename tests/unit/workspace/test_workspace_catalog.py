"""Tests for the simplified catalog builder (builtin + global only)."""

from __future__ import annotations

from intent_claw.models.workspace import CatalogItem, CatalogSkill
from intent_claw.workspace.catalog import _dedupe_catalog_items


def test_dedupe_catalog_items_removes_duplicates() -> None:
    items = [
        CatalogItem(name="alpha", description="first"),
        CatalogItem(name="beta", description="second"),
        CatalogItem(name="alpha", description="duplicate"),
    ]
    result = _dedupe_catalog_items(items)
    assert len(result) == 2
    assert result[0].name == "alpha"
    assert result[0].description == "first"
    assert result[1].name == "beta"


def test_dedupe_catalog_skills_preserves_always_field() -> None:
    items = [
        CatalogSkill(name="skill1", description="desc", always=True),
        CatalogSkill(name="skill2", description="desc2"),
        CatalogSkill(name="skill1", description="dup"),
    ]
    result = _dedupe_catalog_items(items)
    assert len(result) == 2
    assert result[0].always is True

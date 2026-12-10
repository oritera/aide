"""Stable path constants for the Aide test suite."""

from __future__ import annotations

from pathlib import Path


TESTS_DIR = Path(__file__).resolve().parent
RESOURCE_DIR = TESTS_DIR / "resource"
SUITES_DIR = TESTS_DIR / "suites"
HARNESS_DIR = TESTS_DIR / "harness"
SRC_DIR = TESTS_DIR.parent / "src"
REPO_ROOT = TESTS_DIR.parent

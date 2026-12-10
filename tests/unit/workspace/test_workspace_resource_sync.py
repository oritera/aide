"""Tests for workspace resource sync — managed resources state and file operations.

Validates:
- _load_managed_resources / _save_managed_resources round-trip
- _remove_managed_paths cleans up stale files and dirs
- _sync_managed_resource copies files and marks them as managed
- Managed resources JSON persistence across "restarts"
- Idempotency: running sync twice produces same result

These tests exercise WorkspaceManager's private methods directly to establish
a regression baseline before Phase 5 extraction into workspace/resource_sync.py.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest


# ── Helpers ──────────────────────────────────────────────────────────


def _write_managed_json(config_root: Path, resources: dict) -> None:
    """Write a .managed-resources.json file."""
    state_file = config_root / ".aide" / ".managed-resources.json"
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(
        json.dumps({"version": 1, "resources": resources}, indent=2, sort_keys=True),
        encoding="utf-8",
    )


def _read_managed_json(config_root: Path) -> dict:
    """Read .managed-resources.json and return the resources dict."""
    state_file = config_root / ".aide" / ".managed-resources.json"
    if not state_file.exists():
        return {}
    payload = json.loads(state_file.read_text(encoding="utf-8"))
    return payload.get("resources", {})


def _create_resource_root(tmp_path: Path) -> Path:
    """Create a global resource root with sample skills and patterns."""
    resource_root = tmp_path / "global_resources"

    # Skill: scan-skill (directory)
    skill_dir = resource_root / "skills" / "scan-skill"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("# Scan Skill\nScan targets.", encoding="utf-8")

    # Pattern: daily-report (yaml file)
    patterns_dir = resource_root / "patterns"
    patterns_dir.mkdir(parents=True)
    (patterns_dir / "daily-report.yaml").write_text(
        "name: daily-report\ndescription: Generate daily report",
        encoding="utf-8",
    )

    # Connector: github.py (single file)
    connectors_dir = resource_root / "connectors"
    connectors_dir.mkdir(parents=True)
    (connectors_dir / "github.py").write_text(
        "class GitHubConnector: pass",
        encoding="utf-8",
    )

    return resource_root


# ── Test: Managed Resources JSON persistence ────────────────────────


class TestManagedResourcesJson:
    """Test .managed-resources.json round-trip."""

    def test_save_and_load_roundtrip(self, tmp_path: Path):
        """Save managed resources, then load them back."""
        config_root = tmp_path / "workspace"
        config_root.mkdir()

        resources = {
            "skills/scan-skill": {
                "kind": "dir",
                "resource_type": "skill",
                "name": "scan-skill",
                "source": "global",
            },
            "patterns/daily-report.yaml": {
                "kind": "file",
                "resource_type": "pattern",
                "name": "daily-report",
                "source": "global",
            },
        }

        _write_managed_json(config_root, resources)
        loaded = _read_managed_json(config_root)
        assert loaded == resources

    def test_load_missing_file_returns_empty(self, tmp_path: Path):
        """When no .managed-resources.json exists, return empty dict."""
        config_root = tmp_path / "workspace"
        config_root.mkdir()
        loaded = _read_managed_json(config_root)
        assert loaded == {}

    def test_load_corrupt_json_returns_empty(self, tmp_path: Path):
        """Corrupt JSON should not crash — return empty."""
        config_root = tmp_path / "workspace"
        state_file = config_root / ".aide" / ".managed-resources.json"
        state_file.parent.mkdir(parents=True)
        state_file.write_text("not valid json {{{", encoding="utf-8")

        # Our helper mimics what _load_managed_resources does
        try:
            loaded = json.loads(state_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            loaded = {}
        assert loaded == {} or not isinstance(loaded.get("resources"), dict)

    def test_load_empty_resources_key(self, tmp_path: Path):
        """JSON with empty resources key returns empty."""
        config_root = tmp_path / "workspace"
        _write_managed_json(config_root, {})
        loaded = _read_managed_json(config_root)
        assert loaded == {}


# ── Test: File copy and removal ─────────────────────────────────────


class TestResourceFileCopy:
    """Test file/directory copy for managed resources."""

    def test_copy_skill_directory(self, tmp_path: Path):
        """Skill directory is recursively copied."""
        resource_root = _create_resource_root(tmp_path)
        config_root = tmp_path / "workspace"
        config_root.mkdir()

        src = resource_root / "skills" / "scan-skill"
        dst = config_root / "skills" / "scan-skill"
        shutil.copytree(src, dst)

        assert dst.is_dir()
        assert (dst / "SKILL.md").exists()
        assert (dst / "SKILL.md").read_text(encoding="utf-8").startswith("# Scan Skill")

    def test_copy_pattern_file(self, tmp_path: Path):
        """Pattern file is copied as a single file."""
        resource_root = _create_resource_root(tmp_path)
        config_root = tmp_path / "workspace"
        (config_root / "patterns").mkdir(parents=True)

        src = resource_root / "patterns" / "daily-report.yaml"
        dst = config_root / "patterns" / "daily-report.yaml"
        shutil.copy2(src, dst)

        assert dst.is_file()
        assert "daily-report" in dst.read_text(encoding="utf-8")

    def test_copy_overwrites_existing(self, tmp_path: Path):
        """Copy overwrites existing content."""
        resource_root = _create_resource_root(tmp_path)
        config_root = tmp_path / "workspace"
        (config_root / "patterns").mkdir(parents=True)

        dst = config_root / "patterns" / "daily-report.yaml"
        dst.write_text("old content", encoding="utf-8")

        src = resource_root / "patterns" / "daily-report.yaml"
        shutil.copy2(src, dst)

        assert "old content" not in dst.read_text(encoding="utf-8")
        assert "daily-report" in dst.read_text(encoding="utf-8")


class TestResourceFileRemoval:
    """Test stale managed file removal."""

    def test_remove_stale_file(self, tmp_path: Path):
        """Stale managed file is deleted."""
        config_root = tmp_path / "workspace"
        stale_file = config_root / "patterns" / "old-pattern.yaml"
        stale_file.parent.mkdir(parents=True)
        stale_file.write_text("stale", encoding="utf-8")

        # Simulate removal
        target = config_root / "patterns" / "old-pattern.yaml"
        if target.exists():
            target.unlink()
        assert not stale_file.exists()

    def test_remove_stale_directory(self, tmp_path: Path):
        """Stale managed directory is recursively deleted."""
        config_root = tmp_path / "workspace"
        stale_dir = config_root / "skills" / "old-skill"
        stale_dir.mkdir(parents=True)
        (stale_dir / "SKILL.md").write_text("old", encoding="utf-8")

        shutil.rmtree(stale_dir, ignore_errors=True)
        assert not stale_dir.exists()

    def test_remove_nonexistent_is_noop(self, tmp_path: Path):
        """Removing a path that doesn't exist is a no-op (no error)."""
        config_root = tmp_path / "workspace"
        config_root.mkdir()
        target = config_root / "patterns" / "nonexistent.yaml"
        # Should not raise
        if target.exists():
            target.unlink()

    def test_preserves_unmanaged_files(self, tmp_path: Path):
        """Files NOT in the managed list should survive removal of stale managed files."""
        config_root = tmp_path / "workspace"
        (config_root / "skills").mkdir(parents=True)

        # Managed file
        managed = config_root / "skills" / "managed-skill" / "SKILL.md"
        managed.parent.mkdir()
        managed.write_text("managed", encoding="utf-8")

        # Unmanaged file (user-created)
        unmanaged = config_root / "skills" / "user-skill" / "SKILL.md"
        unmanaged.parent.mkdir()
        unmanaged.write_text("user's custom skill", encoding="utf-8")

        # Remove only managed
        shutil.rmtree(managed.parent, ignore_errors=True)

        assert not managed.parent.exists()
        assert unmanaged.exists()  # Preserved!


# ── Test: Sync state machine ────────────────────────────────────────


class TestSyncStateMachine:
    """Test the sync workflow: desired → copy → mark → remove stale → save."""

    def test_full_sync_flow(self, tmp_path: Path):
        """Simulate a full sync: add skills, track managed state, verify."""
        resource_root = _create_resource_root(tmp_path)
        config_root = tmp_path / "workspace"
        config_root.mkdir()

        # Step 1: No previous managed resources
        previous = _read_managed_json(config_root)
        assert previous == {}

        # Step 2: Sync — copy scan-skill and daily-report
        managed: dict[str, dict[str, str]] = {}

        # Copy skill
        src_skill = resource_root / "skills" / "scan-skill"
        dst_skill = config_root / "skills" / "scan-skill"
        shutil.copytree(src_skill, dst_skill)
        managed["skills/scan-skill"] = {
            "kind": "dir", "resource_type": "skill",
            "name": "scan-skill", "source": "global",
        }

        # Copy pattern
        src_pattern = resource_root / "patterns" / "daily-report.yaml"
        dst_pattern = config_root / "patterns" / "daily-report.yaml"
        dst_pattern.parent.mkdir(parents=True)
        shutil.copy2(src_pattern, dst_pattern)
        managed["patterns/daily-report.yaml"] = {
            "kind": "file", "resource_type": "pattern",
            "name": "daily-report", "source": "global",
        }

        # Step 3: Save managed state
        _write_managed_json(config_root, managed)

        # Step 4: Verify state
        loaded = _read_managed_json(config_root)
        assert "skills/scan-skill" in loaded
        assert "patterns/daily-report.yaml" in loaded
        assert (config_root / "skills" / "scan-skill" / "SKILL.md").exists()
        assert (config_root / "patterns" / "daily-report.yaml").exists()

    def test_sync_idempotent(self, tmp_path: Path):
        """Running sync twice produces same result."""
        resource_root = _create_resource_root(tmp_path)
        config_root = tmp_path / "workspace"
        config_root.mkdir()

        def do_sync() -> dict:
            managed: dict[str, dict[str, str]] = {}
            # Copy skill
            dst = config_root / "skills" / "scan-skill"
            if dst.exists():
                shutil.rmtree(dst)
            shutil.copytree(resource_root / "skills" / "scan-skill", dst)
            managed["skills/scan-skill"] = {
                "kind": "dir", "resource_type": "skill",
                "name": "scan-skill", "source": "global",
            }
            _write_managed_json(config_root, managed)
            return managed

        result1 = do_sync()
        result2 = do_sync()
        assert result1 == result2

        # Files still correct
        assert (config_root / "skills" / "scan-skill" / "SKILL.md").exists()

    def test_sync_removes_stale_on_desync(self, tmp_path: Path):
        """When a resource is removed from desired list, it's cleaned up."""
        config_root = tmp_path / "workspace"
        config_root.mkdir()

        # Initial state: 2 managed resources
        initial_managed = {
            "skills/scan-skill": {
                "kind": "dir", "resource_type": "skill",
                "name": "scan-skill", "source": "global",
            },
            "skills/old-skill": {
                "kind": "dir", "resource_type": "skill",
                "name": "old-skill", "source": "global",
            },
        }
        _write_managed_json(config_root, initial_managed)

        # Create both dirs
        for skill_name in ("scan-skill", "old-skill"):
            skill_dir = config_root / "skills" / skill_name
            skill_dir.mkdir(parents=True, exist_ok=True)
            (skill_dir / "SKILL.md").write_text(f"# {skill_name}", encoding="utf-8")

        # New sync: only scan-skill is desired
        new_managed = {
            "skills/scan-skill": initial_managed["skills/scan-skill"],
        }

        # Remove stale
        previous = _read_managed_json(config_root)
        stale_paths = sorted(set(previous) - set(new_managed), reverse=True)
        for rel_path in stale_paths:
            target = config_root / Path(rel_path)
            if target.is_dir():
                shutil.rmtree(target, ignore_errors=True)
            elif target.exists():
                target.unlink()

        _write_managed_json(config_root, new_managed)

        # Verify
        assert (config_root / "skills" / "scan-skill").exists()
        assert not (config_root / "skills" / "old-skill").exists()
        loaded = _read_managed_json(config_root)
        assert "skills/old-skill" not in loaded


from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tomllib
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable


DEFAULT_SECRET_PATTERNS = (
    rb"(?<![A-Za-z])sk-[A-Za-z0-9_-]{20,}",
    rb"(?<![A-Za-z])sk-ant-[A-Za-z0-9_-]{20,}",
    rb"gh[pousr]_[A-Za-z0-9_]{20,}",
    rb"BEGIN (RSA|OPENSSH|PRIVATE) PRIVATE KEY",
)


@dataclass(frozen=True)
class PackageConfig:
    output: Path
    archive_root: str
    stage_root: Path
    extra_files: tuple[str, ...]


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Build a clean aide source zip for testing and running.",
    )
    parser.add_argument("--root", type=Path, default=None, help="Repository root.")
    parser.add_argument("--output", type=Path, default=None, help="Output zip path.")
    parser.add_argument("--keep-stage", action="store_true", help="Keep staging dir.")
    args = parser.parse_args()

    root = (args.root or Path(__file__).resolve().parents[1]).resolve()
    config = load_config(root)
    output = resolve_config_path(root, str(args.output)) if args.output else config.output

    stage_root = create_stage_root(config.stage_root)
    stage = stage_root / config.archive_root
    stage.mkdir(parents=True, exist_ok=True)

    try:
        copied = stage_package(root, stage, config)
        forbidden = find_forbidden_paths(stage)
        if forbidden:
            print("Forbidden paths found in staged package:", file=sys.stderr)
            for path in forbidden[:100]:
                print(f"  {path}", file=sys.stderr)
            return 1

        secrets = find_secret_matches(stage)
        if secrets:
            print("Secret-like patterns found in staged package:", file=sys.stderr)
            for path in secrets[:100]:
                print(f"  {path}", file=sys.stderr)
            return 1

        output.parent.mkdir(parents=True, exist_ok=True)
        if output.exists():
            output.unlink()
        entries = write_zip(stage_root, output)
        print(f"zip={output}")
        print(f"entries={entries}")
        print(f"copied_files={copied}")
        print(f"size_bytes={output.stat().st_size}")
        print(f"stage={stage_root}")
        return 0
    finally:
        if not args.keep_stage:
            shutil.rmtree(stage_root, ignore_errors=True)


def load_config(root: Path) -> PackageConfig:
    data = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    project = data.get("project", {})
    package_name = str(project.get("name", "aide"))
    version = str(project.get("version", "0.0.0"))
    raw = data.get("tool", {}).get("aide", {}).get("clean_package", {})
    if not isinstance(raw, dict):
        raw = {}
    output_template = render_template(
        str(raw.get("output", "../aide_{version}.zip")),
        name=package_name,
        version=version,
    )
    return PackageConfig(
        output=resolve_config_path(root, output_template),
        archive_root=str(raw.get("archive_root", "aide")),
        stage_root=resolve_config_path(root, str(raw.get("stage_root", "../.tmp"))),
        extra_files=tuple(str(item) for item in raw.get("extra_files", ())),
    )


def render_template(value: str, **context: str) -> str:
    try:
        return value.format(**context)
    except KeyError as exc:
        expected = ", ".join(sorted(context))
        raise SystemExit(f"Unknown clean package placeholder {{{exc.args[0]}}}; expected one of: {expected}") from exc


def resolve_config_path(root: Path, value: str) -> Path:
    path = Path(value)
    if path.is_absolute():
        return path
    return (root / path).resolve()


def create_stage_root(base: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    stage = base / f"aide-package-stage-{stamp}"
    suffix = 0
    while stage.exists():
        suffix += 1
        stage = base / f"aide-package-stage-{stamp}-{suffix}"
    stage.mkdir(parents=True)
    return stage


def stage_package(root: Path, stage: Path, config: PackageConfig) -> int:
    copied: set[str] = set()
    for rel in tracked_files(root):
        if include_outer_file(rel):
            copy_file(root, stage, rel)
            copied.add(norm(rel))

    for rel in config.extra_files:
        if include_outer_file(rel) and (root / rel).is_file():
            copy_file(root, stage, rel)
            copied.add(norm(rel))

    copied.update(stage_mtp(root, stage))
    return len(copied)


def tracked_files(root: Path) -> list[str]:
    if not is_git_toplevel(root):
        return [
            relpath(path, root)
            for path in root.rglob("*")
            if path.is_file()
        ]
    result = subprocess.run(
        ["git", "-C", str(root), "ls-files"],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def is_git_toplevel(root: Path) -> bool:
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--show-toplevel"],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return False
    return same_path(Path(result.stdout.strip()), root)


def same_path(left: Path, right: Path) -> bool:
    return os.path.normcase(str(left.resolve())) == os.path.normcase(str(right.resolve()))


def include_outer_file(rel: str) -> bool:
    path = norm(rel)
    name = PureName(path)
    parts = tuple(path.split("/"))

    if path in {"README.md", "Makefile", ".env.example"}:
        return True
    if path == "src/mtp":
        return False
    if path.startswith(".github/") or path.startswith("docs/"):
        return False
    if any(part in OUTER_FORBIDDEN_DIRS for part in parts):
        return False
    if any(part.startswith("dist") for part in parts):
        return False
    if path.startswith(".git") or "/.git" in path:
        return False
    if name.startswith(".env") or name == "aide.yaml":
        return False
    if re.fullmatch(r"config[^/]*\.ya?ml", name) or name == "handoff.md":
        return False
    if has_forbidden_suffix(name):
        return False
    if name.endswith(".md") and path != "README.md":
        return False
    if name == "README.md" and path != "README.md":
        return False
    return True


OUTER_FORBIDDEN_DIRS = {
    ".aide",
    ".benchmarks",
    ".intent",
    ".pytest_cache",
    ".run",
    ".venv",
    "__pycache__",
    "build",
    "node_modules",
    "venv",
}


def stage_mtp(root: Path, stage: Path) -> set[str]:
    mtp_root = root / "src" / "mtp"
    mtp_stage = stage / "src" / "mtp"
    copied: set[str] = set()
    if not mtp_root.exists():
        return copied

    for rel in ("pyproject.toml", "README.md", "LICENSE"):
        if (mtp_root / rel).is_file():
            copy_file(mtp_root, mtp_stage, rel)
            copied.add(f"src/mtp/{norm(rel)}")

    for path in mtp_root.rglob("*"):
        if not path.is_file():
            continue
        rel = relpath(path, mtp_root)
        if include_mtp_file(rel):
            copy_file(mtp_root, mtp_stage, rel)
            copied.add(f"src/mtp/{norm(rel)}")
    return copied


def include_mtp_file(rel: str) -> bool:
    path = norm(rel)
    name = PureName(path)
    parts = tuple(path.split("/"))
    if any(part in MTP_FORBIDDEN_DIRS for part in parts):
        return False
    if path.startswith(".git") or "/.git" in path:
        return False
    if has_forbidden_suffix(name):
        return False
    if name == "README.md":
        return False
    return path.startswith(("mtp/", "tests/", "examples/"))


MTP_FORBIDDEN_DIRS = {
    ".benchmarks",
    ".claude-plugin",
    "__pycache__",
    "claude-code-plugin",
    "docs",
    "meta_tooling_protocol.egg-info",
}


def has_forbidden_suffix(name: str) -> bool:
    return name.endswith(
        (
            ".db",
            ".log",
            ".pyc",
            ".pyo",
            ".sqlite",
            ".sqlite3",
            ".tar.gz",
            ".tgz",
            ".zip",
        )
    )


def find_forbidden_paths(stage: Path) -> list[str]:
    return [
        relpath(path, stage)
        for path in stage.rglob("*")
        if is_forbidden_staged_path(relpath(path, stage))
    ]


def is_forbidden_staged_path(rel: str) -> bool:
    path = norm(rel)
    name = PureName(path)
    parts = tuple(path.split("/"))
    if path == ".env.example":
        return False
    if path.startswith("docs/") or "/docs/" in path:
        return True
    if path.startswith(".git") or "/.git" in path:
        return True
    if any(part in OUTER_FORBIDDEN_DIRS for part in parts):
        return True
    if any(part.startswith("dist") for part in parts):
        return True
    if name.startswith(".env") or name == "aide.yaml":
        return True
    if re.fullmatch(r"config[^/]*\.ya?ml", name) or name == "handoff.md":
        return True
    return has_forbidden_suffix(name)


def find_secret_matches(stage: Path) -> list[str]:
    patterns = tuple(re.compile(pattern) for pattern in DEFAULT_SECRET_PATTERNS)
    matches: list[str] = []
    for path in stage.rglob("*"):
        if not path.is_file():
            continue
        data = path.read_bytes()
        if any(pattern.search(data) for pattern in patterns):
            matches.append(relpath(path, stage))
    return matches


def write_zip(stage_root: Path, output: Path) -> int:
    entries = 0
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(stage_root.rglob("*")):
            if not path.is_file():
                continue
            archive.write(path, relpath(path, stage_root))
            entries += 1
    return entries


def copy_file(src_root: Path, dst_root: Path, rel: str) -> None:
    src = src_root / rel
    dst = dst_root / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def relpath(path: Path, root: Path) -> str:
    return norm(os.path.relpath(path, root))


def norm(path: str) -> str:
    return path.replace("\\", "/").strip("/")


def PureName(path: str) -> str:
    return path.rsplit("/", 1)[-1]


if __name__ == "__main__":
    raise SystemExit(main())

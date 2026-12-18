"""Repository ingest: walk a tree, filter noise, estimate tokens, classify priority.

No LLM involved. The output (``FileEntry`` list) feeds the context packer.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path

# Only known-text extensions are ingested. Anything else (images, fonts,
# archives, compiled artifacts) is skipped by construction.
TEXT_EXTS: dict[str, str] = {
    ".py": "python", ".pyi": "python",
    ".md": "markdown", ".rst": "rst", ".txt": "text",
    ".toml": "toml", ".ini": "ini", ".cfg": "ini", ".in": "text",
    ".yml": "yaml", ".yaml": "yaml", ".json": "json",
    ".sh": "shell", ".ps1": "powershell",
    ".js": "javascript", ".jsx": "javascript",
    ".ts": "typescript", ".tsx": "typescript",
    ".html": "html", ".css": "css",
    ".go": "go", ".rs": "rust", ".java": "java", ".kt": "kotlin",
    ".c": "c", ".h": "c", ".cpp": "cpp", ".hpp": "cpp", ".cc": "cpp",
    ".rb": "ruby", ".php": "php", ".sql": "sql", ".xml": "xml",
    ".cff": "yaml", ".env": "text", ".lock": "text",
}

SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv",
    "env", "dist", "build", ".mypy_cache", ".pytest_cache", ".ruff_cache",
    ".idea", ".vscode", "site-packages", ".next", ".nuxt", "coverage",
    ".tox", ".eggs", "htmlcov",
}

# Files above this size are almost always generated/minified/data dumps.
MAX_FILE_BYTES = 2_000_000

LOCKFILES = {
    "package-lock.json", "poetry.lock", "uv.lock", "yarn.lock", "pnpm-lock.yaml",
    "cargo.lock", "pipfile.lock", "composer.lock",
}

CODE_EXTS = {
    ".py", ".pyi", ".js", ".jsx", ".ts", ".tsx", ".go", ".rs", ".java",
    ".kt", ".c", ".h", ".cpp", ".hpp", ".cc", ".rb", ".php", ".sh", ".ps1",
}
CONFIG_EXTS = {".toml", ".ini", ".cfg", ".yml", ".yaml", ".json", ".env", ".in"}
DOC_EXTS = {".md", ".rst", ".txt", ".html", ".css", ".xml"}

PRIORITY_LABELS = {
    0: "manifest/readme",
    1: "source",
    2: "config",
    3: "tests",
    4: "docs",
    5: "other",
}


@dataclass
class FileEntry:
    path: str            # repo-relative, POSIX separators
    chars: int
    lines: int
    tokens_est: int      # chars / 4, rounded up
    lang: str
    priority: int
    truncated: bool = False

    @property
    def priority_label(self) -> str:
        return PRIORITY_LABELS[self.priority]


def _is_translation(rel: str) -> bool:
    """docs/<lang>/** is a translation unless <lang> is English."""
    parts = rel.split("/")
    return (
        len(parts) >= 3
        and parts[0] == "docs"
        and parts[1] != "en"
        and len(parts[1]) <= 5
    )


def _priority(rel: str, ext: str) -> int:
    name = rel.rsplit("/", 1)[-1].lower()
    if name.startswith(("readme", "license", "changelog", "contributing")):
        return 0
    if name in {"pyproject.toml", "setup.py", "setup.cfg", "package.json", "cargo.toml", "go.mod"}:
        return 0
    if _is_translation(rel):
        return 5
    if rel.startswith(("docs/", "docs_src/", "scripts/")):
        return 4
    if rel.startswith(("examples/", "benchmarks/", "benchmark/")):
        return 5
    if rel.startswith("docs/"):
        return 4
    if rel.startswith("tests/") or "/tests/" in rel or name.startswith("test_"):
        return 3
    if ext in CONFIG_EXTS:
        return 2
    if ext in CODE_EXTS:
        return 1
    if ext in DOC_EXTS:
        return 4
    return 5


def estimate_tokens(chars: int) -> int:
    """Conservative estimate: ~4 chars per token, rounded up."""
    return (chars + 3) // 4


def walk_repo(root: Path, *, include_translations: bool = False) -> list[FileEntry]:
    root = root.resolve()
    entries: list[FileEntry] = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        try:
            rel = path.relative_to(root).as_posix()
        except ValueError:
            continue
        parts = rel.split("/")
        if any(p in SKIP_DIRS for p in parts[:-1]):
            continue
        ext = path.suffix.lower() or path.name.lower()
        if ext not in TEXT_EXTS:
            continue
        if path.name.lower() in LOCKFILES or ext == ".lock":
            continue
        if _is_translation(rel) and not include_translations:
            continue
        try:
            size = path.stat().st_size
        except OSError:
            continue
        if size > MAX_FILE_BYTES:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        chars = len(text)
        entries.append(
            FileEntry(
                path=rel,
                chars=chars,
                lines=text.count("\n") + (0 if text.endswith("\n") else 1),
                tokens_est=estimate_tokens(chars),
                lang=TEXT_EXTS[ext],
                priority=_priority(rel, ext),
            )
        )
    entries.sort(key=lambda e: (e.priority, e.path))
    return entries


def summarize(entries: list[FileEntry]) -> dict:
    by_priority = Counter(e.priority for e in entries)
    by_lang = Counter(e.lang for e in entries)
    tokens = sum(e.tokens_est for e in entries)
    return {
        "files": len(entries),
        "chars": sum(e.chars for e in entries),
        "lines": sum(e.lines for e in entries),
        "tokens_est": tokens,
        "by_priority": {
            PRIORITY_LABELS[k]: v for k, v in sorted(by_priority.items())
        },
        "by_lang": dict(by_lang.most_common()),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Measure and classify a repository for ingest.")
    parser.add_argument("path", type=Path)
    parser.add_argument("--include-translations", action="store_true")
    parser.add_argument("--json", action="store_true", help="print machine-readable summary")
    parser.add_argument("--top", type=int, default=10, help="largest files to list")
    args = parser.parse_args(argv)

    entries = walk_repo(args.path, include_translations=args.include_translations)
    summary = summarize(entries)

    if args.json:
        print(json.dumps(summary, indent=2))
        return 0

    print(f"repo: {args.path}")
    print(f"files: {summary['files']}  lines: {summary['lines']:,}  "
          f"chars: {summary['chars']:,}  tokens(est): {summary['tokens_est']:,}")
    print("by priority:")
    for label, count in summary["by_priority"].items():
        print(f"  {label:15s} {count:5d}")
    print("by language:", ", ".join(f"{k}={v}" for k, v in summary["by_lang"].items()))
    print(f"largest files (top {args.top}):")
    for e in sorted(entries, key=lambda x: x.tokens_est, reverse=True)[: args.top]:
        print(f"  {e.tokens_est:>9,} tok  p{e.priority}  {e.path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

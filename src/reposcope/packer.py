"""Context packer: fit a repository into a token budget without losing structure.

Whole files are preferred. A file is only truncated (head kept) when the
remaining budget is still large enough to be useful, and every included file
gets a stable ID plus a header the audit model can cite back.
"""

from __future__ import annotations

import argparse
import hashlib
from dataclasses import dataclass, field
from pathlib import Path

from .ingest import FileEntry, estimate_tokens, walk_repo

DEFAULT_REPO_BUDGET = 3_600_000
MIN_TRUNCATED_FILE_TOKENS = 1_000  # don't bother keeping a sliver of a file


@dataclass
class PackedFile:
    file_id: str
    entry: FileEntry
    text: str
    tokens_est: int
    truncated: bool = False


@dataclass
class PackedContext:
    text: str
    files: list[PackedFile] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)
    duplicates: list[str] = field(default_factory=list)
    tokens_est: int = 0
    budget: int = DEFAULT_REPO_BUDGET

    @property
    def file_count(self) -> int:
        return len(self.files)


def _header(f: PackedFile) -> str:
    e = f.entry
    flag = " TRUNCATED" if f.truncated else ""
    return (
        f"[[FILE id={f.file_id} path={e.path} lang={e.lang} "
        f"lines={e.lines} tokens~{f.tokens_est}{flag}]]"
    )


def _manifest(files: list[PackedFile]) -> str:
    lines = [
        f"REPO MANIFEST: {len(files)} files packed, "
        f"~{sum(f.tokens_est for f in files):,} tokens (estimated)"
    ]
    for f in files:
        flag = " (truncated)" if f.truncated else ""
        lines.append(f"{f.file_id} {f.entry.path} [{f.entry.lang}] ~{f.tokens_est} tok{flag}")
    return "\n".join(lines)


def pack_repo(
    root: Path,
    budget: int = DEFAULT_REPO_BUDGET,
    *,
    include_translations: bool = False,
) -> PackedContext:
    entries = walk_repo(root, include_translations=include_translations)

    packed: list[PackedFile] = []
    dropped: list[str] = []
    duplicates: list[str] = []
    seen_hashes: set[str] = set()
    remaining = budget
    counter = 0

    for entry in entries:  # already sorted by priority, then path
        if entry.tokens_est > remaining:
            if remaining >= MIN_TRUNCATED_FILE_TOKENS and entry.priority <= 3:
                # keep the head of an important file, then stop
                text = (root / entry.path).read_text(encoding="utf-8", errors="replace")
                keep_chars = remaining * 4
                keep_chars -= keep_chars % 80  # keep line boundaries roughly
                text = text[:keep_chars]
                counter += 1
                pf = PackedFile(
                    file_id=f"F{counter:04d}",
                    entry=entry,
                    text=text,
                    tokens_est=estimate_tokens(len(text)),
                    truncated=True,
                )
                packed.append(pf)
                dropped.append(entry.path)
                remaining = 0
            else:
                dropped.append(entry.path)
                continue
            break

        text = (root / entry.path).read_text(encoding="utf-8", errors="replace")
        digest = hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()
        if digest in seen_hashes:
            duplicates.append(entry.path)
            continue
        seen_hashes.add(digest)

        counter += 1
        pf = PackedFile(
            file_id=f"F{counter:04d}",
            entry=entry,
            text=text,
            tokens_est=estimate_tokens(len(text)),
        )
        packed.append(pf)
        remaining -= pf.tokens_est

    parts = [_manifest(packed), ""]
    for f in packed:
        parts.append(_header(f))
        parts.append(f.text)
        if not f.text.endswith("\n"):
            parts.append("")
        parts.append(f"[[END {f.file_id}]]")
        parts.append("")

    text = "\n".join(parts)
    return PackedContext(
        text=text,
        files=packed,
        dropped=dropped,
        duplicates=duplicates,
        tokens_est=estimate_tokens(len(text)),
        budget=budget,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pack a repository into a token budget.")
    parser.add_argument("path", type=Path)
    parser.add_argument("--budget", type=int, default=DEFAULT_REPO_BUDGET)
    parser.add_argument("--out", type=Path, default=None, help="write packed context here")
    parser.add_argument("--include-translations", action="store_true")
    args = parser.parse_args(argv)

    ctx = pack_repo(args.path, args.budget, include_translations=args.include_translations)
    print(f"packed {ctx.file_count} files, ~{ctx.tokens_est:,} tokens "
          f"(budget {ctx.budget:,}), dropped {len(ctx.dropped)}, "
          f"duplicates {len(ctx.duplicates)}")
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(ctx.text, encoding="utf-8")
        print(f"wrote {args.out} ({len(ctx.text):,} chars)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

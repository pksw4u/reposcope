"""reposcope CLI: audit, pack, verify."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .audit import run_audit
from .client import SavantClient
from .packer import DEFAULT_REPO_BUDGET, pack_repo
from .report import render_html, write_report
from .schema import AuditReport
from .verify import split_report, verify_report


def _repo_name(path: Path) -> str:
    return path.resolve().name


def cmd_audit(args: argparse.Namespace) -> int:
    root: Path = args.path
    if not root.is_dir():
        print(f"not a directory: {root}", file=sys.stderr)
        return 2

    print(f"[1/4] packing {root} (budget {args.budget:,} tokens)", file=sys.stderr)
    ctx = pack_repo(root, args.budget, include_translations=args.include_translations)
    print(f"      {ctx.file_count} files, ~{ctx.tokens_est:,} tokens", file=sys.stderr)

    print("[2/4] calling Savant (single request over the whole repo)", file=sys.stderr)
    with SavantClient() as client:
        report, result, _ = run_audit(root, client, packed=ctx)
    print(f"      {len(report.findings)} findings, {result.latency_s:.0f}s, "
          f"usage {result.usage.get('total_tokens', '?')} tokens", file=sys.stderr)

    print("[3/4] verifying evidence", file=sys.stderr)
    verify = verify_report(report, root)
    main_report, rejected = split_report(report, verify)
    counts = verify.counts()
    print(f"      verified {counts['verified']}/{len(verify.checks)} findings "
          f"({counts['unverified']} rejected)", file=sys.stderr)

    print("[4/4] writing report", file=sys.stderr)
    out_dir: Path = args.out
    out_dir.mkdir(parents=True, exist_ok=True)
    name = _repo_name(root)
    html_text = render_html(
        main_report, verify, rejected,
        repo_name=name, packed_files=ctx.file_count,
        tokens_est=ctx.tokens_est, latency_s=result.latency_s,
    )
    write_report(out_dir / f"{name}-report.html", html_text)
    payload = {
        "repo": str(root),
        "packed": {
            "files": ctx.file_count,
            "tokens_est": ctx.tokens_est,
            "budget": ctx.budget,
            "dropped": ctx.dropped,
            "duplicates": ctx.duplicates,
        },
        "usage": result.usage,
        "latency_s": result.latency_s,
        "verification": {
            "verified_rate": verify.verified_rate,
            "counts": counts,
            "findings": {c.finding_id: c.status for c in verify.checks},
        },
        "report": json.loads(main_report.model_dump_json()),
        "rejected": [json.loads(f.model_dump_json()) for f in rejected],
    }
    (out_dir / f"{name}-audit.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"done: {out_dir / (name + '-report.html')}", file=sys.stderr)
    return 0


def cmd_pack(args: argparse.Namespace) -> int:
    ctx = pack_repo(args.path, args.budget, include_translations=args.include_translations)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(ctx.text, encoding="utf-8")
    print(f"packed {ctx.file_count} files, ~{ctx.tokens_est:,} tokens -> {args.out}")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    payload = json.loads(args.report.read_text(encoding="utf-8"))
    raw = payload.get("report", payload)
    report = AuditReport.model_validate(raw)
    result = verify_report(report, args.repo)
    counts = result.counts()
    print(f"verified {counts['verified']}/{len(result.checks)} "
          f"({result.verified_rate:.0%}), partial {counts['partial']}, "
          f"unverified {counts['unverified']}")
    for c in result.checks:
        print(f"  {c.finding_id}: {c.status}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="reposcope", description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("audit", help="pack a repo, audit it with Savant, verify, report")
    a.add_argument("path", type=Path)
    a.add_argument("--budget", type=int, default=DEFAULT_REPO_BUDGET)
    a.add_argument("--out", type=Path, default=Path("reports"))
    a.add_argument("--include-translations", action="store_true")
    a.set_defaults(func=cmd_audit)

    p = sub.add_parser("pack", help="write the packed context for inspection")
    p.add_argument("path", type=Path)
    p.add_argument("--budget", type=int, default=DEFAULT_REPO_BUDGET)
    p.add_argument("--out", type=Path, default=Path("demo/cache/packed.txt"))
    p.add_argument("--include-translations", action="store_true")
    p.set_defaults(func=cmd_pack)

    v = sub.add_parser("verify", help="re-verify evidence in a saved report")
    v.add_argument("report", type=Path)
    v.add_argument("repo", type=Path)
    v.set_defaults(func=cmd_verify)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())

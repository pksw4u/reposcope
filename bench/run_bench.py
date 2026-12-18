"""Score the auditor against planted bugs.

Run: python bench/run_bench.py [--budget 340000] [--reuse]

--reuse re-scores the last saved audit without making a new API call.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from reposcope.audit import run_audit
from reposcope.client import SavantClient
from reposcope.packer import pack_repo
from reposcope.verify import VerifyResult, verify_report

TOLERANCE = 5  # lines of slack when matching a finding to a planted bug


def _overlap(a1: int, a2: int, b1: int, b2: int, tol: int = TOLERANCE) -> bool:
    return a1 - tol <= b2 and b1 - tol <= a2


def match(ground_truth: list[dict], report, verify: VerifyResult) -> dict:
    checks = {c.finding_id: c for c in verify.checks}
    hits: dict[str, list[str]] = {b["id"]: [] for b in ground_truth}
    matched_findings = 0

    for finding in report.findings:
        check = checks.get(finding.id)
        if check is None:
            continue
        matched_any = False
        for ev, ec in zip(finding.evidence, check.evidence_checks):
            start = ec.anchored_start or ev.start_line
            end = ec.anchored_end or ev.end_line
            for bug in ground_truth:
                if ev.path != bug["path"]:
                    continue
                if _overlap(start, end, bug["start_line"], bug["end_line"]):
                    hits[bug["id"]].append(finding.id)
                    matched_any = True
        if matched_any:
            matched_findings += 1

    found = sum(1 for v in hits.values() if v)
    total = len(ground_truth)
    reported = len(report.findings)
    counts = verify.counts()
    return {
        "planted": total,
        "found": found,
        "recall": found / total if total else 0.0,
        "reported_findings": reported,
        "matched_findings": matched_findings,
        "precision_lower_bound": matched_findings / reported if reported else 0.0,
        "evidence_located_rate": verify.verified_rate,
        "verification_counts": counts,
        "per_bug": {
            b["id"]: {
                "path": b["path"],
                "kind": b["kind"],
                "description": b["description"],
                "found": bool(hits[b["id"]]),
                "by_findings": hits[b["id"]],
            }
            for b in ground_truth
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", type=Path, default=Path("bench/work/fastapi-planted"))
    parser.add_argument("--budget", type=int, default=340_000)
    parser.add_argument("--max-tokens", type=int, default=96_000)
    parser.add_argument("--out", type=Path, default=Path("reports/bench-audit.json"))
    parser.add_argument("--effort", default="low", choices=["low", "high", "max"])
    parser.add_argument("--reuse", action="store_true")
    args = parser.parse_args(argv)

    ground_truth = json.loads(Path("bench/bugs.json").read_text(encoding="utf-8"))

    if args.reuse:
        payload = json.loads(args.out.read_text(encoding="utf-8"))
        from reposcope.schema import AuditReport

        report = AuditReport.model_validate(payload["report"])
    else:
        ctx = pack_repo(args.repo, args.budget)
        print(f"packed {ctx.file_count} files, ~{ctx.tokens_est:,} tokens")
        with SavantClient() as client:
            report, result, _ = run_audit(args.repo, client, packed=ctx, max_tokens=args.max_tokens,
                                          reasoning_effort=args.effort)
        print(f"audit: {len(report.findings)} findings in {result.latency_s:.0f}s, usage {result.usage}")
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(
            json.dumps({"report": json.loads(report.model_dump_json()), "usage": result.usage},
                       indent=2),
            encoding="utf-8",
        )

    verify = verify_report(report, args.repo)
    metrics = match(ground_truth, report, verify)

    print(f"recall: {metrics['found']}/{metrics['planted']} ({metrics['recall']:.0%})")
    print(f"reported findings: {metrics['reported_findings']}  "
          f"matched: {metrics['matched_findings']}  "
          f"precision lower bound: {metrics['precision_lower_bound']:.0%}")
    print(f"evidence located rate: {metrics['evidence_located_rate']:.0%}")
    for bug_id, info in metrics["per_bug"].items():
        mark = "FOUND" if info["found"] else "miss "
        print(f"  {mark} {bug_id} {info['kind']:14s} {info['path']}")

    summary_path = args.out.with_name(args.out.stem + "-summary.json")
    summary_path.write_text(json.dumps(metrics, indent=2), encoding="utf-8")
    print(f"summary: {summary_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

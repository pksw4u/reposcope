"""Evidence verifier: every finding's quote must exist in the cited file.

The model reproduces code lossily (collapsed lines, dropped quotes or
backslashes), so matching is done on whitespace tokens in three tiers:

- exact:    the quote's token sequence appears verbatim in the file
- fuzzy:    a sliding window around the cited lines scores >= 0.90 similarity
- lossy:    the alphanumeric characters match in order (punctuation was dropped)

Every tier re-anchors to real line numbers. Only unlocated evidence is rejected.
"""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path

from .schema import AuditReport, Evidence, Finding

FUZZY_THRESHOLD = 0.90
SEARCH_WINDOW = 5          # lines of slack around the cited range
MIN_LOSSY_CHARS = 40       # avoid trivial lossy matches like "return None"
LOSSY_THRESHOLD = 0.90

_WORD = re.compile(r"[A-Za-z0-9_]+")


@dataclass
class EvidenceCheck:
    evidence: Evidence
    status: str                      # exact | fuzzy | skeleton | unverified
    ratio: float = 0.0
    anchored_start: int | None = None
    anchored_end: int | None = None
    reason: str = ""


@dataclass
class FindingCheck:
    finding_id: str
    status: str                      # verified | partial | unverified
    evidence_checks: list[EvidenceCheck] = field(default_factory=list)


@dataclass
class VerifyResult:
    checks: list[FindingCheck] = field(default_factory=list)

    def counts(self) -> dict[str, int]:
        out = {"verified": 0, "partial": 0, "unverified": 0}
        for c in self.checks:
            out[c.status] += 1
        return out

    @property
    def verified_rate(self) -> float:
        if not self.checks:
            return 0.0
        counts = self.counts()
        return (counts["verified"] + counts["partial"]) / len(self.checks)


def _tokens_with_lines(lines: list[str]) -> list[tuple[str, int]]:
    out: list[tuple[str, int]] = []
    for lineno, line in enumerate(lines, 1):
        for tok in line.split():
            out.append((tok, lineno))
    return out


def _flat_chars(tokens: list[tuple[str, int]]) -> list[tuple[str, int]]:
    """Alphanumeric characters with their source line, punctuation dropped."""
    out: list[tuple[str, int]] = []
    for tok, lineno in tokens:
        for ch in tok:
            if ch.isalnum() or ch == "_":
                out.append((ch.lower(), lineno))
    return out


def _find_subsequence(haystack: list[str], needle: list[str]) -> int | None:
    if not needle:
        return None
    first = needle[0]
    n = len(needle)
    for i in range(len(haystack) - n + 1):
        if haystack[i] != first:
            continue
        if haystack[i : i + n] == needle:
            return i
    return None


def _read_lines(path: Path) -> list[str] | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None


def _safe_path(root: Path, rel: str) -> Path | None:
    candidate = (root / rel).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError:
        return None
    return candidate


def check_evidence(root: Path, ev: Evidence) -> EvidenceCheck:
    path = _safe_path(root, ev.path)
    if path is None:
        return EvidenceCheck(ev, "unverified", reason="path escapes repo root")
    lines = _read_lines(path)
    if lines is None:
        return EvidenceCheck(ev, "unverified", reason="file not readable")

    file_tokens = _tokens_with_lines(lines)
    quote_tokens = ev.quote.split()
    if not quote_tokens:
        return EvidenceCheck(ev, "unverified", reason="empty quote")
    file_words = [t for t, _ in file_tokens]
    quote_words = quote_tokens

    # 1. exact token sequence anywhere in the file
    pos = _find_subsequence(file_words, quote_words)
    if pos is not None:
        start_line = file_tokens[pos][1]
        end_line = file_tokens[pos + len(quote_words) - 1][1]
        return EvidenceCheck(ev, "exact", ratio=1.0, anchored_start=start_line,
                             anchored_end=end_line,
                             reason="" if start_line == ev.start_line else f"found at lines {start_line}-{end_line}")

    # 2. fuzzy window near the cited range, sized like the quote
    lo = max(1, ev.start_line - SEARCH_WINDOW)
    hi = min(len(lines), ev.end_line + SEARCH_WINDOW)
    window_tokens = [(t, ln) for t, ln in file_tokens if lo <= ln <= hi]
    if window_tokens:
        quote_joined = " ".join(quote_words)
        w = len(quote_words)
        best_ratio, best_span = 0.0, None
        for i in range(len(window_tokens)):
            for span in (w, int(w * 1.2) + 1, max(1, int(w * 0.8))):
                cand = window_tokens[i : i + span]
                if len(cand) < max(1, span // 2):
                    continue
                ratio = SequenceMatcher(None, quote_joined, " ".join(t for t, _ in cand)).ratio()
                if ratio > best_ratio:
                    best_ratio = ratio
                    best_span = (cand[0][1], cand[-1][1])
        if best_ratio >= FUZZY_THRESHOLD and best_span:
            return EvidenceCheck(ev, "fuzzy", ratio=best_ratio,
                                 anchored_start=best_span[0], anchored_end=best_span[1],
                                 reason="similar text found nearby")

    # 3. lossy: alphanumeric characters only, in order (punctuation lost by the model)
    file_flat = _flat_chars(file_tokens)
    quote_flat = list("".join("".join(_WORD.findall(t)) for t in quote_tokens).lower())
    if len(quote_flat) >= MIN_LOSSY_CHARS and len(file_flat) >= len(quote_flat):
        hay = "".join(ch for ch, _ in file_flat)
        needle = "".join(quote_flat)
        idx = hay.find(needle)
        ratio = 1.0
        if idx == -1:
            sm = SequenceMatcher(None, needle, hay, autojunk=False)
            m = sm.find_longest_match(0, len(needle), 0, len(hay))
            if m.size / len(needle) >= LOSSY_THRESHOLD:
                idx, ratio = m.b, m.size / len(needle)
        if idx != -1:
            start_line = file_flat[idx][1]
            end_line = file_flat[idx + len(needle) - 1][1]
            return EvidenceCheck(ev, "lossy", ratio=ratio,
                                 anchored_start=start_line, anchored_end=end_line,
                                 reason="characters match in order; punctuation was lost")

    return EvidenceCheck(ev, "unverified", reason="quote not found in file")


def check_finding(root: Path, finding: Finding) -> FindingCheck:
    ev_checks = [check_evidence(root, ev) for ev in finding.evidence]
    located = sum(1 for c in ev_checks if c.status != "unverified")
    strong = sum(1 for c in ev_checks if c.status in ("exact", "fuzzy"))
    if strong == len(ev_checks):
        status = "verified"
    elif located == len(ev_checks):
        status = "partial"
    else:
        status = "unverified"
    return FindingCheck(finding.id, status, ev_checks)


def verify_report(report: AuditReport, root: Path) -> VerifyResult:
    return VerifyResult([check_finding(root, f) for f in report.findings])


def split_report(report: AuditReport, result: VerifyResult) -> tuple[AuditReport, list[Finding]]:
    """Return (main report with verified/partial findings, unverified findings)."""
    by_id = {c.finding_id: c.status for c in result.checks}
    main, rejected = [], []
    for f in report.findings:
        (rejected if by_id.get(f.id) == "unverified" else main).append(f)
    return report.model_copy(update={"findings": main}), rejected


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify audit evidence against a repo.")
    parser.add_argument("report", type=Path, help="AuditReport JSON")
    parser.add_argument("repo", type=Path)
    args = parser.parse_args(argv)

    report = AuditReport.model_validate(json.loads(args.report.read_text(encoding="utf-8")))
    result = verify_report(report, args.repo)
    counts = result.counts()
    print(f"findings: {len(result.checks)}  verified: {counts['verified']}  "
          f"partial: {counts['partial']}  unverified: {counts['unverified']}  "
          f"located rate: {result.verified_rate:.0%}")
    for check in result.checks:
        print(f"  {check.finding_id}: {check.status}")
        for ec in check.evidence_checks:
            anchor = f" -> {ec.anchored_start}-{ec.anchored_end}" if ec.anchored_start else ""
            print(f"    {ec.status:10s} ratio={ec.ratio:.2f} {ec.evidence.path}:"
                  f"{ec.evidence.start_line}-{ec.evidence.end_line}{anchor} {ec.reason}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Patch pass: turn a verified finding into a tested diff.

Small-context call: only the files the finding touches are sent.
The diff is applied to a temp copy of the repo and the test command (if any)
is run there, so the original tree is never modified.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel

from .audit import extract_json
from .client import SavantClient
from .prompts import PATCH_SYSTEM
from .schema import Finding


class PatchProposal(BaseModel):
    diff: str
    rationale: str
    test_command: str | None = None


@dataclass
class PatchOutcome:
    proposal: PatchProposal | None
    applied: bool = False
    tests_passed: bool | None = None
    test_output: str = ""
    error: str = ""


def _read_files(finding: Finding, root: Path, max_chars: int = 400_000) -> str:
    paths: list[str] = []
    for ev in finding.evidence:
        if ev.path not in paths:
            paths.append(ev.path)
    for p in finding.related_paths:
        if p not in paths:
            paths.append(p)
    chunks, total = [], 0
    for rel in paths:
        path = (root / rel).resolve()
        try:
            path.relative_to(root.resolve())
        except ValueError:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if total + len(text) > max_chars:
            text = text[: max_chars - total]
        chunks.append(f"[[FILE path={rel}]]\n{text}\n[[END]]")
        total += len(text)
    return "\n\n".join(chunks)


def propose_patch(
    client: SavantClient,
    finding: Finding,
    root: Path,
    *,
    max_tokens: int = 12_000,
) -> PatchProposal:
    files = _read_files(finding, root)
    user = (
        f"FINDING\n{json.dumps(json.loads(finding.model_dump_json()), indent=2)}\n\n"
        f"FILES\n{files}\n\n"
        "Return the JSON object now."
    )
    result = client.chat(
        [{"role": "system", "content": PATCH_SYSTEM}, {"role": "user", "content": user}],
        max_tokens=max_tokens,
    )
    return PatchProposal.model_validate(extract_json(result.text))


def repair_unified_diff(diff: str) -> str:
    """Recompute hunk header counts from the body.

    Models write plausible-looking `@@ -a,b +c,d @@` headers whose counts don't
    match the lines that follow, which `git apply` rejects as a corrupt patch.
    """
    lines = diff.splitlines()
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        match = re.match(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@", line)
        if not match:
            out.append(line)
            i += 1
            continue
        old_start, new_start = match.group(1), match.group(2)
        j = i + 1
        body: list[str] = []
        while j < len(lines):
            nxt = lines[j]
            if nxt.startswith("@@"):
                break
            if nxt.startswith("--- ") and j + 1 < len(lines) and lines[j + 1].startswith("+++ "):
                break
            body.append(nxt)
            j += 1
        old_count = sum(1 for b in body if not b.startswith(("+", "\\")))
        new_count = sum(1 for b in body if not b.startswith(("-", "\\")))
        out.append(f"@@ -{old_start},{old_count} +{new_start},{new_count} @@")
        out.extend(body)
        i = j
    return "\n".join(out) + ("\n" if diff.endswith("\n") else "")


def apply_and_test(
    proposal: PatchProposal,
    root: Path,
    *,
    test_timeout: int = 600,
) -> PatchOutcome:
    outcome = PatchOutcome(proposal=proposal)
    with tempfile.TemporaryDirectory(prefix="reposcope-patch-") as tmp:
        dest = Path(tmp) / "repo"
        shutil.copytree(root, dest, ignore=shutil.ignore_patterns(".git"))
        diff_path = Path(tmp) / "fix.diff"
        diff_path.write_text(repair_unified_diff(proposal.diff), encoding="utf-8")

        check = subprocess.run(
            ["git", "apply", "--check", str(diff_path)],
            cwd=dest, capture_output=True, text=True,
        )
        if check.returncode != 0:
            outcome.error = f"diff does not apply: {check.stderr.strip()[:2000]}"
            return outcome
        subprocess.run(["git", "apply", str(diff_path)], cwd=dest, check=True)
        outcome.applied = True

        if proposal.test_command:
            try:
                test = subprocess.run(
                    proposal.test_command, cwd=dest, shell=True,
                    capture_output=True, text=True, timeout=test_timeout,
                )
                outcome.tests_passed = test.returncode == 0
                outcome.test_output = (test.stdout + "\n" + test.stderr)[-6000:]
            except subprocess.TimeoutExpired:
                outcome.tests_passed = False
                outcome.test_output = f"test command timed out after {test_timeout}s"
    return outcome

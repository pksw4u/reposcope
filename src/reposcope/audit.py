"""The audit pass: pack the repo, ask Savant, parse the structured report."""

from __future__ import annotations

import json
from pathlib import Path

from .client import ChatResult, SavantClient
from .packer import DEFAULT_REPO_BUDGET, PackedContext, pack_repo
from .prompts import AUDIT_SYSTEM, AUDIT_TASK
from .schema import AuditOutput, AuditReport, strict_schema


def build_messages(ctx: PackedContext) -> list[dict]:
    schema = json.dumps(AuditOutput.model_json_schema(), indent=None)
    system = AUDIT_SYSTEM.replace("{schema}", schema)
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": ctx.text + "\n\n" + AUDIT_TASK},
    ]


def audit_response_format() -> dict:
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "audit_report",
            "strict": True,
            "schema": strict_schema(AuditOutput),
        },
    }


def extract_json(text: str) -> dict:
    """Pull the first JSON object out of a model reply, tolerating fences/preamble."""
    t = text.strip()
    if t.startswith("```"):
        # drop the opening fence line and any closing fence
        t = t.split("\n", 1)[1] if "\n" in t else t
        if t.rstrip().endswith("```"):
            t = t.rstrip()[:-3]
    start = t.find("{")
    end = t.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("no JSON object found in reply")
    return json.loads(t[start : end + 1])


def parse_report(text: str) -> AuditOutput:
    return AuditOutput.model_validate(extract_json(text))


def run_audit(
    root: Path,
    client: SavantClient,
    *,
    budget: int = DEFAULT_REPO_BUDGET,
    max_tokens: int = 64_000,
    reasoning_effort: str = "low",
    packed: PackedContext | None = None,
    include_translations: bool = False,
) -> tuple[AuditReport, ChatResult, PackedContext]:
    ctx = packed or pack_repo(root, budget, include_translations=include_translations)
    messages = build_messages(ctx)
    result = client.chat(
        messages,
        max_tokens=max_tokens,
        stream=True,
        reasoning_effort=reasoning_effort,
        response_format=audit_response_format(),
        prompt_cache_key="reposcope-audit",
    )
    try:
        output = parse_report(result.text)
    except Exception as exc:
        raw_path = Path("reports/last-raw-reply.txt")
        raw_path.parent.mkdir(parents=True, exist_ok=True)
        raw_path.write_text(result.text, encoding="utf-8")
        raise RuntimeError(
            f"could not parse audit reply (finish_reason={result.finish_reason}, "
            f"usage={result.usage}, latency={result.latency_s:.0f}s); "
            f"raw reply saved to {raw_path}"
        ) from exc
    report = AuditReport(**output.model_dump(), token_usage=result.usage)
    return report, result, ctx

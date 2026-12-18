"""Structured output contracts for the audit."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Severity = Literal["critical", "high", "medium", "low", "info"]
Category = Literal[
    "security", "correctness", "consistency", "resource",
    "concurrency", "config", "maintainability",
]


class Evidence(BaseModel):
    """A verbatim excerpt from one file, with the lines it came from."""

    path: str
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    quote: str = Field(min_length=1)


class Finding(BaseModel):
    id: str
    title: str
    severity: Severity
    category: Category
    claim: str
    evidence: list[Evidence] = Field(min_length=1)
    cross_file: bool = False
    related_paths: list[str] = Field(default_factory=list)
    impact: str
    suggested_fix: str


class AuditOutput(BaseModel):
    """What the model returns. Strict-mode compatible: every field required."""

    repo_summary: str
    arch_notes: str
    findings: list[Finding] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)


class AuditReport(AuditOutput):
    """Model output plus locally filled bookkeeping."""

    token_usage: dict = Field(default_factory=dict)


def strict_schema(model: type[BaseModel]) -> dict:
    """JSON schema with refs inlined and strict-mode rules applied.

    Strict mode wants: root object, every property in `required`,
    `additionalProperties: false` on each object, no defaults.
    """
    schema = model.model_json_schema()
    defs = schema.pop("$defs", {})

    def resolve(node):
        if isinstance(node, list):
            return [resolve(x) for x in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            name = node["$ref"].rsplit("/", 1)[-1]
            merged = resolve(defs[name])
            extra = {k: v for k, v in node.items() if k != "$ref"}
            if extra and isinstance(merged, dict):
                merged = {**merged, **resolve(extra)}
            return merged
        out = {k: resolve(v) for k, v in node.items() if k != "default"}
        if out.get("type") == "object" and "properties" in out:
            out["additionalProperties"] = False
            out["required"] = list(out["properties"].keys())
        return out

    return resolve(schema)

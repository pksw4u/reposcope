"""Shareable HTML/Markdown report from an AuditReport + VerifyResult."""

from __future__ import annotations

import html
import json
from datetime import datetime, timezone
from pathlib import Path

from .schema import AuditReport, Finding
from .verify import FindingCheck, VerifyResult

SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}
SEVERITY_COLOR = {
    "critical": "#d1242f", "high": "#e05d00", "medium": "#b08800",
    "low": "#57606a", "info": "#8250df",
}

_CSS = """
:root { color-scheme: light; }
* { box-sizing: border-box; }
body { margin: 0; font: 15px/1.55 -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
       color: #1f2328; background: #f6f8fa; }
.wrap { max-width: 1040px; margin: 0 auto; padding: 32px 24px 80px; }
header h1 { margin: 0; font-size: 28px; letter-spacing: -0.02em; }
header .sub { color: #57606a; margin-top: 4px; }
.stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 12px; margin: 24px 0; }
.stat { background: #fff; border: 1px solid #d0d7de; border-radius: 10px; padding: 14px 16px; }
.stat .v { font-size: 22px; font-weight: 650; }
.stat .k { color: #57606a; font-size: 12px; text-transform: uppercase; letter-spacing: .04em; }
section { margin-top: 32px; }
h2 { font-size: 18px; margin: 0 0 12px; }
.prose { background: #fff; border: 1px solid #d0d7de; border-radius: 10px; padding: 16px 18px; white-space: pre-wrap; }
.card { background: #fff; border: 1px solid #d0d7de; border-left: 4px solid #57606a;
        border-radius: 10px; padding: 16px 18px; margin-bottom: 14px; }
.card h3 { margin: 4px 0 8px; font-size: 16px; }
.badges { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.badge { font-size: 11px; font-weight: 650; text-transform: uppercase; letter-spacing: .05em;
         padding: 2px 8px; border-radius: 999px; color: #fff; }
.badge.ghost { background: #eaeef2; color: #57606a; }
.tag { font-size: 11px; color: #57606a; border: 1px solid #d0d7de; border-radius: 999px; padding: 1px 8px; }
.claim { margin: 8px 0; }
.label { font-size: 12px; font-weight: 650; color: #57606a; text-transform: uppercase;
         letter-spacing: .04em; margin: 14px 0 6px; }
pre { background: #f6f8fa; border: 1px solid #d0d7de; border-radius: 8px; padding: 10px 12px;
      overflow-x: auto; font: 12.5px/1.5 ui-monospace, SFMono-Regular, Consolas, monospace; margin: 4px 0 10px; }
.ev-head { font: 12.5px ui-monospace, Consolas, monospace; color: #0969da; }
.ev-status { font-size: 11px; margin-left: 8px; }
details { background: #fff; border: 1px solid #d0d7de; border-radius: 10px; padding: 12px 16px; }
details + details { margin-top: 10px; }
summary { cursor: pointer; font-weight: 600; }
.muted { color: #57606a; }
footer { margin-top: 40px; color: #57606a; font-size: 12px; }
"""


def _e(text: str) -> str:
    return html.escape(text)


def _badge(text: str, color: str | None = None) -> str:
    style = f' style="background:{color}"' if color else ""
    cls = "badge" if color else "badge ghost"
    return f'<span class="{cls}"{style}>{_e(text)}</span>'


def _status_for(checks: list[FindingCheck], finding_id: str) -> str:
    for c in checks:
        if c.finding_id == finding_id:
            return c.status
    return "unknown"


def _finding_html(f: Finding, status: str) -> str:
    color = SEVERITY_COLOR.get(f.severity, "#57606a")
    badges = [
        _badge(f.severity, color),
        _badge(f.category),
        _badge(f"evidence {status}"),
    ]
    if f.cross_file:
        badges.append('<span class="tag">cross-file</span>')
    ev_html = []
    for ev in f.evidence:
        ev_html.append(
            f'<div class="ev-head">{_e(ev.path)}:{ev.start_line}-{ev.end_line}</div>'
            f"<pre>{_e(ev.quote)}</pre>"
        )
    related = ""
    if f.related_paths:
        related = (
            '<div class="label">Related paths</div><div class="muted">'
            + ", ".join(f"<code>{_e(p)}</code>" for p in f.related_paths)
            + "</div>"
        )
    return f"""
<article class="card" style="border-left-color:{color}">
  <div class="badges">{''.join(badges)}</div>
  <h3>{_e(f.title)}</h3>
  <p class="claim">{_e(f.claim)}</p>
  <div class="label">Evidence</div>{''.join(ev_html)}
  <div class="label">Impact</div><div>{_e(f.impact)}</div>
  <div class="label">Suggested fix</div><div>{_e(f.suggested_fix)}</div>
  {related}
</article>"""


def render_html(
    report: AuditReport,
    verify: VerifyResult,
    rejected: list[Finding],
    *,
    repo_name: str,
    packed_files: int,
    tokens_est: int,
    latency_s: float | None = None,
) -> str:
    counts = verify.counts()
    usage = report.token_usage or {}
    sorted_findings = sorted(
        report.findings, key=lambda f: (SEVERITY_ORDER.get(f.severity, 9), f.id)
    )
    cards = "".join(
        _finding_html(f, _status_for(verify.checks, f.id)) for f in sorted_findings
    )
    rejected_html = "".join(
        f"<details><summary>{_e(f.title)} <span class='muted'>"
        f"({_e(f.severity)} · {_e(f.category)})</span></summary>"
        f"<p class='muted'>Rejected: evidence could not be located in the cited file.</p>"
        f"<p>{_e(f.claim)}</p></details>"
        for f in rejected
    ) or "<p class='muted'>None. Every finding passed verification.</p>"
    gaps = "".join(f"<li>{_e(g)}</li>" for g in report.gaps) or "<li class='muted'>None reported.</li>"
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    latency = f"{latency_s:.0f}s" if latency_s else "n/a"

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>reposcope report - {_e(repo_name)}</title>
<style>{_CSS}</style></head>
<body><div class="wrap">
<header>
  <h1>reposcope</h1>
  <div class="sub">Whole-repository audit of <strong>{_e(repo_name)}</strong> · {stamp} · SubQ Savant</div>
</header>
<div class="stats">
  <div class="stat"><div class="v">{packed_files:,}</div><div class="k">files in context</div></div>
  <div class="stat"><div class="v">~{tokens_est/1e6:.2f}M</div><div class="k">tokens (est.)</div></div>
  <div class="stat"><div class="v">{len(report.findings)}</div><div class="k">verified findings</div></div>
  <div class="stat"><div class="v">{verify.verified_rate:.0%}</div><div class="k">evidence verified</div></div>
  <div class="stat"><div class="v">{latency}</div><div class="k">audit latency</div></div>
</div>

<section><h2>Repository summary</h2>
  <div class="prose">{_e(report.repo_summary)}</div>
</section>

<section><h2>Architecture notes</h2>
  <div class="prose">{_e(report.arch_notes)}</div>
</section>

<section><h2>Findings ({len(sorted_findings)})</h2>{cards or "<p class='muted'>No findings.</p>"}</section>

<section><h2>Gaps</h2><ul>{gaps}</ul></section>

<section><h2>Rejected by the verifier ({len(rejected)})</h2>{rejected_html}</section>

<footer>reposcope · model {_e(str(usage.get("model", "SubQ Savant")))} ·
usage {_e(json.dumps({k: v for k, v in usage.items() if k != "completion_tokens_details"}))}</footer>
</div></body></html>"""


def write_report(path: Path, html_text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html_text, encoding="utf-8")

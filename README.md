# reposcope

**Whole-repository code audit in a single request to SubQ Savant - every finding backed by a verified `file:line` quote.**

Most "AI code review" tools chunk a repo, embed it, and retrieve snippets. reposcope does the opposite: it packs the entire repository (source, config, tests) into one request to SubQ Savant, whose 4M-token context makes retrieval unnecessary. The example audit sends **1,094,270 prompt tokens in a single request** (the full FastAPI library plus its test suite); a full checkout including docs packs to ~1.8M.

The second half is trust. An audit is only useful if its citations are real, so every finding's evidence is mechanically re-checked against the cited files before it reaches the report. Unverifiable findings are rejected, not shipped.

## How Savant is used

- **One request per repository.** `packer.py` fits the repo into the 4M context (priority-ordered, whole files, ~4 chars/token estimate with a safety margin).
- **Structured output.** The audit reply is constrained with `response_format: json_schema` built from the Pydantic `AuditOutput` model (strict mode: all properties required, `additionalProperties: false`).
- **Reasoning control.** `reasoning_effort` is configurable (`low` for fast passes, `high` for the benchmark's best result); reasoning and answer share the `max_tokens` allowance, so the CLI sizes it accordingly.
- **Streaming + caching.** Requests stream (SSE) so long prefills don't drop, and a `prompt_cache_key` plus stable prefix ordering makes repeat passes cheaper.
- **No tools, no retrieval.** Savant sees the whole corpus in one prompt; the "tools" are local Python (packing, verification, diffing), not model calls.

## Pipeline

```
repo -> ingest (filter/prioritize) -> packer (budget, manifest, file IDs)
     -> Savant audit (structured JSON findings with verbatim evidence)
     -> verifier (exact / fuzzy / lossy-char match, re-anchored to real lines)
     -> HTML + JSON report   (+ optional patch pass: diff -> apply -> test)
```

**Verifier tiers** - the model reproduces code lossily (collapsed lines, dropped quotes), so matching is token-based:
1. `exact` - the quote's token sequence appears verbatim in the file
2. `fuzzy` - a window near the cited lines scores >= 0.90 similarity
3. `lossy` - alphanumeric characters match in order (punctuation was lost)

All tiers re-anchor to real line numbers. A finding with no locatable evidence is rejected.

## Benchmark

8 real bugs planted into FastAPI source (auth bypass, off-by-one, dropped limiter, data loss, contract break, ...), ground truth in `bench/bugs.json`:

| Run | Reasoning | Recall | Precision* | Evidence located | Latency |
|-----|-----------|--------|------------|------------------|---------|
| audit-fastapi-340K | low | 2/8 (25%) | 100% | 100% | 193s |
| audit-fastapi-340K | high | **4/8 (50%)** | **100%** | 100% | 608s |

\* lower bound: every reported finding matched a planted bug. Unmatched findings are not counted as wrong - the repo has real bugs too.

Reproduce: `python bench/plant_bugs.py && python bench/run_bench.py --effort high`

## Real audit of FastAPI (1.09M prompt tokens, library + full test suite)

Three findings, all evidence verified (100%) after re-anchoring, including:
- the WebSocket validation handler passing a list as the ASGI close `reason`
- body-limit middleware never recording that the response started
- nondeterministic operation IDs for multi-method routes

The same report is in `examples/fastapi-report.html`.

## Example output

- `examples/fastapi-report.html` - the audit report for FastAPI (self-contained, open it in a browser)
- `examples/bench-summary.json` - the high-effort benchmark metrics

## Quickstart

```bash
python -m venv .venv && .venv/Scripts/pip install httpx pydantic
export SUBQ_API_KEY=sk-...            # PowerShell: $env:SUBQ_API_KEY='sk-...'
export PYTHONPATH=src
# or: copy .env.example to .env and paste your key there (loaded automatically)

# measure a repo
python -m reposcope.ingest path/to/repo

# write the packed context (inspect what the model will see)
python -m reposcope.pack path/to/repo --out demo/cache/packed.txt

# audit it (packs, calls Savant, verifies, writes HTML + JSON)
python -m reposcope.cli audit path/to/repo --budget 340000 --out reports

# re-verify a saved report
python -m reposcope.verify reports/repo-audit.json path/to/repo
```

Optional env: `SUBQ_BASE_URL` (default `https://api.subq.ai/v1`), `SUBQ_MODEL` (default `subq-savant-1.4`).

## Repository layout

```
src/reposcope/
  ingest.py       repo walk, filters, token estimate, priorities
  packer.py       budgeted packing, manifest, stable file IDs
  client.py       SubQ client: streaming, retries, usage
  schema.py       Pydantic contracts + strict JSON schema
  prompts.py      audit and patch prompts
  audit.py        pack -> call -> parse
  verify.py       evidence verification (the trust layer)
  report.py       self-contained HTML report
  patch.py        diff proposal, apply in temp copy, run tests
  cli.py          audit | pack | verify
bench/            planted bugs, ground truth, scorer
prompts/          prompt sources
reports/          generated reports (gitignored)
```

## Limitations

- **Very large contexts and reasoning share the output cap.** At 1.8M tokens the model spent the whole 48K completion allowance reasoning and returned no answer. The example completes at 1.09M prompt tokens (48K reasoning, 96K cap); raising `max_tokens` extends the ceiling at the cost of latency.
- Token counts are estimated locally (~4 chars/token); the API reports exact usage, which the report records.
- The benchmark is small (8 bugs, one repo); recall is deliberately traded for verified precision.

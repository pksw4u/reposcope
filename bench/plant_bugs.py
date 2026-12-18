"""Plant known bugs into a copy of the demo repo, with ground truth.

Each entry is an exact textual replacement that is unique in its file.
Run: python bench/plant_bugs.py [--check] [--dest bench/work/fastapi]
"""

from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

BUGS: list[dict] = [
    {
        "id": "B01",
        "path": "fastapi/security/oauth2.py",
        "severity": "critical",
        "kind": "auth bypass",
        "description": "Bearer check inverted: a request with NO Authorization header "
                       "is let through (returns empty param) instead of raising 401.",
        "old": (
            "        scheme, param = get_authorization_scheme_param(authorization)\n"
            '        if not authorization or scheme.lower() != "bearer":\n'
            "            if self.auto_error:\n"
            "                raise self.make_not_authenticated_error()\n"
            "            else:\n"
            "                return None\n"
            "        return param"
        ),
        "new": (
            "        scheme, param = get_authorization_scheme_param(authorization)\n"
            '        if authorization and scheme.lower() != "bearer":\n'
            "            if self.auto_error:\n"
            "                raise self.make_not_authenticated_error()\n"
            "            else:\n"
            "                return None\n"
            "        return param"
        ),
    },
    {
        "id": "B02",
        "path": "fastapi/security/oauth2.py",
        "severity": "medium",
        "kind": "parsing bug",
        "description": "OAuth2 scopes are space-separated per RFC 6749; splitting on comma "
                       "mangles multi-scope strings.",
        "old": "        self.scopes = scope.split()",
        "new": '        self.scopes = scope.split(",")',
    },
    {
        "id": "B03",
        "path": "fastapi/security/utils.py",
        "severity": "medium",
        "kind": "parsing bug",
        "description": "Authorization param no longer stripped and scheme no longer cleaned: "
                       "trailing whitespace leaks into bearer tokens.",
        "old": (
            '    scheme, _, param = authorization_header_value.partition(" ")\n'
            "    return scheme, param.strip()"
        ),
        "new": (
            '    scheme, _, param = authorization_header_value.partition(" ")\n'
            "    return scheme.strip(), param"
        ),
    },
    {
        "id": "B04",
        "path": "fastapi/utils.py",
        "severity": "medium",
        "kind": "off-by-one",
        "description": "Status 200 is treated like 1xx: bodies are disallowed for it.",
        "old": "    return not (current_status_code < 200 or current_status_code in {204, 205, 304})",
        "new": "    return not (current_status_code <= 200 or current_status_code in {204, 205, 304})",
    },
    {
        "id": "B05",
        "path": "fastapi/utils.py",
        "severity": "medium",
        "kind": "data loss",
        "description": "deep_dict_update overwrites list values instead of concatenating: "
                       "existing entries are silently dropped.",
        "old": "            main_dict[key] = main_dict[key] + update_dict[key]",
        "new": "            main_dict[key] = update_dict[key]",
    },
    {
        "id": "B06",
        "path": "fastapi/exception_handlers.py",
        "severity": "medium",
        "kind": "contract break",
        "description": "Validation errors return 400 instead of the documented 422.",
        "old": (
            "    return JSONResponse(\n"
            "        status_code=422,\n"
            '        content={"detail": jsonable_encoder(exc.errors())},\n'
            "    )"
        ),
        "new": (
            "    return JSONResponse(\n"
            "        status_code=400,\n"
            '        content={"detail": jsonable_encoder(exc.errors())},\n'
            "    )"
        ),
    },
    {
        "id": "B07",
        "path": "fastapi/concurrency.py",
        "severity": "high",
        "kind": "deadlock risk",
        "description": "Dropped limiter=exit_limiter on the exception path: __exit__ can wait "
                       "for worker capacity that is already exhausted (the comment above "
                       "explains exactly why this must not happen).",
        "old": (
            "                await anyio.to_thread.run_sync(\n"
            "                    cm.__exit__, type(e), e, e.__traceback__, limiter=exit_limiter\n"
            "                )"
        ),
        "new": (
            "                await anyio.to_thread.run_sync(\n"
            "                    cm.__exit__, type(e), e, e.__traceback__\n"
            "                )"
        ),
    },
    {
        "id": "B08",
        "path": "fastapi/background.py",
        "severity": "medium",
        "kind": "off-by-one",
        "description": "The last background task is silently never awaited.",
        "old": "        for task in self.tasks:",
        "new": "        for task in self.tasks[:-1]:",
    },
]


def check_unique(source_root: Path) -> list[str]:
    problems = []
    for bug in BUGS:
        text = (source_root / bug["path"]).read_text(encoding="utf-8")
        count = text.count(bug["old"])
        if count != 1:
            problems.append(f"{bug['id']}: expected 1 match in {bug['path']}, found {count}")
    return problems


def plant(source_root: Path, dest: Path) -> list[dict]:
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(source_root, dest, ignore=shutil.ignore_patterns(".git"))
    ground_truth = []
    for bug in BUGS:
        path = dest / bug["path"]
        text = path.read_text(encoding="utf-8")
        assert text.count(bug["old"]) == 1, bug["id"]
        new_text = text.replace(bug["old"], bug["new"])
        start = new_text.index(bug["new"])
        start_line = new_text[:start].count("\n") + 1
        end_line = start_line + bug["new"].count("\n")
        path.write_text(new_text, encoding="utf-8")
        ground_truth.append(
            {
                "id": bug["id"],
                "path": bug["path"],
                "start_line": start_line,
                "end_line": end_line,
                "severity": bug["severity"],
                "kind": bug["kind"],
                "description": bug["description"],
            }
        )
    return ground_truth


def write_bugs_md(ground_truth: list[dict], path: Path) -> None:
    lines = ["# Planted bugs (ground truth)", ""]
    for bug in ground_truth:
        lines += [
            f"## {bug['id']} - {bug['kind']} ({bug['severity']})",
            "",
            f"`{bug['path']}:{bug['start_line']}-{bug['end_line']}`",
            "",
            bug["description"],
            "",
        ]
    path.write_text("\n".join(lines), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", type=Path, default=Path("demo-repos/fastapi"))
    parser.add_argument("--dest", type=Path, default=Path("bench/work/fastapi-planted"))
    parser.add_argument("--check", action="store_true", help="only validate snippet uniqueness")
    args = parser.parse_args(argv)

    problems = check_unique(args.repo)
    if problems:
        for p in problems:
            print("FAIL", p)
        return 1
    print(f"all {len(BUGS)} bug snippets are unique")
    if args.check:
        return 0

    ground_truth = plant(args.repo, args.dest)
    out = Path("bench/bugs.json")
    out.write_text(json.dumps(ground_truth, indent=2), encoding="utf-8")
    write_bugs_md(ground_truth, Path("bench/bugs.md"))
    print(f"planted {len(ground_truth)} bugs into {args.dest}")
    print(f"ground truth: {out} and bench/bugs.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

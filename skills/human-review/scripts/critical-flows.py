#!/usr/bin/env python3
"""Does this branch change a critical method?

A team marks a method critical in its own source — `@critical` in its Javadoc or a comment
above it, or an annotation of its own named `@Critical` — an entry point or any method a
flow runs (Victor, 2 Dec 2026; entry points only since 21 Nov). Critical with it, in every
entry point's flow that reaches it: everything it runs, however many calls down, and every
method on a call path from the entry point down to it. `endpoint-complexity.py` stamps
those methods `inCritical`. A branch whose diff lands inside any of them is touching a
sensitive area, and the page says so with ☢️ in the grade pill, top right, before the
reader has opened a single tab — one mark, whatever the distance from the marker.

The call graphs are the ones `endpoint-complexity.py` already draws for the Complexity
tab, read from both of its snapshots:

  * a hunk's NEW lines are checked against the flows of the working tree (`after`), so an
    edited or added line inside a critical method counts;
  * its OLD lines against the flows of the merge-base (`before`), so a line DELETED from
    such a method counts too, and so does a method the branch removed altogether.

A flow is critical when either side marks a method in it: a branch that deletes the marker
is not let off by its own deletion.

"Proven" here means: the diff hunk's line range intersects the declaration span (its
annotations to its closing brace) of a critical method of the static call graph. The graph
is the Call graphs tab's, with its limits — interface calls fan out to every implementation
(over-counting, which errs toward ☢️), and what runs only by reflection, proxies or
generated code past its leaf is invisible. A snapshot without spans (an older one, or a
project's own producer) proves nothing and the page shows no ☢️ rather than a guessed one.

A marker no entry point's flow reaches guards nothing — the graph only exists below entry
points — and is listed under `unreached` so the Call graphs tab can say so instead of
letting it sit there looking like protection.

Usage:
    critical-flows.py before.json after.json --base origin/main [--out critical-flows.json]
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", re.M)


def git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout


def hunks(diff: str) -> dict[str, dict[str, list[tuple[int, int]]]]:
    """`{path: {"old": [(a, b)…], "new": [(c, d)…]}}` from a `-U0` diff — the line ranges
    each hunk removes from the base and writes into the working tree, inclusive. A hunk
    that only adds has no old range, one that only deletes has no new range."""
    out: dict[str, dict[str, list[tuple[int, int]]]] = {}
    old_path = new_path = None
    for line in diff.splitlines():
        if line.startswith("--- "):
            old_path = None if line[4:] == "/dev/null" else line[4:].removeprefix("a/")
        elif line.startswith("+++ "):
            new_path = None if line[4:] == "/dev/null" else line[4:].removeprefix("b/")
        elif line.startswith("@@"):
            m = HUNK.match(line)
            if not m:
                continue
            a, b = int(m.group(1)), int(m.group(2) or 1)
            c, d = int(m.group(3)), int(m.group(4) or 1)
            if b and old_path:
                out.setdefault(old_path, {"old": [], "new": []})["old"].append((a, a + b - 1))
            if d and new_path:
                out.setdefault(new_path, {"old": [], "new": []})["new"].append((c, c + d - 1))
    return out


def spans(item: dict) -> list[tuple[int, int]]:
    """The declaration span(s) of one flow item, or [] when the snapshot does not say."""
    if item.get("spans"):
        return [(int(a), int(b)) for a, b in item["spans"]]
    if item.get("line") and item.get("endLine"):
        return [(int(item["line"]), int(item["endLine"]))]
    return []


def entry_key(e: dict) -> tuple[str, str, str]:
    return (e.get("kind") or "http", e.get("httpMethod") or "", e.get("path") or "")


def entry_name(e: dict) -> str:
    """`POST /api/visits`, `MCP createVisit`, `JOB RagIngestion.poll` — what the hover says."""
    verb = e.get("httpMethod") or ""
    return f"{verb} {e.get('path') or e.get('handler') or ''}".strip()


def _overlap(ranges: list[tuple[int, int]], span: tuple[int, int]) -> list[int]:
    """The changed lines of `ranges` that fall inside `span`, each range clipped to it."""
    lo, hi = span
    out: list[int] = []
    for a, b in ranges:
        a, b = max(a, lo), min(b, hi)
        out.extend(range(a, b + 1))
    return out


def touched(before: list[dict], after: list[dict], changed: dict) -> dict:
    """Which critical flows the change reaches, and through which of their critical methods."""
    sides = {"before": {entry_key(e): e for e in before},
             "after": {entry_key(e): e for e in after}}
    critical = sorted({k for side in sides.values() for k, e in side.items() if e.get("critical")})
    report = []
    for k in critical:
        e = sides["after"].get(k) or sides["before"][k]
        hits: dict[str, dict] = {}
        for side, which in (("after", "new"), ("before", "old")):
            flow = (sides[side].get(k) or {}).get("flow") or []
            # A snapshot from when only entry points were marked stamps no method: the
            # whole flow is critical then, which is what its marker meant.
            narrowed = any(i.get("inCritical") for i in flow)
            for item in flow:
                if narrowed and not item.get("inCritical"):
                    continue
                ranges = (changed.get(item.get("file") or "") or {}).get(which) or []
                lines = sorted({n for s in spans(item) for n in _overlap(ranges, s)})
                if not lines:
                    continue
                h = hits.setdefault(item.get("method") or item.get("display"), {
                    "method": item.get("method"), "display": item.get("display"),
                    "file": item.get("file"), "line": item.get("line"),
                    "added": [], "removed": []})
                h["added" if which == "new" else "removed"] = lines
        marker = (sides["after"].get(k) or {}).get("critical") or \
                 (sides["before"].get(k) or {}).get("critical")
        report.append({"kind": k[0], "httpMethod": k[1], "path": k[2],
                       "name": entry_name(e), "handler": e.get("handler", ""),
                       "marker": marker, "marked": (marker or {}).get("methods") or [],
                       "touched": list(hits.values())})
    return {"critical": report,
            "touched": [r for r in report if r["touched"]],
            "provable": any(spans(i) for side in (before, after) for e in side
                            for i in e.get("flow") or [])}


MARKER = r"@[Cc]ritical\b"


def unreached(after: list[dict], grep: str) -> list[dict]:
    """The `@critical` markers of the working tree's main sources that no flow method
    carries: on a method nothing known calls, or on something that is not a method. `grep`
    is `git grep -n` output, `path:line:text`."""
    held = {(m["file"], int(m["line"])) for e in after for i in e.get("flow") or []
            if (m := i.get("critical"))}
    out = []
    for row in grep.splitlines():
        path, _, rest = row.partition(":")
        line, _, text = rest.partition(":")
        # Not the annotation's own file: its Javadoc names the marker without being one.
        if (not line.isdigit() or not re.search(r"(?:^|/)src/main/java/", path)
                or "@interface" in text or Path(path).name == "Critical.java"):
            continue
        if (path, int(line)) not in held:
            out.append({"file": path, "line": int(line)})
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("before")
    ap.add_argument("after")
    ap.add_argument("--base", default="origin/main",
                    help="the ref the branch is compared to; its merge-base is used")
    ap.add_argument("--out", help="where to write the JSON (default: stdout)")
    args = ap.parse_args(argv)

    before = json.loads(Path(args.before).read_text(encoding="utf-8"))
    after = json.loads(Path(args.after).read_text(encoding="utf-8"))
    # The merge-base and the working tree: the same two sides the snapshots were taken on.
    mb = git("merge-base", args.base, "HEAD").strip()
    diff = git("diff", "-U0", "--no-color", "--no-ext-diff", "--no-renames", mb, "--", "*.java")
    result = touched(before, after, hunks(diff))
    found = subprocess.run(["git", "grep", "-n", "-E", MARKER, "--", "*.java"],
                           capture_output=True, text=True)   # exit 1: no marker at all
    result["unreached"] = unreached(after, found.stdout)
    for u in result["unreached"]:
        print(f"[critical] WARNING: @critical at {u['file']}:{u['line']} guards nothing — "
              "no entry point's flow reaches a method carrying it", file=sys.stderr)
    body = json.dumps(result, indent=1)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(body + "\n", encoding="utf-8")
        print(f"[critical] {len(result['critical'])} critical flow(s), "
              f"{len(result['touched'])} touched -> {args.out}", file=sys.stderr)
    else:
        print(body)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

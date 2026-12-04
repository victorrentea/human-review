#!/usr/bin/env python3
"""☢️ — an entry point marked `@critical`, and a branch that changes a method it runs.

Victor, 21 Nov 2026: mark an entry point in the backend code; its whole call graph is then
critical, and a PR that changes any method on it gets ☢️ in the grade pill, top right.
The chain under test: the marker read off the source (`endpoint-complexity.py`), the
spans each flow method carries, the diff intersected with them (`critical-flows.py`), the
mark and its hover in the pill (`grade_pill_with_risk`), the row on the Call graphs tab
(`endpoint-complexity-delta.py`) — and once end to end over a real git repository.
"""
from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ec = _load("endpoint_complexity_crit", "endpoint-complexity.py")
cf = _load("critical_flows", "critical-flows.py")
delta = _load("endpoint_complexity_delta_crit", "endpoint-complexity-delta.py")

CTRL = "app/src/main/java/demo/PayController.java"
SVC = "app/src/main/java/demo/PayService.java"
CONTROLLER = """package demo;

public class PayController {
    private PayService service;

    /**
     * Takes the money.
     * @critical
     */
    @PostMapping("/pay")
    public String pay(String card) {
        return service.charge(card);
    }

    @GetMapping("/ping")
    public String ping() {
        return service.hello();
    }
}
"""
SERVICE = """package demo;

public class PayService {
    public String charge(String card) {
        if (card == null) {
            return "no";
        }
        return "ok";
    }

    public String hello() {
        return "hi";
    }
}
"""


def _entries(files):
    return {e["path"]: e for e in ec.measure(files, engine="regex")}


def test_the_marker_in_the_javadoc_makes_the_entry_point_critical_and_no_other():
    got = _entries({CTRL: CONTROLLER, SVC: SERVICE})
    assert got["/pay"]["critical"] == {"file": CTRL, "line": 8,
                                       "methods": ["PayController.pay(String)"]}
    assert "critical" not in got["/ping"]


@pytest.mark.parametrize("header", [
    "    // @critical: the money path\n    @PostMapping(\"/pay\")\n",
    "    @Critical\n    @PostMapping(\"/pay\")\n",
    "    @PostMapping(\"/pay\") @Critical\n",
])
def test_a_comment_or_an_annotation_of_the_teams_own_marks_it_too(header):
    src = CONTROLLER.replace(
        '    /**\n     * Takes the money.\n     * @critical\n     */\n    @PostMapping("/pay")\n', header)
    assert "@critical\n     */" not in src
    assert "critical" in _entries({CTRL: src, SVC: SERVICE})["/pay"]


def test_a_marker_on_the_previous_method_does_not_leak_onto_the_next():
    src = CONTROLLER.replace("     * @critical\n", "").replace(
        "    @GetMapping(\"/ping\")", "    // @critical belongs to nothing below\n    @GetMapping(\"/ping\")")
    got = _entries({CTRL: src, SVC: SERVICE})
    assert "critical" not in got["/pay"]
    assert "critical" in got["/ping"]


def test_every_flow_method_carries_its_span_from_annotations_to_closing_brace():
    flow = {f["display"].split("(")[0]: f for f in _entries({CTRL: CONTROLLER, SVC: SERVICE})["/pay"]["flow"]}
    assert (flow["PayController.pay"]["line"], flow["PayController.pay"]["endLine"]) == (10, 13)
    assert (flow["PayService.charge"]["line"], flow["PayService.charge"]["endLine"]) == (4, 9)
    assert flow["PayService.charge"]["file"] == SVC


def test_hunks_read_the_old_and_new_ranges_of_a_zero_context_diff():
    diff = ("--- a/X.java\n+++ b/X.java\n@@ -5,0 +6,2 @@\n+a\n+b\n@@ -9 +11 @@\n-c\n+d\n"
            "@@ -20,3 +21,0 @@\n-e\n-f\n-g\n--- a/Gone.java\n+++ /dev/null\n@@ -1,2 +0,0 @@\n-x\n-y\n")
    got = cf.hunks(diff)
    assert got["X.java"] == {"old": [(9, 9), (20, 22)], "new": [(6, 7), (11, 11)]}
    assert got["Gone.java"] == {"old": [(1, 2)], "new": []}


def _snap(files):
    return ec.measure(files, engine="regex")


def test_a_line_changed_deep_in_the_flow_touches_the_critical_entry_point():
    snap = _snap({CTRL: CONTROLLER, SVC: SERVICE})
    got = cf.touched(snap, snap, {SVC: {"old": [(6, 6)], "new": [(6, 6)]}})
    assert [t["name"] for t in got["touched"]] == ["POST /pay"]
    via = got["touched"][0]["touched"]
    assert [v["display"].split("(")[0] for v in via] == ["PayService.charge"]
    assert via[0]["added"] == [6] and via[0]["removed"] == [6]


def test_a_change_outside_every_critical_flow_touches_nothing():
    snap = _snap({CTRL: CONTROLLER, SVC: SERVICE})
    got = cf.touched(snap, snap, {SVC: {"old": [], "new": [(12, 12)]}})   # hello(), /ping's
    assert got["touched"] == [] and [c["name"] for c in got["critical"]] == ["POST /pay"]


def test_a_method_deleted_from_the_flow_counts_off_the_base_side():
    before = _snap({CTRL: CONTROLLER, SVC: SERVICE})
    after = _snap({CTRL: CONTROLLER.replace("service.charge(card)", '"free"'), SVC: SERVICE})
    got = cf.touched(before, after, {SVC: {"old": [(4, 9)], "new": []}})
    assert [t["name"] for t in got["touched"]] == ["POST /pay"]


def test_dropping_the_marker_does_not_let_the_branch_off():
    before = _snap({CTRL: CONTROLLER, SVC: SERVICE})
    after = _snap({CTRL: CONTROLLER.replace("     * @critical\n", ""), SVC: SERVICE})
    got = cf.touched(before, after, {SVC: {"old": [(6, 6)], "new": [(6, 6)]}})
    assert [t["name"] for t in got["touched"]] == ["POST /pay"]


def test_a_snapshot_without_spans_proves_nothing():
    snap = _snap({CTRL: CONTROLLER, SVC: SERVICE})
    for e in snap:
        for f in e["flow"]:
            for k in ("line", "endLine", "spans"):
                f.pop(k, None)
    got = cf.touched(snap, snap, {SVC: {"old": [(6, 6)], "new": [(6, 6)]}})
    assert got["touched"] == [] and got["provable"] is False


# ── the marker on any method, not only an entry point (Victor, 2 Dec 2026) ────────────

GW = "app/src/main/java/demo/Gateway.java"
DEEP_CONTROLLER = """package demo;

public class PayController {
    private PayService service;

    @PostMapping("/pay")
    public String pay(String card) {
        service.audit(card);
        return service.charge(card);
    }

    @GetMapping("/ping")
    public String ping() {
        return service.hello();
    }
}
"""
DEEP_SERVICE = """package demo;

public class PayService {
    private Gateway gateway;

    /** @critical takes the money */
    public String charge(String card) {
        return gateway.send(card);
    }

    public void audit(String card) {
        System.out.println(card);
    }

    public String hello() {
        return "hi";
    }
}
"""
GATEWAY = """package demo;

public class Gateway {
    public String send(String card) {
        if (card == null) {
            return "no";
        }
        return "ok";
    }
}
"""
DEEP = {CTRL: DEEP_CONTROLLER, SVC: DEEP_SERVICE, GW: GATEWAY}


def _critical_methods(entry):
    return {f["display"].split("(")[0] for f in entry["flow"] if f.get("inCritical")}


def test_a_marker_deep_in_a_flow_makes_its_callers_and_callees_critical_not_its_siblings():
    got = _entries(DEEP)
    assert got["/pay"]["critical"] == {"file": SVC, "line": 6, "methods": ["PayService.charge(String)"]}
    assert _critical_methods(got["/pay"]) == {"PayController.pay", "PayService.charge", "Gateway.send"}
    marked = [f["display"] for f in got["/pay"]["flow"] if f.get("critical")]
    assert marked == ["PayService.charge(String)"]
    assert "critical" not in got["/ping"] and not _critical_methods(got["/ping"])


@pytest.mark.parametrize("path, line, hit", [
    (CTRL, 9, True),     # pay(): a caller of the marked method
    (SVC, 8, True),      # charge(): the marked method itself
    (GW, 5, True),       # send(): what it runs
    (SVC, 12, False),    # audit(): the caller's other callee, on no path to it
    (SVC, 16, False),    # hello(): another flow
])
def test_only_a_change_on_the_call_path_of_the_marked_method_is_radioactive(path, line, hit):
    snap = _snap(DEEP)
    got = cf.touched(snap, snap, {path: {"old": [], "new": [(line, line)]}})
    assert [t["name"] for t in got["touched"]] == (["POST /pay"] if hit else [])
    assert [c["marked"] for c in got["critical"]] == [["PayService.charge(String)"]]


def test_a_snapshot_from_before_methods_were_stamped_keeps_its_whole_flow_critical():
    snap = _snap({CTRL: CONTROLLER, SVC: SERVICE})
    for e in snap:
        for f in e["flow"]:
            f.pop("inCritical", None)
    got = cf.touched(snap, snap, {SVC: {"old": [], "new": [(6, 6)]}})
    assert [t["name"] for t in got["touched"]] == ["POST /pay"]


def test_a_marker_no_flow_reaches_is_reported_as_guarding_nothing():
    snap = _snap(DEEP)
    grep = (f"{SVC}:6:    /** @critical takes the money */\n"
            f"{GW}:3:@Critical public class Gateway {{\n"
            "app/src/main/java/demo/Critical.java:2:public @interface Critical {}\n"
            "app/src/main/java/demo/Critical.java:1:/** Put @Critical on a method. */\n"
            "app/src/test/java/demo/PayTest.java:9:    // @critical\n")
    assert cf.unreached(snap, grep) == [{"file": GW, "line": 3}]
    assert "Gateway.java:3" in delta.unreached_note([{"file": GW, "line": 3}])
    assert delta.unreached_note([]) == ""


# ── the page ───────────────────────────────────────────────────────────────────────────

build = _load("build_review_crit", "build-review-html.py")
TOUCHED = {"touched": [{"name": "POST /pay", "handler": "PayController.pay(String)",
                        "touched": [{"display": "PayService.charge(String)"}]}]}


def test_the_grade_pill_wears_radioactive_after_the_door_and_says_why_on_hover():
    pill = '<a class="titlescore v-good" href="#x" data-tip="Overall quality: 8/10"><b>8</b></a>'
    out = build.grade_pill_with_risk({"_critical": TOUCHED, "mergeRisk": {"door": "two-way"}}, pill)
    assert out.index("✅</span>") < out.index(build.CRITICAL_MARK + "</span>")
    assert 'class="titlecritical"' in out and 'data-cxname="POST /pay"' in out
    tip = out.split('data-tip-html="', 1)[1].split('"', 1)[0]
    assert "Touches 1 critical flow" in tip and "via" not in tip, "one short row (4 Dec 2026)"
    assert "Overall quality: 8/10" in tip


RISK = {"door": "two-way", "blast": "visits API", "blastSize": 1}
PILL = '<a class="titlescore v-good" href="#x" data-tip="Overall quality: 5/10"><b>5</b></a>'


def _rows(out):
    import html as h
    rows = h.unescape(out.split('data-tip-html="', 1)[1].split('"', 1)[0]).split("<br>")
    return [re.sub(r'^<span data-tip-click="[^"]*">(.*)</span>$', r"\1", r) for r in rows]


def test_door_blast_and_grade_are_always_in_the_pill_and_radioactive_is_added_to_them():
    """Victor, 4 Dec 2026: "there were three elements in this tooltip… and one more should
    have appeared: touches one critical flow". ☢️ is a fourth row, not a replacement."""
    plain = build.grade_pill_with_risk({"mergeRisk": RISK}, PILL)
    assert "✅" in plain and "◔" in plain and build.CRITICAL_MARK not in plain
    rows = _rows(plain)
    assert len(rows) == 3 and rows[0].startswith("✅ Two-way door")
    assert "Blast radius ≈25%: visits API" in rows[1] and "Overall quality: 5/10" in rows[2]
    crit = build.grade_pill_with_risk({"mergeRisk": RISK, "_critical": TOUCHED}, PILL)
    marks = crit.split('data-tip-html="', 1)[1].split('"', 1)[1]
    assert (marks.index("✅") < marks.index("◔") < marks.index(build.CRITICAL_MARK)
            < marks.index("<b>5</b>"))
    rows = _rows(crit)
    assert len(rows) == 4 and rows[2] == build.CRITICAL_MARK + " Touches 1 critical flow"
    assert rows[0].startswith("✅ Two-way door") and "Blast radius" in rows[1]
    assert "Overall quality" in rows[3]


def test_the_merge_risk_list_on_the_review_tab_gains_the_critical_line_after_blast_radius():
    spec = {"mergeRisk": RISK, "_critical": TOUCHED}
    out = build.pr_description_html(spec)
    assert out.index("Blast radius") < out.index(build.CRITICAL_MARK + " Touches 1 critical flow")
    assert build.CRITICAL_MARK not in build.pr_description_html({"mergeRisk": RISK})
    assert build.CRITICAL_MARK not in build.merge_risk_md(spec), "not what a push writes to GitHub"


def test_a_grade_without_merge_risk_says_so_instead_of_shrinking():
    """Both demos lost `mergeRisk` when they were re-implemented and their pill quietly
    became a bare `5/10` with a one-line hover. The gap is shown: ❔ and "not assessed"."""
    out = build.grade_pill_with_risk({}, PILL)
    rows = _rows(out)
    assert out.count(build.RISK_UNKNOWN + "</span>") == 1, "one ❔ in the pill, not two"
    assert rows[0] == "❔ Door: not assessed" and rows[1] == "❔ Blast radius: not assessed"
    assert "🔍 Overall quality: 5/10" in rows[2]
    assert build.missing_merge_risk({}) == ["door", "blastSize"]
    assert build.missing_merge_risk({"mergeRisk": RISK}) == []
    assert build.grade_pill_with_risk({}, "") == "", "no grade, nothing to flag"


def test_merge_risk_is_read_back_from_the_pr_description_when_the_content_file_has_none():
    """Demo 1, 4 Dec 2026: PR DESCRIPTION showed the door and the blast radius, the pill
    neither — the block came from GitHub, `mergeRisk` was missing in content.json."""
    body = ("Closes #37.\n\n<!-- hr:merge-risk -->\n**Merge risk**\n"
            "- Two-way door: ✅ a nullable vet column\n"
            "- Blast radius: ◔ **visits API** (about a quarter of the system)\n"
            "<!-- /hr:merge-risk -->\n")
    spec = {"_prBody": {"body": body}}
    assert build.adopt_published_merge_risk(spec)
    assert spec["mergeRisk"] == {"door": "two-way", "why": "a nullable vet column",
                                 "blastSize": 1, "blast": "visits API"}
    mine = {"mergeRisk": {"door": "one-way"}, "_prBody": {"body": body}}
    assert not build.adopt_published_merge_risk(mine) and mine["mergeRisk"] == {"door": "one-way"}
    assert not build.adopt_published_merge_risk({"_prBody": {"body": "no block"}})


def test_radioactive_alone_when_there_is_no_grade_yet():
    out = build.grade_pill_with_risk({"_critical": TOUCHED}, "")
    assert out.startswith('<span class="titlescore ts-alone"') and build.CRITICAL_MARK in out


def test_the_complexity_row_of_a_critical_entry_point_wears_the_mark():
    snap = _snap({CTRL: CONTROLLER, SVC: SERVICE})
    keyed = {(e["kind"], e["httpMethod"], e["path"]): e for e in snap}
    rows = {r["path"]: r for r in delta.compare(keyed, keyed)}
    html = delta.render_row(rows["/pay"], 10)
    assert "cx-crit" in html and "☢" in html and 'data-cxname="POST /pay"' in html
    assert "☢" not in delta.render_row(rows["/ping"], 10)


def test_the_fold_marks_the_marked_method_and_edges_the_ones_it_makes_critical():
    snap = _snap(DEEP)
    keyed = {(e["kind"], e["httpMethod"], e["path"]): e for e in snap}
    rows = {r["path"]: r for r in delta.compare(keyed, keyed)}
    html = delta.render_row(rows["/pay"], 10)
    assert "Runs PayService.charge, marked @critical at PayService.java:6" in html
    blocks = {b.split(">", 1)[1].split("()")[0].rsplit(">", 1)[-1]: b
              for b in html.split('<div class="cg-n')[1:]}
    # Straight-line methods, drawn all the same: the path to the marker is never folded away.
    assert "cg-crit" in blocks["charge"] and "@Critical on this method" in blocks["charge"]
    assert 'class="cg-nuke"' in blocks["charge"].split("</span></span>")[0], "whole on the marker"
    # Dimmed on the ones it makes critical, each saying how it got there (4 Dec 2026).
    assert "cg-crit" in blocks["pay"] and "cg-nuke-dim" in blocks["pay"]
    assert "Critical: leads to charge()" in blocks["pay"]
    assert "cg-crit" in blocks["send"] and "Critical: charge() runs it" in blocks["send"]
    assert "audit" not in blocks or "cg-crit" not in blocks["audit"]
    assert "☢" not in delta.render_row(rows["/ping"], 10)
    assert "cx-hit" not in html and "cg-hit" not in html, "this branch changed none of them"


def test_what_the_branch_changed_of_a_critical_flow_says_changed_and_leads_the_list(monkeypatch):
    """Victor, 4 Dec 2026: "show me where the critical flow is… and which of these methods
    is the dangerous one". The row of a flow the branch touched leads its group and says
    `changed`; so does the method, drawn even though a straight-line callee costs nothing."""
    snap = _snap(DEEP)
    keyed = {(e["kind"], e["httpMethod"], e["path"]): e for e in snap}
    pay = next(e for e in snap if e["path"] == "/pay")
    send = next(f["method"] for f in pay["flow"] if f["method"].endswith("#send"))
    monkeypatch.setattr(delta, "TOUCHED", {send})
    rows = delta.compare(keyed, keyed)
    assert rows[0]["path"] == "/pay" and rows[0]["hit"], "the touched critical flow first"
    assert not any(r["hit"] for r in rows[1:])
    html = delta.render_row(rows[0], 10)
    assert html.index("cx-path") < html.index("cx-nuke") < html.index("cx-hit"), "after the path"
    blocks = {b.split(">", 1)[1].split("()")[0].rsplit(">", 1)[-1]: b
              for b in html.split('<div class="cg-n')[1:]}
    assert "cg-hit" in blocks["send"] and "Changed by this PR" in blocks["send"]
    assert "cg-hit" not in blocks["charge"].split('<div class="cg-k')[0]


def test_touched_methods_are_read_from_critical_flows_json(tmp_path):
    f = tmp_path / "critical-flows.json"
    f.write_text(json.dumps({"touched": [{"name": "POST /pay", "touched": [
        {"method": "demo.PayService#send"}, {"method": "demo.Gateway#post"}]}]}))
    assert delta.load_touched(f) == {"demo.PayService#send", "demo.Gateway#post"}
    assert delta.load_touched(tmp_path / "none.json") == set()


def test_the_complexity_tab_label_turns_red_when_the_branch_changes_a_critical_method():
    src = (HERE / "build-review-html.py").read_text(encoding="utf-8")
    assert 'tab_class, badge_label = "alarm"' in src and "and not nuked" in src


# ── end to end, over a real repository ─────────────────────────────────────────────────

def _git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True,
                   env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@t", "PATH": "/usr/bin:/bin:/usr/local/bin",
                        "HOME": str(root)})


def test_end_to_end_a_branch_editing_the_service_gets_radioactive(tmp_path):
    for rel, text in ((CTRL, CONTROLLER), (SVC, SERVICE)):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text)
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "base")
    _git(tmp_path, "checkout", "-q", "-b", "feature")
    (tmp_path / SVC).write_text(SERVICE.replace('return "ok";', 'return "ok!";'))
    _git(tmp_path, "commit", "-qam", "change")
    run = lambda *a: subprocess.run([sys.executable, *a], cwd=tmp_path, check=True,
                                    capture_output=True, text=True)
    run(str(HERE / "endpoint-complexity.py"), "--engine", "regex", "--base", "main", "--out", "b.json")
    run(str(HERE / "endpoint-complexity.py"), "--engine", "regex", "--out", "a.json")
    run(str(HERE / "critical-flows.py"), "b.json", "a.json", "--base", "main", "--out", "c.json")
    got = json.loads((tmp_path / "c.json").read_text())
    assert [t["name"] for t in got["touched"]] == ["POST /pay"]
    assert got["touched"][0]["touched"][0]["added"] == [8]

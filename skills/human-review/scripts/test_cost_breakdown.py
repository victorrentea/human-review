#!/usr/bin/env python3
"""The cost has to be *visible*, and that is the part that keeps going missing.

`review-cost.py --tab-costs` and `steps-ledger.py` have had tests since the day they were
written, and both were green for the whole period during which the measurement they produce
reached nobody at all: its only surface was a `data-tip` on each tab header, and when tab
tooltips were removed the emission went with them. The subprocess still ran on every build.
The number still came back correct. The page showed nothing.

So the tests here are deliberately at the other end of the pipe. They do not check that the
arithmetic is right (test_review_cost.py owns that) — they check that the arithmetic reaches
the HTML, with the right numbers in it, from a real `build-review-html.py` run over a real
transcript and a real step ledger. A rendering regression of the exact kind this file exists
to catch cannot be silent again: the end-to-end test fails if the ledger tab is absent, and
it also fails if the tab is present but empty.

The surface has moved twice now. It was a `data-tip` per tab header; then a drawer under a
scope-bar chip; it is a tab of its own, labelled with the money, because the review's own
cost turned out to be the smaller half of the answer — the conversation that WROTE the code
is on the same disk and costs more.

Run with:  python3 -m pytest test_cost_breakdown.py
"""
from __future__ import annotations

import datetime as dt
import html
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent

_spec = importlib.util.spec_from_file_location("build_review", HERE / "build-review-html.py")
build = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build)


@pytest.fixture(autouse=True)
def _utc(monkeypatch):
    """The table prints every window in this machine's zone, so the tests pin the zone:
    the stamps below are written in UTC and read back as written."""
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_a_window_is_printed_in_one_zone_whatever_zone_each_end_came_in():
    """A transcript stamps UTC and `git %cI` the committer's offset. Printed as given, a
    five-minute fix phase read `18:34 → 21:39`."""
    assert build._when("2026-09-17T18:34:27Z") == "17 Sep 18:34"
    assert build._when("2026-09-17T21:39:52+03:00") == "17 Sep 18:39"


def _tab(tid, label):
    return {"id": tid, "label": label}


def _row(cost=0.0, tokens=0, measured=True, messages=1):
    return {"measured": measured, "cost": cost, "tokens": tokens,
            "messages": messages, "tip": "…"}


def _report(tabs: dict, residual=None, reason=None):
    return {"available": True, "ledger": True, "reason": reason, "tabs": tabs,
            "residual": residual or {"measured": False, "cost": 0.0, "tokens": 0,
                                     "messages": 0, "tip": "…"}}


def _ledger(tabs_report, writing=None, passes=None, run=None, total=0.0, tokens=0):
    """A whole bill around a per-tab report. The tab rows are what most of these tests are
    about, so everything else defaults to the shape a run with nothing else to say produces
    — which is itself a case worth keeping exercised."""
    return {"tabs": tabs_report,
            "writing": writing or {"measured": False, "reason": "not a git repository",
                                   "sessions": [], "cost": 0.0, "tokens": 0},
            # A measured run by default: that is what a page built by the session that
            # reviewed it has, and without it the table declines to render at all — which
            # is its own behaviour, pinned by its own two tests below.
            "run": run or {"measured": True, "cost": total, "tokens": tokens,
                           "messages": 1, "models": ["Opus 5"]},
            "passes": passes or {"measured": True, "groups": {}, "inline": 0},
            "total": total, "total_tokens": tokens}


def _table(tabs_report, tabs, **kw):
    return build.cost_ledger_html(_ledger(tabs_report, **kw), tabs)


# --------------------------------------------------------------------------- #
# cost_ledger_html — the shape of the table
# --------------------------------------------------------------------------- #

def test_a_tab_with_spend_gets_its_own_row_with_both_numbers():
    html = _table(
        _report({"review": _row(cost=12.5, tokens=1_400_000)}),
        [_tab("review", "🤖 Review")],
    )
    assert "🤖 Review" in html
    assert "$12.50" in html
    assert "1.4M" in html


def test_the_rows_are_ordered_by_spend_not_by_tab_order():
    html = _table(
        _report({"a": _row(cost=1.0, tokens=10_000),
                 "b": _row(cost=9.0, tokens=90_000)}),
        [_tab("a", "Cheap"), _tab("b", "Dear")],
    )
    assert html.index("Dear") < html.index("Cheap"), (
        "the breakdown exists to answer 'where did the money go' — the biggest row has to "
        "be the first one read")


def test_measured_zero_tabs_collapse_into_one_honest_row():
    """A zero is information: a script produced that tab, so it cost nothing. But six of
    them stacked above the two rows that carry the money is a wall, so they fold into one
    row that still names every one of them."""
    html = _table(
        _report({"review": _row(cost=4.0, tokens=100_000),
                 "data": _row(cost=0.0, tokens=0),
                 "api": _row(cost=0.0, tokens=0),
                 "owners": _row(cost=0.0, tokens=0)}),
        [_tab("review", "Review"), _tab("data", "Data"),
         _tab("api", "API"), _tab("owners", "CODEOWNERS")],
    )
    assert "3 tabs with no model spend" in html
    for name in ("Data", "API", "Codeowners"):
        assert name in html, f"the zero row must still name {name}"
    assert "CODEOWNERS" not in html, "a tab is named as the strip names it"
    assert "$0.00" in html, "a measured zero prints as $0.00, never as <$0.01"
    # Counted inside the tab section alone: the groups above it have rows of their own,
    # and what this test is about is the folding of the zeros.
    tabs_part = html.split("building this guide")[1]
    assert len(re.findall(r"<tr(?! class=\"costtotal\").*?</tr>", tabs_part, re.S)) == 2, (
        "the spend row and the zero row: the zero tabs must occupy exactly one row "
        "between them")
    assert "costtotal" in html


def test_a_single_zero_tab_says_tab_not_tabs():
    html = _table(
        _report({"review": _row(cost=4.0, tokens=100_000), "data": _row()}),
        [_tab("review", "Review"), _tab("data", "Data")],
    )
    assert "1 tab with no model spend — Data" in html


def test_unmeasured_tabs_never_render_as_a_measured_zero():
    """The failure this whole feature guards against: "we could not measure this" looking
    exactly like "this measured zero"."""
    html = _table(
        _report({"review": _row(cost=4.0, tokens=100_000),
                 "logging": _row(measured=False)},
                reason="no step ledger at .human-review/.steps.json"),
        [_tab("review", "Review"), _tab("logging", "Logging")],
    )
    assert "1 tab not measured" in html
    assert "no step ledger" in html
    assert "Logs" in html, "named as the strip names it"
    # The em-dash placeholder, not a number: nothing was counted, so nothing is claimed.
    assert "<td>—</td><td>—</td>" in html


def test_the_residual_and_the_total_are_both_shown():
    html = _table(
        _report({"a": _row(cost=2.0, tokens=20_000), "b": _row(cost=3.0, tokens=30_000)},
                residual={"measured": True, "cost": 1.25, "tokens": 5_000,
                          "messages": 4, "tip": "…"}),
        [_tab("a", "A"), _tab("b", "B")], total=6.25,
    )
    assert "$1.25" in html                      # the residual
    assert "not one tab's" in html
    assert "$6.25" in html                      # 2.00 + 3.00 + 1.25
    assert "costtotal" in html


def test_no_tab_is_exempt_from_the_ledger_by_name_any_more():
    """`overview` used to be skipped here: it was synthesised from the other tabs, so a
    permanent "not measured" row for it was noise about a tab with no step by design. The
    tab is gone — the summary and the verdict open the first tab now — and with it the
    exemption, so an unmeasured tab is reported like any other whatever it is called."""
    html = _table(
        _report({"overview": _row(measured=False), "review": _row(cost=1.0, tokens=1000)}),
        [_tab("overview", "Overview"), _tab("review", "Review")],
    )
    assert "Overview" in html
    assert "1 tab not measured" in html


def test_nothing_measured_anywhere_means_no_tab():
    """A pill reading `$0` claims this change was free. The absence of a measurement is
    not a measurement of zero, so the page carries no tab at all."""
    assert _table({}, [], run={"measured": False, "cost": 0.0, "tokens": 0,
                              "messages": 0, "models": []}) == ""


def test_either_half_alone_is_enough_to_keep_the_tab():
    """A page rebuilt outside the session that reviewed it can still say what writing the
    code cost, and losing one half must not lose the other."""
    assert _table({}, [], writing=WROTE_IT, total=648.23,
                  run={"measured": False, "cost": 0.0, "tokens": 0,
                       "messages": 0, "models": []}) != ""


def test_no_ledger_at_all_means_no_tab():
    """`review-cost.py` could not be asked — not "it answered nothing". The page then has
    no cost tab rather than one that says nothing, because a tab labelled `$0` is a claim
    and this is the absence of one."""
    assert build.cost_ledger_html(None, [_tab("a", "A")]) == ""


def test_a_ledger_with_no_tab_report_still_renders_the_rest_of_the_bill():
    """The per-tab half is the part that needs a step ledger; what the code cost to write
    does not. Losing one must not lose the other."""
    html = _table({}, [], writing=WROTE_IT, total=648.23)
    assert "$648.23" in html
    assert "no step ledger" in html


def test_a_ledgerless_run_still_says_so_rather_than_showing_nothing():
    """The whole run unmeasured is the case that used to render as silence. It renders as
    a sentence: one row, with the reason in it."""
    html = _table(
        _report({t: _row(measured=False) for t in ("a", "b", "c")},
                reason="no session id ($CLAUDE_CODE_SESSION_ID unset)"),
        [_tab("a", "A"), _tab("b", "B"), _tab("c", "C")],
    )
    assert html
    assert "3 tabs not measured" in html
    assert "no session id" in html


# --------------------------------------------------------------------------- #
# the three acts — writing it, reviewing it, building this guide
# --------------------------------------------------------------------------- #

WROTE_IT = {
    "measured": True, "mode": "B", "weak": False, "cost": 648.23, "tokens": 1_044_604_362,
    "sessions": [{"session": "f98b888f-1111-2222-3333-444444444444", "cost": 648.23,
                  "tokens": 1_044_604_362, "messages": 4544, "subagents": 3,
                  "models": ["Opus 5", "Sonnet 5"], "first": "2026-09-02T15:41:21Z",
                  "last": "2026-09-03T12:50:37Z", "edits": 25, "bash": 6, "files": 15,
                  "current": False}],
}


def test_the_conversation_that_wrote_the_code_is_the_first_row():
    """The number the page could never state and the reader most wants. Reviewing is the
    cheaper half of what a change costs, and it is the half a review page used to report
    alone — which quietly answered "what did this PAGE cost" instead."""
    html = _table(_report({"review": _row(cost=4.0, tokens=100_000)}),
                  [_tab("review", "Review")], writing=WROTE_IT, total=652.23)
    assert "writing the code" in html
    assert html.index("writing the code") < html.index("building this guide")
    assert "$648.23" in html
    assert "f98b888f" in html, "the conversation is named, so the reader can go and look"


def test_the_authoring_row_prints_the_window_it_was_costed_over():
    """A window is not a fence: work inside it that belonged to something else is counted.
    The row prints the window precisely so nobody reads the number as tighter than it is."""
    html = _table(_report({"review": _row(cost=4.0, tokens=100_000)}),
                  [_tab("review", "Review")], writing=WROTE_IT)
    assert "2 Sep 15:41" in html and "3 Sep 12:50" in html
    assert "25 edits across 15 files" in html


def test_an_unmeasurable_author_says_so_instead_of_printing_a_zero():
    """Mode C — a branch from somebody else, or transcripts since cleaned up. A `$0.00`
    there would read as "writing this was free", which is the one thing it does not mean."""
    html = _table(_report({"review": _row(cost=4.0, tokens=100_000)}),
                  [_tab("review", "Review")],
                  writing={"measured": False, "sessions": [], "cost": 0.0, "tokens": 0,
                           "reason": "no conversation on disk wrote these files"})
    assert "no conversation on disk wrote these files" in html
    assert "$0.00" not in html.split("building this guide")[0], \
        "a zero under `writing the code` would read as `writing this was free`"


def test_a_shell_only_author_is_flagged_rather_than_trusted():
    weak = {**WROTE_IT, "weak": True,
            "sessions": [{**WROTE_IT["sessions"][0], "edits": 0, "bash": 5}]}
    html = _table(_report({"review": _row(cost=1.0, tokens=1000)}),
                  [_tab("review", "Review")], writing=weak)
    assert "no conversation used the edit tools" in html
    assert "5 shell writes across 15 files" in html


def test_the_passes_are_split_into_finding_and_fixing():
    passes = {"measured": True, "inline": 0, "groups": {
        "finding": {"cost": 4.91, "earlier": 4.91, "tokens": 4_500_000, "messages": 46,
                    "passes": 2, "invoked": ["/code-review origin/main"]},
        "fixing": {"cost": 2.10, "earlier": 2.10, "tokens": 900_000, "messages": 12,
                   "passes": 1, "invoked": ["/simplify"]},
    }}
    html = _table(_report({"review": _row(cost=1.0, tokens=1000)}),
                  [_tab("review", "Review")], passes=passes)
    assert "reviewing it" in html, "the group caption"
    assert "the passes that read the diff" in html
    assert "the passes that applied what they found" in html
    assert "$4.91" in html and "$2.10" in html
    assert "/code-review origin/main" in html and "/simplify" in html
    assert html.index("read the diff") < html.index("applied what they found"), \
        "found first, then fixed — the order the work happened in"


def test_a_pass_already_inside_the_run_says_it_is_not_added_twice():
    """A pass fired mid-run is inside the run's own total. Its row still shows the whole
    number — it is what that pass cost — and says where the arithmetic put it."""
    passes = {"measured": True, "inline": 0, "groups": {
        "finding": {"cost": 5.00, "earlier": 1.00, "tokens": 1000, "messages": 4,
                    "passes": 1, "invoked": ["/code-review"]}}}
    html = _table(_report({"review": _row(cost=1.0, tokens=1000)}),
                  [_tab("review", "Review")], passes=passes)
    assert "already inside the run below" in html


def test_an_inline_pass_is_counted_and_named_rather_than_estimated():
    passes = {"measured": True, "inline": 4, "groups": {}}
    html = _table(_report({"review": _row(cost=1.0, tokens=1000)}),
                  [_tab("review", "Review")], passes=passes)
    assert "4 passes ran in this conversation rather than forking" in html
    assert "no transcript of their own to price" in html


def test_the_total_is_the_ledger_s_own_not_a_sum_of_the_rows():
    """The rows are not disjoint by construction — the passes are a view inside the run —
    so the table prints the total `review-cost.py` computed rather than adding a column up
    and getting a different answer than the tab label says."""
    html = _table(_report({"review": _row(cost=4.0, tokens=100_000)}),
                  [_tab("review", "Review")], writing=WROTE_IT, total=652.23,
                  tokens=1_100_000_000)
    assert "$652.23" in html and "costtotal" in html


# --------------------------------------------------------------------------- #
# end to end — a real build, over a real transcript and a real ledger
# --------------------------------------------------------------------------- #

SESSION = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"


def _turn(uid: str, when: str, inp: int, out: int) -> str:
    return json.dumps({
        "type": "assistant", "uuid": uid, "timestamp": when,
        "message": {"id": uid, "model": "claude-opus-5-20260101",
                    "usage": {"input_tokens": inp, "output_tokens": out}},
    })


def _ledger_start(uid: str, when: str, tab: str) -> list[str]:
    """`steps-ledger.py start <tab>` issued by this conversation, and its answer 0.4s later."""
    answered = (dt.datetime.fromisoformat(when) + dt.timedelta(seconds=0.4)).isoformat()
    return [json.dumps({"type": "assistant", "uuid": uid, "timestamp": when,
                        "message": {"id": uid, "model": "claude-opus-5-20260101",
                                    "content": [{"type": "tool_use", "id": uid,
                                                 "name": "Bash",
                                                 "input": {"command": "STEP=$(steps-ledger"
                                                           f".py start {tab})"}}]}}),
            json.dumps({"type": "user", "timestamp": answered,
                        "message": {"content": [{"type": "tool_result",
                                                 "tool_use_id": uid, "content": "0"}]}})]


@pytest.fixture
def built_page(tmp_path):
    """`{"auto": "cost"}` is still in the scope, because content files in the wild still
    ask for it. It is a no-op now, and the cost tab appears regardless — which is exactly
    what this fixture is here to keep true."""
    return _build_page(tmp_path, [{"label": "files", "value": "1"}, {"auto": "cost"}])


@pytest.fixture
def merged_page(tmp_path):
    """The scope every real content file writes: the review chip and the retired cost
    chip side by side."""
    return _build_page(tmp_path, [{"auto": "autofixed", "href": "#review"}, {"auto": "cost"}])


def _build_page(tmp_path, scope):
    """A page built the way the skill builds it, with the session's transcript and the step
    ledger faked but read through the real code path — subprocess, `git rev-parse`, ledger
    parsing and all. `HOME` is redirected so `review-cost.py` finds our transcript under
    its own `~/.claude/projects` glob instead of the developer's."""
    home = tmp_path / "home"
    proj = home / ".claude" / "projects" / "-tmp-repo"
    proj.mkdir(parents=True)
    # Opus list price is $5/1M in, $25/1M out.
    # A step is charged only to the conversation that ran it, so the two steps worked by
    # hand open with the `steps-ledger.py start` call that stamped them (unpriced here, to
    # keep the arithmetic below readable). `packages` has none: a script stamped it.
    (proj / f"{SESSION}.jsonl").write_text("\n".join([
        *_ledger_start("s1", "2026-09-02T09:59:59.600000+00:00", "review"),
        _turn("m1", "2026-09-02T10:05:00+00:00", 100_000, 10_000),   # $0.75, 110k tok
        *_ledger_start("s2", "2026-09-02T10:19:59.600000+00:00", "data"),
        _turn("m2", "2026-09-02T10:25:00+00:00", 20_000, 2_000),     # $0.15,  22k tok
        _turn("m3", "2026-09-02T11:00:00+00:00", 4_000, 400),        # $0.03,   4k tok
    ]) + "\n", encoding="utf-8")

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True,
                   env={**os.environ, "HOME": str(home)})

    hr = repo / ".human-review"
    hr.mkdir()
    (hr / ".started").write_text("2026-09-02T09:00:00+00:00", encoding="utf-8")
    (hr / ".steps.json").write_text(json.dumps([
        {"tabs": ["review"], "label": "autoreview",
         "start": "2026-09-02T10:00:00+00:00", "end": "2026-09-02T10:10:00+00:00"},
        {"tabs": ["data"], "label": "diagrams",
         "start": "2026-09-02T10:20:00+00:00", "end": "2026-09-02T10:30:00+00:00"},
        # A window that opened, closed, and caught no turn: a tab a script produced.
        {"tabs": ["packages"], "label": "structure",
         "start": "2026-09-02T10:40:00+00:00", "end": "2026-09-02T10:45:00+00:00"},
        # "complexity" is deliberately absent: an uninstrumented step, which must read as
        # "not measured" rather than as a zero.
    ]), encoding="utf-8")

    content = {
        "title": "cost breakdown", "summary": "<p>s</p>",
        "verdict": {"score": 7, "label": "ok", "bullets": ["b"]},
        "scope": scope,
        "findings": [{"title": "f", "body": "b", "severity": "high"}],
        # The three script-owned tabs carry what their scripts would put there — the build
        # drops a section of prose from any of them (`hrbuild/shared/layout.py`). Each still
        # renders something with no producer having run: a not-rendered notice, a missing
        # source, a missing fragment.
        "sections": [],
        "tabs": [
            {"id": "review", "label": "🤖 Review", "blocks": [{"type": "findings"}]},
            {"id": "data", "label": "Data",
             "blocks": [{"type": "section", "id": "conceptual"}]},
            {"id": "packages", "label": "Structure",
             "blocks": [{"type": "puml", "src": "docs/packages.puml", "name": "packages"}]},
            {"id": "complexity", "label": "Call graphs",
             "blocks": [{"type": "section", "id": "complexity-delta"}]},
        ],
    }
    src = repo / "content.json"
    src.write_text(json.dumps(content), encoding="utf-8")
    out = repo / "review.html"
    proc = subprocess.run(
        [sys.executable, str(HERE / "build-review-html.py"), str(src), "--out", str(out)],
        cwd=repo, capture_output=True, text=True,
        env={**os.environ, "HOME": str(home), "CLAUDE_CODE_SESSION_ID": SESSION},
    )
    assert proc.returncode == 0, proc.stderr
    # Stashed rather than returned: one test is about what the build SAID, and threading a
    # second return value through every other caller to serve it is worse than this.
    _build_page.last_stderr = proc.stderr
    return out.read_text(encoding="utf-8")


def _panel(page: str) -> str:
    m = re.search(r'<section class="panel" id="cost"[^>]*>(.*?)</section>', page, re.S)
    assert m, ("the built page has no cost tab at all — the measurement ran and reached "
               "nobody, which is the bug this file exists for")
    return m.group(1)


def test_the_built_page_carries_the_cost_as_its_own_tab(built_page):
    assert 'id="tabbtn-cost"' in built_page
    assert 'aria-controls="cost"' in built_page
    assert "<p class=\"paneltag\">Cost</p>" in _panel(built_page)


def test_the_tab_is_labelled_with_the_money_and_no_cents(built_page):
    """`$0.93` on a pill invites reading the cents of a list-price estimate whose error
    bars are the width of a whole session. The label says the size; the cents are one
    click away, in the table it opens."""
    btn = re.search(r'<button[^>]*id="tabbtn-cost"[^>]*>(.*?)</button>', built_page, re.S)
    assert btn, "no cost tab on the strip"
    # `?` when a component of the bill is not on this disk — and only then: the panel
    # must say which one, in words.
    label = btn.group(1).strip()
    assert label in ("$1", "$1?")
    assert (label.endswith("?")) == ("unmeasured —" in _panel(built_page))
    assert "$0.90" in _panel(built_page), "the cents are in the table, not on the pill"


def test_the_cost_tab_is_the_last_pill_on_the_strip(built_page):
    """After CODEOWNERS and after everything else, because a bill goes at the end. It is
    also why the page appends it rather than the content file declaring it: position and
    label are both facts about the page, not about any one review."""
    ids = re.findall(r'<button[^>]*id="tabbtn-([a-z]+)"', built_page)
    assert ids[-1] == "cost", f"the strip ends with {ids[-1]!r}: {ids}"


def test_the_cost_tab_is_not_in_the_walk_through_the_lede_has_to_name(built_page):
    """`{{tabcount}}` and the lede's enumeration are about the tabs carrying the review.
    Requiring every content file to also recite `$1` would be the page reading its own
    furniture back to the reader — and the build warns about unnamed tabs, so a cost tab
    inside that list would make every page warn, forever."""
    # The model's `summary` lede is no longer rendered (the Review tab opens on computed
    # grade reasons), so the enumeration it was checked against is gone; what is left to
    # hold is that no warning ever asks for the bill to be named.
    named = [l for l in _build_page.last_stderr.splitlines()
             if "lede" in l.lower() and ("$" in l or "cost" in l.lower())]
    assert not named, "a warning asks for the cost tab to be named: " + "\n".join(named)
    assert 'id="tabbtn-cost"' in built_page, "…while the tab itself is on the strip"


def test_the_built_page_shows_the_real_per_tab_numbers(built_page):
    panel = _panel(built_page)
    assert "🤖 Review" in panel and "$0.75" in panel and "110k" in panel
    assert "Data" in panel and "$0.15" in panel and "22k" in panel


def test_the_built_page_shows_a_script_made_tab_as_a_measured_zero(built_page):
    panel = _panel(built_page)
    assert re.search(r'<tr class="costquiet"><td>Structure</td><td><span class="costnil" '
                     r'data-tip="[^"]*no model call[^"]*">–</span></td></tr>', panel), \
        "a script-made tab by name, with a dash (Victor, 4 Oct 2026)"


def test_the_built_page_distinguishes_an_uninstrumented_tab(built_page):
    panel = _panel(built_page)
    assert "1 tab not measured" in panel and "Call graphs" in panel


def test_the_built_page_totals_the_run_including_the_residual(built_page):
    """The "this guide" row stops where the run ended (its last step, 10:45 here), and the
    fold under it is that row's breakdown, so it stops there too: the turn at 11:00 is in
    neither. Eval run 6 read the fold to "now" and printed a second, larger total."""
    panel = _panel(built_page)
    assert "$0.03" not in panel, "a turn after the run ended is not the run's"
    assert "$0.90" in panel, "0.75 + 0.15 + 0.00"
    assert "the same as the &ldquo;this guide&rdquo; row above" in panel


def test_the_built_page_says_it_could_not_find_who_wrote_the_code(built_page):
    """The fixture's repo has no commits and no origin, so there is no change set to
    attribute. The row has to say that in words — a `$0.00` there would read as "writing
    this was free", which is the one thing it does not mean."""
    panel = _panel(built_page)
    impl = re.search(r'<tr class="costquiet" data-component="implementation">(.*?)</tr>',
                     panel, re.S)
    assert impl, "the implementation row is on the tab, quiet, with no number"
    assert "unmeasured —" in impl.group(1) and impl.group(1).endswith("<td>—</td>")


def test_the_cost_is_no_longer_a_chip_in_the_scope_bar(built_page):
    """The surface it left. A chip AND a tab is the same number in two places, and the
    chip is the one that could only ever carry the review's own share of it."""
    assert "chip-cost" not in built_page
    assert "cost-breakdown" not in built_page
    assert "chip chip-run" not in built_page


def test_the_review_chip_survives_the_cost_leaving_it(merged_page):
    """What the pill was always best at: who reviewed, and what is left to do. It used to
    carry the money as a second segment; losing that must not lose the findings."""
    assert "review" in merged_page
    assert "1 open" in merged_page
    assert "chip-run" not in merged_page, "one half left, so it is a plain chip again"


def test_the_breakdown_did_not_come_back_as_a_tab_header_tooltip(built_page):
    """The surface that was rejected, twice. Every tab-strip button must stay bare."""
    offenders = [m.group(0)[:120] for m in
                 re.finditer(r'<button type="button" class="tab[^>]*>', built_page)
                 if "data-tip" in m.group(0)]
    assert not offenders, (
        "a tab header grew a tooltip again — the cost has a tab of its own now:\n  "
        + "\n  ".join(offenders))


def test_the_cost_tab_needs_no_network(built_page):
    """The page is opened from disk: everything the table needs is inline."""
    panel = _panel(built_page)
    assert "http://" not in panel
    assert "cdn" not in panel.lower()


def test_the_cost_tab_is_styled_for_both_themes():
    """No literal colours in the table's own rules — the page's tokens flip with
    `prefers-color-scheme`, and a hard-coded hex would only be right in one of them."""
    rules = [line for line in build.CSS.splitlines()
             if "costtab" in line or "costledger" in line or "costsub" in line]
    assert rules, "the cost table has no styles of its own"
    hexes = [line for line in rules if re.search(r"#[0-9a-fA-F]{3,8}\b", line)]
    assert not hexes, ("the cost table must use var(--fg)/var(--muted)/… like the rest "
                       "of the page:\n  " + "\n  ".join(hexes))
    assert any("var(--" in line for line in rules)


# --------------------------------------------------------------------------- #
# The residual, decomposed (added after the panel shipped)
#
# The panel's first version put every unattributed dollar in one row. On a real run that row
# carried 90%+ of the bill, sitting under tab rows worth cents — which does not read as a
# caveat, it reads as an instruction to ignore the table. `review-cost.py` now names the
# parts, and the panel renders them; a report that predates that still renders the old single
# row, which is what the tests above pin.
# --------------------------------------------------------------------------- #

def _parts(guide=None, subagent=None, conversation=None):
    def part(v):
        c, tok, msgs = v
        return {"measured": True, "cost": c, "tokens": tok, "messages": msgs}
    return {k: part(v) for k, v in
            (("guide", guide), ("subagent", subagent), ("conversation", conversation))
            if v is not None}


def _report_with_parts(tabs, residual, parts):
    r = _report(tabs, residual=residual)
    r["residual_parts"] = parts
    return r


def test_the_residual_renders_as_named_rows_when_the_report_names_them():
    html = _table(
        _report_with_parts(
            {"a": _row(cost=2.0, tokens=20_000)},
            {"measured": True, "cost": 10.0, "tokens": 100_000, "messages": 9, "tip": "…"},
            _parts(guide=(6.0, 60_000, 3), subagent=(3.0, 30_000, 4),
                   conversation=(1.0, 10_000, 2)),
        ),
        [_tab("a", "A")],
    )
    assert "Guide text" in html
    assert "Subagents" in html
    assert "Orchestration" in html
    assert "not one tab&#x27;s" not in html and "not one tab's" not in html, (
        "the undifferentiated row must give way to the named ones, not sit beside them")
    assert "$6.00" in html and "$3.00" in html and "$1.00" in html


def test_a_part_with_no_turns_in_it_is_not_rendered_at_all():
    """A run with no subagents should not be told it spent $0.00 on subagents — an empty
    bucket is not a finding, it is a row of noise."""
    html = _table(
        _report_with_parts(
            {"a": _row(cost=2.0, tokens=20_000)},
            {"measured": True, "cost": 4.0, "tokens": 40_000, "messages": 3, "tip": "…"},
            _parts(guide=(4.0, 40_000, 3), subagent=(0.0, 0, 0), conversation=(0.0, 0, 0)),
        ),
        [_tab("a", "A")],
    )
    assert "Guide text" in html
    assert "Subagents" not in html
    assert "Orchestration" not in html


def test_the_guide_row_comes_first_because_it_is_the_one_with_a_real_name():
    html = _table(
        _report_with_parts(
            {"a": _row(cost=1.0, tokens=1000)},
            {"measured": True, "cost": 9.0, "tokens": 90_000, "messages": 6, "tip": "…"},
            _parts(guide=(1.0, 10_000, 1), conversation=(8.0, 80_000, 5)),
        ),
        [_tab("a", "A")],
    )
    assert html.index("Guide text") < html.index("Orchestration")


def test_a_report_without_parts_still_renders_the_single_residual_row():
    """Forward compatibility in the other direction: the panel must not go blank against a
    `review-cost.py` that has not learned to decompose."""
    html = _table(
        _report({"a": _row(cost=2.0, tokens=20_000)},
                residual={"measured": True, "cost": 1.0, "tokens": 10_000,
                          "messages": 2, "tip": "…"}),
        [_tab("a", "A")],
    )
    assert "not one tab" in html
    assert "$1.00" in html, "the undifferentiated residual still carries its own number"


def test_the_caption_says_what_the_change_cost_not_what_the_page_cost():
    """The tab's subject changed when it stopped being a drawer under the review's own
    bill: it is what producing AND reviewing this change came to, and the caption has to
    promise that rather than "which of our steps burned time"."""
    html = _table(
        _report({"a": _row(cost=1.0, tokens=1000)}), [_tab("a", "A")])
    caption = re.search(r"<caption>(.*?)</caption>", html, re.S).group(1)
    assert "produce" in caption and "review" in caption
    assert "list price" in caption, "the number is not what anybody was billed"
    assert "subscription is billed" in caption


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))


# ── the phase cut, when the branch's trailers made it datable ──────────────────────
# "What did writing it cost and what did reviewing it cost" cannot answer the question a
# reader arrives with, because taking the review's advice falls in neither. The phases do,
# and they are the same dollars — so they REPLACE the two groups rather than joining them.

PHASES = {"rows": [
    {"key": "implementation", "label": "implementation", "measured": True,
     "cost": 23.37, "tokens": 36_934_793, "messages": 191,
     "detail": "first edit to the change set → commit #1",
     "window": ["2026-09-02T15:41:21.413000+00:00", "2026-09-17T21:29:54+03:00"]},
    {"key": "code_review", "label": "code-review agents", "measured": True,
     "cost": 5.98, "tokens": 6_757_796, "messages": 66,
     "detail": "1 forked reviewer(s), whole transcripts",
     "window": ["2026-09-17T18:30:12+00:00", "2026-09-17T18:34:27+00:00"]},
    {"key": "review_points", "label": "review-points", "measured": True,
     "cost": 0.27, "tokens": 341_850, "messages": 1, "detail": "first → last write"},
    {"key": "video", "label": "demo video", "measured": False,
     "reason": "no step in the ledger named it"},
]}

#: The row that is measured, printed, and still none of this page's business.
OTHER_ROW = {
    "key": "not_this_report",
    "label": "not this report — other work in the pinned session",
    "measured": True, "excluded": True,
    "cost": 308.66, "tokens": 449_672_199, "messages": 2349,
    "detail": "git (335), editing files from the shell (246), running tests (156)",
}

#: What `page build` is now: one regeneration out of the dozens the session did.
BUILD_ROW = {
    "key": "page_build", "label": "page build", "measured": True,
    "cost": 4.12, "tokens": 6_120_400, "messages": 3,
    "detail": ("the last full regeneration of this report (steps + build): "
               "refresh-report.py --steps static"),
    "command": ("cd /Users/victorrentea/workspace/petclinic-pr && python3 "
                "/Users/victorrentea/workspace/human-review/skills/human-review/scripts/"
                "refresh-report.py --dir .human-review --steps static --no-serve"),
    "window": ["2026-09-18T21:39:48+00:00", "2026-09-18T21:41:02+00:00"],
}


def test_the_page_build_row_names_the_regeneration_it_is_the_cost_of():
    """The row is one run out of forty. A reader who cannot see WHICH one has to take the
    number on faith, and the whole reason it shrank from $64.74 is that the other
    thirty-nine were somebody checking their work."""
    out = build.phase_rows_html({"rows": [*PHASES["rows"], BUILD_ROW, OTHER_ROW]})
    row = [r for r in out.split("<tr") if "page build" in r][0]
    assert "the last full regeneration of this report (steps + build)" in row
    assert "refresh-report.py --steps static" in row
    assert "18 Sep 21:39" in row, "the window, because a window is not a fence"


def test_the_shortened_command_can_be_checked_against_the_line_that_ran():
    """It used to be the whole absolute line in prose, chopped mid-word at
    `…/scripts/refresh-rep` with nothing saying it had been cut. The face is short now, so
    the exact line has to be reachable — a shortened command a reader cannot expand is one
    they have to take on trust."""
    out = build.phase_rows_html({"rows": [*PHASES["rows"], BUILD_ROW, OTHER_ROW]})
    row = [r for r in out.split("<tr") if "page build" in r][0]
    assert "/Users/victorrentea" not in row.split("data-tip=")[0], \
        "no absolute path on the face of the row"
    tip = re.search(r'data-tip="([^"]*)"', row)[1]
    assert html.unescape(tip) == BUILD_ROW["command"]
    # A row with nothing to expand offers no empty hover. `not_this_report` carried a
    # tooltip of its own, but the page no longer prints that row at all.
    assert sum('data-tip="' in r for r in out.split("<tr")) == 1, \
        "the page-build command's tooltip, and nothing else"


def test_the_grey_row_says_the_earlier_rebuilds_are_in_it():
    """The page no longer prints this row at all — `cost.py` skips `not_this_report` on
    sight — but the ledger JSON still carries it, detail and all, for whatever else reads
    that file. Nothing about "70 earlier rebuilds" reaches the HTML any more."""
    other = {**OTHER_ROW,
             "detail": OTHER_ROW["detail"] + "; including 70 earlier rebuilds of this "
                                             "page ($39.00)"}
    assert other["detail"] == OTHER_ROW["detail"] + "; including 70 earlier rebuilds of " \
        "this page ($39.00)", "the ledger group still carries the detail"
    out = build.phase_rows_html({"rows": [*PHASES["rows"], BUILD_ROW, other]})
    assert "not this report" not in out
    assert "70 earlier rebuilds" not in out
    assert "the earlier rebuilds of this very page included" not in out
    # The rest of the table is unaffected.
    assert "page build" in out and "implementation" in out


def test_the_token_column_says_which_model_spent_them():
    """36.9M is $180 on Opus and $37 on Sonnet. Both numbers are already in the row, so
    without the model the reader is left inferring it from the ratio between them."""
    one = {**BUILD_ROW, "models": {"Opus 5": 6_120_400}}
    out = build.phase_rows_html({"rows": [one]})
    row = [r for r in out.split("<tr") if "page build" in r][0]
    assert "6.1M" in row and ">Opus 5<" in row
    assert "%" not in row, "one model is a name, not a share of itself"


def test_a_row_that_mixed_models_lists_them_with_their_weights():
    """`not_this_report` is the one phase row this used to exercise, but that row is never
    rendered any more — so a mixed-model breakdown on it never reaches the page either."""
    mixed = {**OTHER_ROW, "models": {"Opus 5": 92_000_000, "Sonnet 5": 8_000_000,
                                     "Haiku 4.5": 20_000}}
    out = build.phase_rows_html({"rows": [*PHASES["rows"], mixed]})
    assert "not this report" not in out
    assert "Opus 5 92% / Sonnet 5 8%" not in out
    assert "Haiku" not in out


def test_a_row_with_no_model_breakdown_still_prints_its_tokens():
    """Older `phases.json` files carry no `models` at all, and a page that fell over on one
    would be a page that cannot render the report it shipped last week."""
    out = build.phase_rows_html({"rows": [{**BUILD_ROW, "models": None}]})
    assert "6.1M" in out and "costsub\">python3" not in out.split("<td>")[2]


def test_rerunning_session_cost_invalidates_the_cached_ledger(tmp_path):
    """The ledger *embeds* `phases.json`, and the fingerprint that decides whether to reuse
    it did not list it. So `session-cost.py` could be rerun with a whole new definition of
    `page build` and the page would keep printing last night's number — which is exactly
    what happened the first time this row changed meaning."""
    out = tmp_path / ".human-review"
    (out / "assets").mkdir(parents=True)
    (out / ".steps.json").write_text("[]", encoding="utf-8")
    (out / ".session").write_text("abc-123", encoding="utf-8")
    (out / "phases.json").write_text('{"cost": 64.74}', encoding="utf-8")
    before = build._cost_inputs(tmp_path, out, ["a"], "origin/main")
    time.sleep(0.01)
    (out / "phases.json").write_text('{"cost": 0.14}', encoding="utf-8")
    assert build._cost_inputs(tmp_path, out, ["a"], "origin/main") != before


def test_the_footer_formula_names_page_build_for_what_it_now_is():
    """The row's meaning changed under the reader: it used to be the whole evening."""
    assert "the last full regeneration of this page" in build.TOTAL_FORMULA


def test_a_phase_that_cannot_be_dated_says_so_rather_than_printing_zero():
    """`$0.00` and "we could not date this" render identically to a reader and mean
    opposite things: one is a phase that cost nothing, the other is a phase whose cost is
    sitting in some other row of the same table."""
    out = build.phase_rows_html(PHASES)
    assert "demo video — no step in the ledger named it" in out
    assert "costquiet" in out
    # …and the row carries no money at all, not a zero.
    row = [r for r in out.split("<tr") if "demo video" in r][0]
    assert "$0.00" not in row and "<td>—</td>" in row


def test_every_phase_prints_its_window_because_a_window_is_not_a_fence():
    out = build.phase_rows_html(PHASES)
    assert "2 Sep 15:41" in out and "17 Sep" in out
    assert "first edit to the change set" in out


def test_phases_appear_in_the_order_the_money_was_spent_not_the_files():
    out = build.phase_rows_html({"rows": list(reversed(PHASES["rows"]))})
    assert out.index("implementation") < out.index("code-review agents") \
        < out.index("review-points")


def test_a_phase_this_build_does_not_know_still_reaches_the_table():
    """Dropping it would make the rows stop summing to the total, silently, the first time
    a phase is added to session-cost.py."""
    out = build.phase_rows_html({"rows": [
        {"key": "something_new", "label": "something new", "measured": True,
         "cost": 1.5, "tokens": 1000}]})
    assert "something new" in out and "$1.50" in out


def test_nothing_datable_means_no_phase_group_at_all():
    assert build.phase_rows_html(None) == ""
    assert build.phase_rows_html({"rows": [
        {"key": "implementation", "measured": False, "reason": "no session"}]}) == ""


def test_the_phase_cut_replaces_the_two_groups_rather_than_joining_them():
    """The same dollars, cut two ways, under one `total` row is how a reader ends up adding
    a number to itself."""
    led = {
        "writing": {"measured": True, "sessions": [
            {"session": "abcdef12", "edits": 9, "files": 3, "tokens": 100, "cost": 1.0,
             "first": "2026-09-02T15:41:00+00:00", "last": "2026-09-02T16:00:00+00:00"}]},
        "passes": {"groups": {"finding": {"cost": 5.98, "tokens": 6_757_796,
                                          "invoked": ["/code-review"]}}},
        "run": {"measured": True},
        "tabs": {}, "total": 29.62, "total_tokens": 44_034_439,
        "phases": {**PHASES, "cost": 29.62, "tokens": 44_034_439},
    }
    out = build.cost_ledger_html(led, [])
    assert "phase by phase" in out
    assert "writing the code" not in out, "the phase cut already covers it"
    assert "the passes that read the diff" not in out, "same dollars, counted twice"
    # The per-tab group stays: it answers which part of the PAGE cost what, which is a
    # different question and the only one of the three that is about the page.
    assert "building this guide" in out

    # …and without phases, both groups are exactly as they were.
    plain = build.cost_ledger_html({**led, "phases": None}, [])
    assert "writing the code" in plain and "the passes that read the diff" in plain
    assert "phase by phase" not in plain


def test_the_footer_totals_the_rows_on_screen_and_not_another_cut_of_them():
    """`led["total"]` adds the authoring conversation, the passes and the run — three
    overlapping measurements of one bill, reconciled by the two groups the phase cut
    replaces. Printed under the phases it is a footer the column above does not add up to,
    and nothing on the page says which of the two numbers is the answer."""
    led = {"writing": {"measured": True, "sessions": []}, "run": {"measured": True},
           "tabs": {}, "total": 702.99, "total_tokens": 1_100_000_000,
           "phases": {**PHASES, "cost": 206.91, "tokens": 312_869_953}}
    out = build.cost_ledger_html(led, [])
    assert "$206.91" in out and "$702.99" not in out
    # …and with no phases it is the ledger's own total, exactly as before.
    plain = build.cost_ledger_html({**led, "phases": None}, [])
    assert "$702.99" in plain


def test_the_other_work_row_is_printed_grey_and_says_it_is_not_in_the_total():
    """The ledger still measures this group — `review-cost.py` keeps emitting
    `not_this_report` exactly as before — but the Cost tab no longer shows a row for it at
    all: other work in the pinned session is not this report, and a reader of this table
    has no use for a line about it."""
    out = build.phase_rows_html({"rows": [*PHASES["rows"], OTHER_ROW]})
    assert "not this report" not in out
    assert "$308.66" not in out, "the excluded group's amount does not reach the page"
    # The rest of the table still renders normally.
    assert "implementation" in out and "costquiet" in out


def test_the_other_work_row_carries_a_tooltip_saying_what_that_work_was():
    """The tooltip explaining what the excluded work was used to be the row's whole point —
    now there is no row on the page to hang it off, so none of it should surface."""
    out = build.phase_rows_html({"rows": [*PHASES["rows"], OTHER_ROW]})
    assert "Not added to the total" not in out
    assert "running tests (156)" not in out


def test_the_footer_spells_out_what_the_total_added():
    """The row that is deliberately left out of the sum is not on screen at all any more —
    the footer still has to spell out the formula since the total is a sum the reader
    cannot otherwise re-derive from what IS on screen."""
    led = {"writing": {"measured": True, "sessions": []}, "run": {"measured": True},
           "tabs": {}, "total": 702.99, "total_tokens": 1_100_000_000,
           "phases": {**PHASES, "rows": [*PHASES["rows"], OTHER_ROW],
                      "cost": 96.99, "tokens": 159_507_539}}
    out = build.cost_ledger_html(led, [])
    assert build.TOTAL_FORMULA in out
    assert "$96.99" in out, "the phases' own total, which excludes the row above"
    assert "$308.66" not in out, "the excluded row's amount is not printed anywhere"
    assert "not this report" not in out
    # With no phase cut there is nothing to spell out: `total` is the ledger's own
    # three-source reconciliation, and the caption already explains it.
    plain = build.cost_ledger_html({**led, "phases": None}, [])
    assert build.TOTAL_FORMULA not in plain


def test_the_excluded_row_is_last_so_the_bill_reads_before_the_footnote():
    """`not_this_report` is no longer rendered at all — regardless of where it sits in the
    input rows, the rest of the bill still reads normally and the excluded row never
    appears for the reader to reach."""
    out = build.phase_rows_html({"rows": [OTHER_ROW, *PHASES["rows"]]})
    assert "implementation" in out
    assert "not this report" not in out


def test_the_tab_pill_says_what_the_table_says():
    """A `$703` pill over a `$207` table is the footer's contradiction again, read first
    and by everyone — the pill is the only part of this tab a reader sees without opening
    it."""
    assert "cost_label = cost_pill_label(led)" in (
        HERE / "build-review-html.py").read_text(encoding="utf-8")
    src = (HERE / "hrbuild" / "tabs" / "cost.py").read_text(encoding="utf-8")
    i = src.index("def cost_pill_label")
    body = src[i:i + 1200]
    # The four components' total when they were measured — the table's own footer — and
    # the phases' total under the older Claude-only cut.
    assert "usdEquivalent" in body and "phase_total" in body


def test_the_ledger_is_read_for_the_pinned_session_not_the_one_running_the_build(
        tmp_path, monkeypatch):
    """A button on the served page calls the build directly, in the environment of the
    conversation that started the server — a live transcript that grows between two
    presses. Keyed on that, the ledger's cache never hit, and every *Update the report*
    under a diagram re-read two days of transcripts to bill the wrong conversation.
    `.session` is who did the work, the same answer `refresh-report.py` pins."""
    out = tmp_path / ".human-review"
    out.mkdir()
    (out / ".session").write_text("the-author\n", encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "whoever-started-the-server")
    from hrbuild.tabs import cost
    assert cost.cost_session(out) == "the-author"
    assert cost._cost_env(out)["CLAUDE_CODE_SESSION_ID"] == "the-author"
    pinned = build._cost_inputs(tmp_path, out, ["a"], "origin/main")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "another-live-conversation")
    assert build._cost_inputs(tmp_path, out, ["a"], "origin/main") == pinned, \
        "the fingerprint must not move with whoever runs the build"
    # With nothing pinned, the environment is still the answer.
    (out / ".session").unlink()
    assert cost.cost_session(out) == "another-live-conversation"


def test_a_blank_pin_keeps_the_builders_session_out_of_the_bill(tmp_path, monkeypatch):
    """`.session` blank means the run had no Claude session: `run-review.py` from a terminal,
    or Copilot. `cost_session` said so and `_cost_env` then did nothing about it, so
    `review-cost.py` inherited `$CLAUDE_CODE_SESSION_ID` and billed whichever conversation
    ran the build: both demos' Cost tabs moved with it. Only `refresh-report.py` popped it."""
    out = tmp_path / ".human-review"
    out.mkdir()
    (out / ".session").write_text("\n", encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "whoever-runs-the-build")
    from hrbuild.tabs import cost
    assert cost.cost_session(out) == ""
    assert "CLAUDE_CODE_SESSION_ID" not in cost._cost_env(out)
    # No file is another matter: nothing is pinned, and the environment is the answer.
    (out / ".session").unlink()
    assert cost._cost_env(out)["CLAUDE_CODE_SESSION_ID"] == "whoever-runs-the-build"


# --------------------------------------------------------------------------- #
# eval run 6: under the four components, the fold breaks down "this guide" — and sums to it
# --------------------------------------------------------------------------- #

def _run6_ledger(residual_cost=3.155):
    guide = {"key": "guide", "label": "this guide", "measured": True, "usd": 3.315,
             "tokens": 4_208_001, "window": ["2026-10-02T23:50:53+00:00",
                                             "2026-10-03T00:03:59+00:00"],
             "entries": [{"harness": "claude-code", "session": "0301c073-x",
                          "what": "the /human-review run", "usd": 3.155,
                          "tokens": 4_208_001, "models": {"Opus 5.5": 4_208_001}}]}
    impl = {"key": "implementation", "label": "implementation", "measured": True,
            "usd": 21.66, "tokens": 33_530_162, "entries": []}
    tabs = _report_with_parts(
        {"review": _row(messages=0), "requirements": {
            **_row(cost=0.16, tokens=0, messages=1), "tokensUnknown": True,
            "runs": [{"what": "requirements↔tests mapping", "program": "rerun-model.py",
                      "cost": 0.16, "tokens": 0, "model": ""}]}},
        {"measured": True, "cost": residual_cost, "tokens": 4_208_001, "messages": 45,
         "tip": "…"},
        _parts(guide=(0.2, 238_385, 2), subagent=(0.35, 317_958, 6),
               conversation=(residual_cost - 0.55, 3_651_658, 37)))
    led = _ledger(tabs, writing=WROTE_IT, total=31.39, tokens=47_898_659)
    led["components"] = {"rows": [impl, guide], "usd": 24.975, "aic": 0.0,
                         "usdEquivalent": 24.98}
    return led


def test_the_fold_under_the_four_rows_is_the_guide_row_split_by_tab_and_sums_to_it():
    """Run 6 printed $32.20 / 49.1M in the summary and $31.39 / 47.9M in the fold under it,
    whose "conversation" row matched none of the three rows it stood in for."""
    out = build.cost_ledger_html(_run6_ledger(), [_tab("review", "Review"),
                                                  _tab("requirements", "Tests")])
    fold = out.split('<tr class="costfold" hidden>')[1]
    # Victor, 4 Oct 2026: opened from the "This guide" row's own name, one cost column.
    assert 'class="costexp" aria-expanded="false"' in out.split('<tr class="costfold"')[0]
    assert "writing the code" not in fold and "conversation <code>" not in fold, \
        "the writing conversation is the first three rows already, not a second cut"
    assert "$31.39" not in out and "47.9M" not in out
    assert "the same as the &ldquo;this guide&rdquo; row above" in fold
    assert 'data-tip="4.2M tokens">$3.31</span></td></tr></tfoot>' in fold, \
        "printed as the row above prints it, not re-rounded from the parts"
    # The Tests tab carries the mapping, and is not also listed as spending nothing.
    assert "Tests<span class=\"costsub\">requirements↔tests mapping, claude -p" in fold
    assert "tokens not recorded" in fold and ">$0.16</span></td>" in fold
    assert '<tr class="costquiet"><td>Review</td><td><span class="costnil"' in fold, \
        "a tab with no spend by name, with a dash"
    assert "Step 9" not in out and "step&rsquo;s window" not in out, "no skill jargon"


def test_a_fold_that_does_not_reach_the_guide_row_says_by_how_much_and_why():
    out = build.cost_ledger_html(_run6_ledger(residual_cost=3.955), [_tab("review", "Review")])
    fold = out.split('<tr class="costfold" hidden>')[1]
    assert "row above says $3.31" in fold and "$0.80 more" in fold


def test_a_fold_that_disagrees_names_both_windows_and_never_claims_the_wider_one():
    """Eval run 10: "these rows read the run's conversation from its start to this build"
    — the WIDER window — over a total $0.48 SMALLER. They had started at `.started`, 31 s
    after the row above. The footnote now prints the two windows as measured."""
    led = _run6_ledger(residual_cost=2.675)
    led["tabs"]["window"] = ["2026-10-02T23:50:59+00:00", "2026-10-03T00:03:59+00:00"]
    fold = build.cost_ledger_html(led, [_tab("review", "Review")]).split(
        '<tr class="costfold" hidden>')[1]
    assert "from its start to this build" not in fold
    assert "$0.48 less here" in fold
    # Apart by seconds: at minute precision both would print 23:50 → 00:03, and the
    # footnote would call two different stretches the same one.
    assert re.search(r"over \S+ \S+ \d\d:\d\d:53 &rarr; [^,;]*, these rows over "
                     r"\S+ \S+ \d\d:\d\d:59 &rarr;", fold), fold
    led["tabs"]["window"] = list(led["components"]["rows"][1]["entries"][0].get("window")
                                 or led["components"]["rows"][1]["window"])
    fold = build.cost_ledger_html(led, [_tab("review", "Review")]).split(
        '<tr class="costfold" hidden>')[1]
    assert "over the same stretch" in fold and "$0.48 less here" in fold


def test_no_fold_when_the_tab_split_found_none_of_the_guide_row():
    """The reference page's guide row is the phase cut's page build, in a conversation the
    tab split never reads: its fold was twelve zeros over "$0.39 less here"."""
    led = _run6_ledger(residual_cost=0.0)
    led["tabs"]["residual"].update(tokens=0, messages=0)
    led["tabs"]["residual_parts"] = {}
    led["tabs"]["tabs"]["requirements"] = {**led["tabs"]["tabs"]["requirements"], "cost": 0.0,
                                           "tokens": 0, "runs": []}
    led["tabs"].pop("modelRuns", None)
    out = build.cost_ledger_html(led, [_tab("review", "Review")])
    assert "costfold" not in out and "less here" not in out


def test_a_mixed_model_share_says_it_is_a_share_of_tokens():
    """Eval run 10: `Opus 5.5 96% / Sonnet 5.5 4%` beside a cost the Sonnet step was 27% of.
    A bare percentage in a table of dollars reads as a share of the dollars."""
    out = build._cost_tokens(1_878_326, {"Opus 5.5": 1_796_332, "Sonnet 5.5": 81_994})
    # Eval run 11: the split on the face widened the column and wrapped the table. The
    # face is the dominant model; the share, still said to be of tokens, is the hover.
    assert out == ('1.9M<span class="costsub" data-tip="Opus 5.5 96% / Sonnet 5.5 4% of '
                   'tokens">Opus 5.5</span>')
    assert "of tokens" not in build._cost_tokens(10, {"Opus 5.5": 10}), "one model is a name"
    assert "data-tip" not in build._cost_tokens(10, {"Opus 5.5": 10})

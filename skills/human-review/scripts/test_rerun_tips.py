"""What the re-run buttons say, and where their cost is said (Victor, 4 Dec 2026).

A button's bubble says what a click does: no "costs money: …" up front, no price, no model.
A paid button's last cost is printed beside it, always visible, and the figure's own bubble
names the model it ran on, off the ledger. With no run yet the figure is the estimate and
says so. A free button's bubble ends on "(scripted, free…)". Nothing names a model in the
markup or the script: the ledger and the program's own setting do.
"""
from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ASSETS = HERE / "hrbuild" / "assets"

from hrbuild.shared import actions, commands  # noqa: E402
from hrbuild.tabs import tests as tests_tab  # noqa: E402

MODEL_NAMES = re.compile(r"sonnet|opus|haiku|fable", re.I)


def _load(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_") + "_tips",
                                                  HERE / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def srv():
    return _load("serve-review")


@pytest.fixture(autouse=True)
def _no_prices():
    actions.PRICES.clear()
    yield
    actions.PRICES.clear()


def _ledger(review: Path, name: str, *runs) -> None:
    review.mkdir(parents=True, exist_ok=True)
    (review / name).write_text(json.dumps({"version": 1, "runs": list(runs)}), encoding="utf-8")


RUN = {"when": "2026-12-02T21:30:27+00:00", "model": "sonnet", "cost": 0.1902509,
       "models": {"claude-sonnet-5-5": 38679}}


# --- the figure and its bubble ---------------------------------------------------------

def test_a_run_in_the_ledger_is_the_last_cost_and_the_ledgers_model(srv, tmp_path):
    _ledger(tmp_path, ".model-runs.json", dict(RUN, cost=0.42), RUN)
    price = srv.price_estimate(tmp_path, will="sonnet")
    assert actions.cost_text(price) == ("$0.19", "Last run on Sonnet 5.5", False)


def test_no_run_is_the_estimate_said_as_an_estimate(srv, tmp_path):
    price = srv.price_estimate(tmp_path, ".mutagent-runs.json", "~$0.10–$0.50", will="sonnet")
    figure, tip, est = actions.cost_text(price)
    assert est and figure == "~$0.10–$0.50"
    assert tip == "Estimate: not run on this page yet. Runs on Sonnet"
    assert "last run" not in tip.lower()


def test_a_changed_setting_names_both_models(srv, tmp_path):
    """The last run was Sonnet; `mappingModel` now says haiku. The figure is still the last
    run's, on the model it really ran on, and the bubble says what the next one runs on."""
    _ledger(tmp_path, ".model-runs.json", RUN)
    price = srv.price_estimate(tmp_path, will="haiku")
    assert price["model"] == "Haiku" and price["lastModel"] == "Sonnet 5.5"
    assert actions.cost_text(price) == (
        "$0.19", "Last run on Sonnet 5.5. The next one runs on Haiku", False)


def test_the_model_a_press_will_use_is_asked_of_its_program(srv, tmp_path, monkeypatch):
    monkeypatch.delenv("HUMAN_REVIEW_MAPPING_MODEL", raising=False)
    assert srv.rerun_model("model", tmp_path) == _load("rerun-model").MAPPING_MODEL_DEFAULT
    (tmp_path / "human-review.json").write_text('{"mappingModel": "haiku"}', encoding="utf-8")
    assert srv.rerun_model("model", tmp_path) == "haiku"
    assert srv.rerun_model("review", tmp_path) == _load("rerun-review").MODEL
    assert srv.rerun_model("mutagent", tmp_path) == _load("mutagent").MODEL
    assert srv.rerun_model("film", tmp_path) == _load("rerun-model").MODEL
    assert srv.rerun_model("nothing", tmp_path) == ""


def test_every_priced_kind_has_a_ledger(srv):
    assert set(actions.PRICED) == set(srv.PRICED_RUNS)


# --- printed at build time, beside the button -------------------------------------------

def test_the_build_prints_the_last_cost_beside_each_paid_button(tmp_path):
    review = tmp_path / ".human-review"
    _ledger(review, ".model-runs.json", RUN)
    _ledger(review, ".film-runs.json", dict(RUN, cost=0.2527754))
    actions.load_prices(tmp_path, review, HERE)
    chip = commands.rerun_ai_chip()
    assert re.search(r'</button><span class="rr-cost" data-price="model" data-mark="[^"]+" '
                     r'data-tip="Last run on Sonnet 5\.5">\$0\.19</span>$', chip), chip
    film = commands.tab_rerun_html("behaviour", "Demo", {
        "steps": ["video"], "ai": True, "aiTip": actions.TAB_AI["behaviour"][1],
        "aiConfirm": "x", "priced": True, "price": "film"})
    assert 'data-tip="Last run on Sonnet 5.5">$0.25</span>' in film
    # Never run here: the estimate, marked as one, and no "last run".
    mut = tests_tab.mutagent_buttons({"tab": "requirements", "run": None})
    assert re.search(r'<span class="rr-cost rr-est" data-price="mutagent"[^>]*'
                     r'data-tip="Estimate: not run on this page yet\. Runs on \w+">'
                     r'~\$0\.10–\$0\.50</span>', mut), mut


def test_without_ledgers_read_no_figure_is_invented():
    assert actions.cost_html("model") == ""
    assert commands.rerun_ai_chip() == commands.RERUN_AI_CHIP


def test_a_static_copy_keeps_a_real_cost_and_drops_an_estimate():
    css = (ASSETS / "css" / "commands.css").read_text(encoding="utf-8")
    assert "button.chip-rerun[hidden] + .rr-cost.rr-est { display:none; }" in css
    assert "> .rr-cost:not(.rr-est)" in css          # the group stays for a real figure


# --- the bubbles ---------------------------------------------------------------------

def _all_buttons() -> str:
    tabs = "".join(
        commands.tab_rerun_html(tab, tab, {
            "steps": ["x"], "tip": actions.TAB_TIPS.get(tab, ""),
            **({"ai": True, "aiTip": actions.TAB_AI[tab][1], "aiConfirm": actions.TAB_AI[tab][2],
                "priced": actions.TAB_AI[tab][0] in actions.PRICED,
                "price": actions.TAB_AI[tab][0]} if tab in actions.TAB_AI else {})})
        for tab in ("review", "requirements", "behaviour", "sequence", "dsaudit", "city", "api"))
    run_tests = tests_tab.run_tests_button({"steps": ["tests"], "tip": _default_run_tests_tip()})
    return (commands.RERUN_CHIP + commands.RERUN_AI_CHIP + tabs + run_tests
            + tests_tab.mutagent_buttons({"tab": "requirements", "run": "x"}))


def _default_run_tests_tip() -> str:
    import inspect
    return inspect.signature(tests_tab.declare_run_tests_rerun).parameters["tip"].default


def _buttons(markup: str):
    return re.findall(r"<button\b[^>]*>", markup)


def test_no_button_names_a_price_or_a_model_or_leads_with_money():
    buttons = _buttons(_all_buttons())
    assert len(buttons) >= 14
    for b in buttons:
        tip = re.search(r'data-tip="([^"]*)"', b).group(1)
        said = tip + " " + re.search(r'aria-label="([^"]*)"', b).group(1)
        assert "$" not in said and "costs money" not in said, b
        assert not MODEL_NAMES.search(said), b
        assert "data-tip-fmt" not in b and " title=" not in b, b
        assert tip[0].isupper() and len(tip) <= 110, tip


def test_a_free_button_says_scripted_and_free_after_what_it_does():
    for b in _buttons(_all_buttons()):
        tip = re.search(r'data-tip="([^"]*)"', b).group(1)
        if "chip-rerun-ai" in b:
            assert "free" not in tip, b
            assert re.search(r'aria-label="([^"]*)"', b).group(1) == tip, b
            assert "data-price=" in b, b
        elif tip == "Apply mutation diffs and check some tests fail":
            pass    # the 🧪's words are Victor's own, verbatim (4 Dec 2026)
        else:
            assert re.search(r"^\S.+ \(scripted, free(; takes minutes(, needs the app "
                             r"running)?)?\)$", tip), tip


def test_the_paid_bubbles_say_what_a_click_really_runs():
    # `rerun-model.py` + a rebuild: the pairing, and no suite.
    assert actions.MODEL_TIP == "Redoes the requirements↔tests mapping with AI. Runs no tests."
    assert actions.TAB_AI["requirements"][1] == actions.MODEL_TIP
    assert f'data-tip="{actions.MODEL_TIP}"' in commands.RERUN_AI_CHIP
    # `mutagent.py generate` writes the mutants; running them is the 🧪.
    assert tests_tab.MUTAGENT_GEN_TIP == "Rerun MutAgent: regenerate mutation diffs"


def test_the_script_and_the_dialog_name_no_model():
    js = (ASSETS / "rerun.js").read_text(encoding="utf-8")
    code = "\n".join(line.split("//")[0] for line in js.splitlines())
    assert not MODEL_NAMES.search(code)
    assert "data-tip-fmt" not in code and "{price}" not in code
    assert not MODEL_NAMES.search(commands.RERUN_AI_CONFIRM)
    assert not MODEL_NAMES.search(tests_tab.MUTAGENT_CONFIRM)
    for _kind, tip, confirm in actions.TAB_AI.values():
        assert not MODEL_NAMES.search(tip + confirm) and "$" not in tip + confirm
    # The served page writes the figure in the build's own words.
    for words in ("Last run on ", "Estimate: not run on this page yet", ". Runs on ",
                  ". The next one runs on "):
        assert words in js, words

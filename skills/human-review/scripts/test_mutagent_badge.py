"""Mutation Testing on the built Tests tab: the accordion of the left column and its links."""
import importlib.util
import json
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("build_review_html", HERE / "build-review-html.py")
B = importlib.util.module_from_spec(spec)
spec.loader.exec_module(B)

import test_reqmap_layout as L  # noqa: E402 - the matrix fixture and its page

S1, S2 = "The visit should name its vet.", "A visit with no vet says none."


def _mutants(out, verdicts=("survived", "killed", "killed")):
    """Three mutants: the first two aimed at sentence s1, the third at s2."""
    d = out / B.MUTAGENT_DIR
    d.mkdir(parents=True)
    muts, res = [], {}
    for i, verdict in enumerate(verdicts, 1):
        mid = f"0{i}-x"
        (d / f"{mid}.patch").write_text(
            "diff --git a/S.java b/S.java\n--- a/S.java\n+++ b/S.java\n@@ -1,1 +1,1 @@\n"
            f"-asc{i}\n+desc{i}\n")
        muts.append({"id": mid, "title": f"mutant {i}", "file": "S.java", "patch": f"{mid}.patch",
                     "rationale": f"reason {i}", "expect": ["T.java:10"],
                     "sentence": {"id": "s1" if i < 3 else "s2", "text": S1 if i < 3 else S2}})
        res[mid] = {"verdict": verdict, "tests": {"T.java:10": "pass" if verdict == "survived" else "fail"}}
    (d / "mutants.json").write_text(json.dumps(
        {"head": "h", "tests": {"T.java:10": {"label": "T#sorts"}}, "mutants": muts}))
    (d / "results.json").write_text(json.dumps({"mutantsHead": "h", "mutants": res}))


FRAG = L.FRAGMENT.replace(
    "<p>The visit should name its vet.</p>",
    f'<p><span class="rm-f" data-s="s1" role="button" tabindex="0">{S1}</span></p>'
    f'<p><span class="rm-f" data-s="s2" role="button" tabindex="0">{S2}</span></p>')

_STATE = """() => { const vis = s => { const e = document.querySelector(s);
    return !!e && e.getClientRects().length > 0; };
  const y = s => { const b = document.querySelector(s).getBoundingClientRect(); return [b.top, b.bottom]; };
  return {open: document.querySelector('.reqmap').dataset.rmOpen || 'req',
          issue: vis('.rm-issue'), legend: vis('.rm-legend'), body: vis('.rm-mutbody'),
          bar: document.querySelector('.rm-muth').getAttribute('aria-expanded'),
          req: document.querySelector('.rm-ticket .rm-acc').getAttribute('aria-expanded'),
          head: y('.rm-ticket > .rm-tkhead'), barY: y('.rm-muth'), ih: innerHeight, col: y('.rm-text'),
          q: new URLSearchParams(location.search).get('rm'),
          wide: document.documentElement.scrollWidth}; }"""


def _page(p, tmp_path, width, height, query=""):
    try:
        browser = p.chromium.launch()
    except Exception as e:
        pytest.skip(f"chromium unavailable: {e}")
    page = browser.new_page(viewport={"width": width, "height": height})
    page.errors = []
    page.on("pageerror", lambda e: page.errors.append(str(e)))
    page.goto(L._choice_page(tmp_path, frag=FRAG).as_uri() + query)
    return browser, page


def test_the_section_closes_the_left_column_and_the_legend_is_in_the_ticket_frame(tmp_path):
    out = L.T.reqmap_layout(L.FRAGMENT, L.SPEC, tmp_path)
    text = out[out.index('class="rm-text"'):out.index('class="rm-side"')]
    assert text.index('class="rm-legend"') < text.index('<section class="rm-mut" data-state="none"')
    assert 'id="rm-mutagent"' not in out, "the rows\' marks are gone"
    _mutants(tmp_path)
    out = L.T.reqmap_layout(L.FRAGMENT, L.SPEC, tmp_path)
    assert 'data-state="survived"' in out and "1 of 3 not caught" in out


@pytest.mark.parametrize("size", [(1400, 900), (1190, 770), (390, 800)])
def test_the_left_column_is_an_accordion_of_two_one_open_at_a_time(size, tmp_path):
    """Victor, 4 Dec 2026: so that the requirements and Mutation Testing both fit, exactly
    one is open. Requirements first, Mutation Testing a bar docked at the column's foot;
    a click on the bar opens it and folds the requirements (and their key) to their header
    row, a click on that header turns it back. Both headers are on screen in either
    state, the keys work, and the choice rides in the address as `?rm=mut`."""
    sync = pytest.importorskip("playwright.sync_api")
    _mutants(tmp_path)
    width, height = size
    wide = width > 900
    with sync.sync_playwright() as p:
        browser, page = _page(p, tmp_path, width, height)
        try:
            s = page.evaluate(_STATE)
            assert (s["open"], s["issue"], s["legend"], s["body"], s["bar"], s["req"], s["q"]) == \
                ("req", True, True, False, "false", "true", None)
            if wide:
                assert s["head"][0] >= 0 and s["barY"][1] <= s["ih"], f"a header is off screen: {s}"
                assert abs(s["col"][1] - s["barY"][1]) < 3, f"the bar is not docked at the column's foot: {s}"
            page.locator(".rm-muth").scroll_into_view_if_needed()
            assert page.evaluate("getComputedStyle(document.querySelector('.rm-muth')).cursor") == "pointer"
            page.click(".rm-muth")
            s = page.evaluate(_STATE)
            assert (s["open"], s["issue"], s["legend"], s["body"], s["bar"], s["req"], s["q"]) == \
                ("mut", False, False, True, "true", "false", "mut")
            if wide:
                assert s["head"][0] >= 0 and s["barY"][1] <= s["ih"]
                assert s["barY"][0] - s["head"][1] < 30, f"it did not open up to the header: {s}"
            assert page.locator('.rm-mutm[data-how=survived]').is_visible()
            # The requirements' header turns it back; its own switch keeps its click.
            page.click(".rm-ticket > .rm-tkhead .rm-ptitle")
            assert page.evaluate(_STATE)["open"] == "req" and page.evaluate(_STATE)["q"] is None
            page.click(".rm-ticket .rm-semcov input")
            assert page.evaluate(_STATE)["open"] == "req"
            # The keys: the bar is a button, and so is the requirements' caret.
            page.focus(".rm-muth")
            page.keyboard.press("Enter")
            assert page.evaluate(_STATE)["open"] == "mut"
            page.focus(".rm-ticket .rm-acc")
            page.keyboard.press(" ")
            s = page.evaluate(_STATE)
            assert s["open"] == "req" and s["wide"] <= width and not page.errors, (s, page.errors)
        finally:
            browser.close()
        # Reloaded with the choice in the address: Mutation Testing is the open one.
        browser, page = _page(p, tmp_path, width, height, "?rm=mut")
        try:
            s = page.evaluate(_STATE)
            assert (s["open"], s["body"], s["issue"], s["bar"]) == ("mut", True, False, "true")
        finally:
            browser.close()


def test_a_state_with_nothing_to_list_still_docks_its_bar_and_opens_on_a_sentence(tmp_path):
    sync = pytest.importorskip("playwright.sync_api")
    with sync.sync_playwright() as p:
        browser, page = _page(p, tmp_path, 1400, 900)
        try:
            assert page.locator(".rm-mutstate").inner_text() == "not run yet"
            assert page.get_attribute(".rm-muth", "data-tip") == "MutAgent has not run on this branch"
            page.click(".rm-muth")
            assert page.locator(".rm-mutnone").is_visible()
            assert "🧬 button over this tab" in page.locator(".rm-mutnone").inner_text()
        finally:
            browser.close()


def test_the_sentences_mark_opens_mutation_testing_on_its_mutants_and_the_chip_leads_back(tmp_path):
    """Victor, 4 Dec 2026: "make the click on that DNA in the requirements work". The 🧬
    after a sentence is a button: Mutation Testing opens on the mutants aimed at that
    sentence, the first uncaught one opened and flashed; a sentence whose mutants were all
    caught leads into the caught group, opened. The sentence named in a mutant's entry
    leads back: the requirements open on that sentence, picked and flashed."""
    sync = pytest.importorskip("playwright.sync_api")
    _mutants(tmp_path)
    with sync.sync_playwright() as p:
        browser, page = _page(p, tmp_path, 1400, 900)
        try:
            page.evaluate("window.__picked = []; document.querySelectorAll('.rm-f').forEach(f => "
                          "f.addEventListener('click', () => window.__picked.push(f.dataset.s)))")
            marks = page.evaluate("""() => [...document.querySelectorAll('.rm-fmg')].map(b =>
              [b.tagName, b.dataset.s, b.dataset.how, b.dataset.tip, getComputedStyle(b).cursor,
               b.previousElementSibling.dataset.s])""")
            assert marks == [["BUTTON", "s1", "survived", "1 mutant not caught: show it", "pointer", "s1"],
                             ["BUTTON", "s2", "killed", "1 mutant caught: show it", "pointer", "s2"]]
            assert page.locator(".rm-list .rm-mg, .rm-list .rm-chmg").count() == 0

            page.click('.rm-fmg[data-s="s1"]')
            assert page.evaluate(_STATE)["open"] == "mut" and page.evaluate("window.__picked") == []
            first = page.locator('.rm-mutm[data-how=survived]')
            assert first.is_visible() and first.evaluate("e => e.open && e.classList.contains('rm-flash')")
            assert first.locator(".mg-diff").is_visible()

            # Back, by the sentence the entry names.
            first.locator(".rm-mutreq").click()
            s = page.evaluate(_STATE)
            assert s["open"] == "req" and page.evaluate("window.__picked") == ["s1"]
            assert page.locator('.rm-f[data-s="s1"]').is_visible()
            assert page.evaluate("document.querySelector('.rm-f[data-s=s1]').classList.contains('rm-flash')")

            # A sentence whose mutants were all caught: by keyboard, into the caught group.
            page.focus('.rm-fmg[data-s="s2"]')
            page.keyboard.press("Enter")
            assert page.evaluate(_STATE)["open"] == "mut"
            third = page.locator('.rm-mutk .rm-mutm[data-how=killed]').nth(1)
            assert page.evaluate("document.querySelector('.rm-mutk').open") and third.is_visible()
            assert third.evaluate("e => e.open && e.classList.contains('rm-flash')")
            assert "caught by:" in third.inner_text() and third.locator(".mg-diff tr.add").is_visible()
            assert not page.errors, page.errors
        finally:
            browser.close()

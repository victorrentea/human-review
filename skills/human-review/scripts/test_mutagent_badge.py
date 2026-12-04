"""Planted bugs on the built Tests tab: the section sits in the left column, under the key."""
import importlib.util
import json
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("build_review_html", HERE / "build-review-html.py")
B = importlib.util.module_from_spec(spec)
spec.loader.exec_module(B)

import test_reqmap_layout as L  # noqa: E402 - the matrix fixture and its page


def _planted(out, verdict="survived"):
    d = out / B.MUTAGENT_DIR
    d.mkdir(parents=True)
    (d / "01-x.patch").write_text(
        "diff --git a/S.java b/S.java\n--- a/S.java\n+++ b/S.java\n@@ -1,1 +1,1 @@\n-asc\n+desc\n")
    (d / "mutants.json").write_text(json.dumps({"head": "h", "tests": {"T.java:10": {"label": "T#sorts"}},
        "mutants": [{"id": "01-x", "title": "sort reversed", "file": "S.java", "patch": "01-x.patch",
                     "rationale": "must sort ascending", "expect": ["T.java:10"],
                     "sentence": {"id": "s1", "text": "The visit should name its vet."}}]}))
    (d / "results.json").write_text(json.dumps({"mutantsHead": "h", "mutants": {
        "01-x": {"verdict": verdict, "tests": {"T.java:10": "pass" if verdict == "survived" else "fail"}}}}))


def test_the_section_closes_the_left_column_under_the_legend(tmp_path):
    out = L.T.reqmap_layout(L.FRAGMENT, L.SPEC, tmp_path)
    text = out[out.index('class="rm-text"'):out.index('class="rm-side"')]
    assert text.index('class="rm-legend"') < text.index('<section class="rm-mut" data-state="none"')
    assert 'id="rm-mutagent"' not in out, "the rows\' marks are gone"
    _planted(tmp_path)
    out = L.T.reqmap_layout(L.FRAGMENT, L.SPEC, tmp_path)
    assert 'data-state="survived"' in out and "1 of 1 not caught" in out


@pytest.mark.parametrize("width", [1400, 390])
def test_an_entry_picks_the_sentence_it_breaks_and_the_sentence_wears_the_mark(width, tmp_path):
    """An uncovered requirement and a surviving bug tell one story: the entry names the
    sentence, pointing at the name rings it, a click picks it, and the sentence wears a
    small 🧬. On a phone the section is whole and the page does not scroll sideways."""
    sync = pytest.importorskip("playwright.sync_api")
    _planted(tmp_path)
    frag = L.FRAGMENT.replace("<p>The visit should name its vet.</p>",
                              '<p><span class="rm-f" data-s="s1" role="button" tabindex="0">'
                              "The visit should name its vet.</span></p>")
    page_file = L._choice_page(tmp_path, frag=frag)
    with sync.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as e:
            pytest.skip(f"chromium unavailable: {e}")
        try:
            page = browser.new_page(viewport={"width": width, "height": 800})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(page_file.as_uri())
            page.evaluate("window.__picked = 0; document.querySelector('.rm-f').addEventListener("
                          "'click', () => window.__picked++)")
            assert page.locator(".rm-list .rm-mg, .rm-list .rm-chmg").count() == 0
            assert page.locator(".rm-f + .rm-fmg").count() == 1
            assert "went unnoticed" in page.get_attribute(".rm-fmg", "data-tip")
            assert page.locator(".rm-mut .rm-mutstate").inner_text() == "1 of 1 not caught"
            page.locator(".rm-mutreq").scroll_into_view_if_needed()
            page.hover(".rm-mutreq")
            assert page.get_attribute(".rm-f", "data-mutlit") == "yes"
            page.click(".rm-mutreq")
            assert page.evaluate("window.__picked") == 1
            box = page.evaluate("""() => { const b = document.querySelector('.rm-mut').getBoundingClientRect();
              const l = document.querySelector('.rm-legend').getBoundingClientRect();
              return {left: b.left, right: b.right, top: b.top, legend: l.bottom,
                      wide: document.documentElement.scrollWidth}; }""")
            assert box["top"] >= box["legend"] - 1 and box["left"] >= 0 and box["right"] <= width
            assert box["wide"] <= width and not errors, (box, errors)
        finally:
            browser.close()

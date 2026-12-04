#!/usr/bin/env python3
"""← Back and Forward restore the view the address describes.

Victor, 4 Dec 2026: after ← Back the address said `#requirements` and the page kept
showing the API tab. Nothing on the page listened to `popstate`, so a step through the
history changed the address and nothing else. Measured here in headless Chromium against
the real tabs.js and the Call graphs tab's real row script (`?cx=`), around two plain
panels:

* a click on another tab is one history entry, a click on the open tab is none;
* Back / Forward select the tab the hash names, open exactly the rows `?cx=` names, put the
  reader back at the offset they left, and write no entry of their own while doing it.

Run with:  python3 -m pytest test_tab_history.py
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
TABS_JS = (HERE / "hrbuild" / "assets" / "tabs.js").read_text(encoding="utf-8")
_spec = importlib.util.spec_from_file_location("ecd", HERE / "endpoint-complexity-delta.py")
ecd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ecd)

_FILL = "<p style='height:40px'>a line of the review</p>" * 200
PAGE = f"""<!doctype html><html><head><meta charset="utf-8"></head><body>
<nav class="tabstrip" role="tablist" style="position:sticky;top:0;background:#fff">
<button class="tab" role="tab" aria-controls="review">Review</button>
<button class="tab" role="tab" aria-controls="complexity">Call graphs</button>
<button class="tab" role="tab" aria-controls="api">API</button></nav>
<section class="panel" id="review">{_FILL}</section>
<section class="panel" id="complexity">
<details class="cx-row" data-cx="GET /api/a"><summary class="cx-head">a</summary>A</details>
<details class="cx-row" data-cx="GET /api/b"><summary class="cx-head">b</summary>B</details>
{ecd.TOGGLE_JS}</section>
<section class="panel" id="api"><p>short</p></section>
<script>{TABS_JS}</script></body></html>"""


@pytest.fixture()
def page(tmp_path):
    sync = pytest.importorskip("playwright.sync_api")
    page_file = tmp_path / "page.html"
    page_file.write_text(PAGE, encoding="utf-8")
    with sync.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as e:  # no browser downloaded for this interpreter
            pytest.skip(f"chromium unavailable: {e}")
        pg = browser.new_page(viewport={"width": 1200, "height": 700})
        pg.goto(page_file.as_uri() + "#api")
        pg.wait_for_timeout(100)
        yield pg
        browser.close()


def _tab(page):
    return page.evaluate("""() => {
      const t = [...document.querySelectorAll('button.tab')]
        .filter(b => b.getAttribute('aria-selected') === 'true')[0];
      const shown = [...document.querySelectorAll('.panel')].filter(p => !p.hidden).map(p => p.id);
      return [t && t.getAttribute('aria-controls'), shown.join(','), location.hash];
    }""")


def _click(page, tab):
    page.click(f"button.tab[aria-controls={tab}]")
    page.wait_for_timeout(60)


def _step(page, back=True):
    (page.go_back if back else page.go_forward)()
    page.wait_for_timeout(120)


def _open_rows(page):
    return page.evaluate("[...document.querySelectorAll('details.cx-row')].filter(r => r.open)"
                         ".map(r => r.dataset.cx)")


def test_back_and_forward_select_the_tab_the_hash_names(page):
    assert _tab(page) == ["api", "api", "#api"]
    start = page.evaluate("history.length")
    _click(page, "review")
    assert _tab(page) == ["review", "review", "#review"]
    assert page.evaluate("history.length") == start + 1, "a tab click is one entry"
    _click(page, "review")
    assert page.evaluate("history.length") == start + 1, "the open tab is not a new entry"
    _step(page)
    assert _tab(page) == ["api", "api", "#api"]
    _step(page, back=False)
    assert _tab(page) == ["review", "review", "#review"]
    assert page.evaluate("history.length") == start + 1, "restoring writes no entry"


def test_back_puts_the_reader_where_they_left_the_tab(page):
    _click(page, "review")
    page.evaluate("window.scrollTo(0, 1500)")
    page.wait_for_timeout(60)
    _click(page, "api")
    assert page.evaluate("pageYOffset") == 0
    _step(page)
    assert _tab(page)[0] == "review"
    assert page.evaluate("pageYOffset") == 1500


def test_back_and_forward_open_exactly_the_rows_cx_names(page):
    _click(page, "complexity")
    page.click("details.cx-row[data-cx='GET /api/a'] > summary")
    page.wait_for_timeout(60)
    assert "cx=GET+/api/a" in page.evaluate("location.search")
    _click(page, "api")
    page.evaluate("history.replaceState(null, '', location.pathname + '#api')")  # cx dropped
    _step(page)
    assert _tab(page)[0] == "complexity" and _open_rows(page) == ["GET /api/a"]
    _step(page, back=False)
    assert _tab(page)[0] == "api"
    assert _open_rows(page) == [], "an address with no cx has no row open"
    assert "cx=" not in page.evaluate("location.search"), "closing them wrote no cx back"


def test_a_plain_hash_link_is_followed_both_ways(page):
    page.evaluate("location.hash = '#complexity'")
    page.wait_for_timeout(60)
    assert _tab(page)[0] == "complexity"
    _step(page)
    assert _tab(page) == ["api", "api", "#api"]

#!/usr/bin/env python3
"""One tooltip component, not four.

The native `title` is the cheapest thing in the world to add and the hardest to
notice later: it cannot be styled or sized, and it waits half a second — long
enough that a reviewer reads the icon, gives up, and moves on. This pipeline has
exactly one tooltip (`TIP_JS` in `build-review-html.py`), driven by `data-tip`.

Without a guard the drift is always additive — somebody adds one native tooltip
in a hurry — so nothing ever looks broken enough to trigger a cleanup.

There are two halves, and the second is the one that bites. The source scan below can
only see files it is pointed at — and for a long time it globbed `*.py` and `*.js` in this
directory while exempting `build-review-html.py`, which is where every line of the page's
JavaScript actually lives. There are no `.js` files here at all, so the guard inspected
nothing that could plausibly carry a page tooltip and passed vacuously for months. The
product check (`test_built_page_has_no_native_tooltips`) is therefore the real guard: it
renders a page and asserts on the HTML that comes out, which is the only artifact a
reviewer ever sees.

Run it directly (`python3 test_tooltips.py`) or under pytest.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
# The attribute and the property: people grep for `title="` and never for `.title =`.
OFFENDERS = (
    (re.compile(r'<[a-zA-Z][^>]*?\stitle="'), 'a native title="…" attribute'),
    # `document.title` is the browser tab's own name, not a hint on an element: the OpenAPI
    # viewer puts the two spec names there. It is the one `.title =` that can never be a tooltip, so it is excluded
    # here rather than exempting the whole file it happens to sit in.
    (re.compile(r"(?<!\bdocument)\.title\s*="), "a .title = … assignment"),
)
# build-review-html.py owns the rewrite that removes them, so it names them on purpose.
EXEMPT = {"test_tooltips.py", "build-review-html.py"}


def offences() -> list:
    found = []
    for path in sorted(HERE.glob("*.py")) + sorted(HERE.glob("*.js")):
        if path.name in EXEMPT:
            continue
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            for pattern, what in OFFENDERS:
                if pattern.search(line):
                    found.append(f"{path.name}:{n} — {what}: {line.strip()[:90]}")
    return found


def build_minimal_page(tmp_path, badge: bool = False):
    """Render a page that exercises every tooltip-emitting code path we own.

    `badge` adds the one tooltip that is *nested* inside a clickable element rather than
    being one — the tab strip's own badge — which is a different code path and a different
    cursor question from every other mark on the page."""
    content = {
        "title": "tooltip guard",
        "summary": "<p>x</p>",
        "verdict": {"score": 5, "label": "x", "bullets": ["y"]},
        "scope": [{"label": "files", "value": "1", "href": "https://example.invalid"}],
        "findings": [{"title": "f", "body": "b", "severity": "high"}],
        "autofixes": [{"title": "a"}],
        "sections": [{"id": "s", "title": "S", "body": "<p>b</p>"}],
        "tabs": [{"id": "review", "label": "Review", "count": True,
                  "blocks": [{"type": "findings"}, {"type": "autofixes"},
                             {"type": "section", "id": "s"}]}]
                # A second tab, because a strip of one is not a strip: the builder drops it
                # and there is then no badge anywhere to check.
                + ([{"id": "requirements", "label": "Tests", "badge": "1",
                     "badgeLabel": "one requirement has no test",
                     "blocks": [{"type": "section", "id": "s"}]}] if badge else []),
    }
    src = tmp_path / "content.json"
    src.write_text(json.dumps(content), encoding="utf-8")
    out = tmp_path / "review.html"
    proc = subprocess.run(
        [sys.executable, str(HERE / "build-review-html.py"), str(src), "--out", str(out)],
        capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    return out.read_text(encoding="utf-8")


def test_built_page_has_no_native_tooltips(tmp_path):
    """The guard that actually holds: assert on the rendered product.

    Inlined PlantUML is the one legitimate source of a native title (`[[url{hint}]]`
    becomes one inside the SVG), and the builder rewrites those; a page with no diagrams
    must therefore contain none at all."""
    page = build_minimal_page(tmp_path)
    hits = [m.group(0)[:80] for m in re.finditer(r'<[a-zA-Z][^>]*?\stitle="[^"]*"', page)]
    assert not hits, (
        "The built page carries native title=… attributes. Emit data-tip=\"…\" instead:\n  "
        + "\n  ".join(hits))
    assert "data-tip=" in page, (
        "The built page has no data-tip attributes at all — the tooltip component is not "
        "being exercised, so this test would pass no matter what.")


def test_tab_badge_keeps_its_button_cursor(tmp_path):
    """A tooltip *inside* something clickable must not turn the hand into a question mark.

    The rule that dresses an explain-only mark with `cursor:help` lists the actionable
    elements it exempts — `a`, `button`, `[role=button]`, `summary`, `label` — and for a
    long time it could only see the element carrying the tooltip, never what it sat in.
    The tab strip's badges are exactly that shape: `Tests 1` is a <span role=img> with its
    own `data-tip`, nested in the tab <button>. The cursor became a question mark over the
    badge and a hand a pixel to its left, while a click anywhere in the tab — badge very
    much included — opens the tab.

    Both halves are asserted, because either alone goes vacuous: the markup, so the case
    still exists, and the exclusion, so the rule still covers it. `cursor` is inherited, so
    excluding the badge is the whole fix — it keeps the pointer the button already set."""
    page = build_minimal_page(tmp_path, badge=True)
    assert re.search(r'<button[^>]*class="tab[^"]*"[^>]*>[^<]*<span[^>]*data-tip=', page), (
        "No tab badge with a tooltip in the built page — this test can no longer see the "
        "case it guards, so the assertion below would pass no matter what the rule says.")
    rule = re.search(r"'\[data-tip\](.*?)\{cursor:help\}", page, re.S)
    assert rule, "The help-cursor rule is gone from the page's tooltip script."
    assert ":not(:is(a,button,[role=button],summary,label) *)" in rule.group(1), (
        "The help-cursor rule no longer exempts marks nested inside something actionable, "
        "so a tab badge shows '?' where its button shows a hand:\n  " + rule.group(1))


TIP_JS = (HERE / "hrbuild" / "assets" / "tip.js").read_text(encoding="utf-8")

# One host per rule of the colour lookup, and a box that is placed by its own code, as the
# Tests tab's shield popover is. Off the page-builder on purpose: what is pinned here is the
# bubble, and a page with these exact shapes would need a review that happens to grow them.
BUBBLE_PAGE = """<!doctype html><html><head><style>
body{margin:0;background:#fbfbfd;color:#1c1c22;font:15px sans-serif}
#fill{position:absolute;left:300px;top:300px;background:#7c3aed;color:#fff;border:0;padding:6px}
#edge{position:absolute;left:300px;top:20px;background:none;border:2px solid #2e7d32;padding:6px}
#plain{position:absolute;left:600px;top:300px}
#icon{position:absolute;left:800px;top:300px}
#side{position:absolute;left:20px;top:500px;background:#e0a44a;padding:6px}
#own{position:fixed;left:900px;top:600px;background:#141416;color:#fff;padding:8px}
</style></head><body>
<button id="fill" data-tip="Copy a prompt">copy</button>
<button id="edge" data-tip="at the top of the screen">edge</button>
<span id="plain"><b id="word" data-tip="just a word">word</b></span>
<span id="icon" data-tip="a blue shield"><svg width="16" height="16"><path d="M0 0h16v16H0z" fill="#58a6ff"/></svg></span>
<span id="side" data-tip="beside" data-tip-side="right">side</span>
<div id="own">its own box</div>
<a id="pill" href="#findings" data-tip-pin style="position:absolute;left:1000px;top:20px;background:#e0a44a;padding:4px"
 data-tip-html="&lt;span data-tip-click=&quot;.mark&quot;&gt;row one&lt;/span&gt;&lt;br&gt;&lt;span data-tip-click=&quot;self&quot;&gt;row two&lt;/span&gt;"><span class="mark">M</span> 5/10</a>
<script>window.went = []; document.addEventListener('click', function (e) {
  if (e.target.closest('.mark')) { e.preventDefault(); went.push('mark'); }
  else if (e.target.closest('#pill')) { e.preventDefault(); went.push('pill'); } });</script>
<script>__TIP__</script></body></html>"""


@pytest.fixture(scope="module")
def bubble_page(tmp_path_factory):
    pw = pytest.importorskip("playwright.sync_api")
    path = tmp_path_factory.mktemp("bubble") / "bubble.html"
    path.write_text(BUBBLE_PAGE.replace("__TIP__", TIP_JS), encoding="utf-8")
    with pw.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as e:                       # no browser installed: nothing to drive
            pytest.skip(f"chromium: {e}")
        page = browser.new_page(viewport={"width": 1200, "height": 800})
        page.goto(path.as_uri())
        yield page
        browser.close()


def _hover(page, sel):
    page.mouse.move(1, 1)
    page.hover(sel)
    page.wait_for_timeout(300)
    return page.evaluate("""() => { const t = document.querySelector('.tip.visible');
      return t && {tail: t.dataset.tail, edge: t.style.getPropertyValue('--tip-edge'),
                   border: getComputedStyle(t).borderTopWidth,
                   tailOn: getComputedStyle(t, '::before').content}; }""")


def test_every_tip_is_a_bubble_in_the_hovered_elements_colour(bubble_page):
    """Victor, 1 Dec 2026: every tooltip on every tab one shape -- the dark face and white
    type it always had, a thick border in the colour of what is hovered (its fill, or its
    border), and a tail pointing at it, like a speech bubble.

    Each host below stands for one rule of the colour lookup; if one of them answers with
    the neutral grey, the bubble has stopped saying whose it is."""
    tip = _hover(bubble_page, "#fill")
    assert tip == {"tail": "bottom", "edge": "rgb(124,58,237)", "border": "3px",
                   "tailOn": '""'}, "a filled button lends its fill; the bubble sits above, tail down"
    tip = _hover(bubble_page, "#edge")
    assert (tip["tail"], tip["edge"]) == ("top", "rgb(46,125,50)"), \
        "an unfilled box lends its border; no room above, so below with the tail up"
    assert _hover(bubble_page, "#icon")["edge"] == "rgb(88,166,255)", \
        "an icon lends the colour it is drawn in"
    assert _hover(bubble_page, "#word")["edge"] == "#8a8f98", \
        "a word in body type has no colour of its own: the neutral grey, not the page's ink"
    assert _hover(bubble_page, "#side")["tail"] == "left", "beside it, the tail points left"


def test_a_click_pins_the_bubble_until_a_click_elsewhere(bubble_page):
    """Victor, 4 Dec 2026, on the grade pill: "when I click it, keep the tooltip shown so I
    can hover it, until I click somewhere else in the page". Pinned, the bubble takes the
    pointer and each row does what a click on that part of the pill used to do."""
    page = bubble_page
    state = lambda: page.evaluate("""() => { const t = document.querySelector('.tip.pinned.visible');
      return [!!t, t ? getComputedStyle(t).pointerEvents : null, window.went.slice()]; }""")
    page.mouse.move(1, 1)
    page.click("#pill")
    assert state() == [True, "auto", []], "pinned, and the pill's own click did not fire"
    page.mouse.move(400, 600)
    page.wait_for_timeout(250)
    assert state()[0], "stays when the pointer leaves"
    page.hover(".tip.pinned [data-tip-click='self']")
    assert state()[0], "and can be walked into"
    page.click(".tip.pinned [data-tip-click='.mark']")
    assert state() == [False, None, ["mark"]], "a row clicks its part of the pill, pin gone"
    page.click("#pill")
    page.click("#plain")
    assert not state()[0], "a click anywhere else closes it"
    page.click("#pill")
    page.click("#pill")
    assert not state()[0], "so does a second click on the pill"
    page.focus("#pill")
    page.keyboard.press("Enter")
    assert state()[0] and page.evaluate(
        "document.activeElement.getAttribute('data-tip-click')") == ".mark", "keyboard: into the bubble"
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Enter")
    assert state() == [False, None, ["mark", "pill"]], "Enter on a row follows it"
    page.click("#pill")
    page.keyboard.press("Escape")
    assert not state()[0] and page.evaluate("document.activeElement.id") == "pill"
    assert _hover(page, "#fill")["tail"] == "bottom", "plain hovers work again after a pin"


def test_two_copies_of_the_script_on_one_page_still_pin_once(bubble_page, tmp_path):
    """The API tab's embedded viewer inlines its own copy of tip.js. Two listening copies
    undid each other: a row's forwarded click was taken by the second copy, which pinned
    again, so no row of the grade pill went anywhere (5 Dec 2026)."""
    path = tmp_path / "twice.html"
    path.write_text(BUBBLE_PAGE.replace("__TIP__", TIP_JS).replace(
        "</body>", "<script>" + TIP_JS + "</script></body>"), encoding="utf-8")
    page = bubble_page.context.browser.new_page(viewport={"width": 1200, "height": 800})
    try:
        page.goto(path.as_uri())
        page.click("#pill")
        assert page.evaluate("document.querySelectorAll('.tip.pinned.visible').length") == 1
        page.click(".tip.pinned [data-tip-click='self']")
        assert page.evaluate("[window.went.slice(), document.querySelectorAll('.tip.pinned').length]") \
            == [["pill"], 0], "the row reached the pill's own click, and nothing pinned again"
    finally:
        page.close()


def test_a_tip_inside_the_api_viewers_shadow_root_shows(bubble_page, tmp_path):
    """The API tab's viewer runs its copy of tip.js against a stand-in `document` whose
    `body` is its shadow root. The bubble's colour lookup asked `getComputedStyle` of that
    body, which is no Element, and threw: no tip in the viewer showed, the Diagram's field
    tooltips included (11 Dec 2026). The stand-in is the viewer's own, read off its template."""
    viewer = (HERE / "openapi-visual-diff.py").read_text(encoding="utf-8")
    wrap = re.search(r"\(function \(document\) \{\n__TIP_JS__\n\}\)\(HOST \?.*?: document\);",
                     viewer, re.S)
    assert wrap, "the viewer no longer wraps tip.js in a stand-in document"
    path = tmp_path / "shadow.html"
    path.write_text(
        "<!doctype html><html><body><div id='host'></div><script>"
        "const HOST = document.getElementById('host'); HOST.attachShadow({mode: 'open'});"
        "const root = HOST.shadowRoot;"
        "root.innerHTML = '<svg width=300 height=60><text x=10 y=30 fill=\"#2e7d32\" "
        "data-tip=\"name \u2014 required\">name* : string</text></svg>';"
        + wrap.group(0).replace("__TIP_JS__", TIP_JS) + "</script></body></html>",
        encoding="utf-8")
    page = bubble_page.context.browser.new_page(viewport={"width": 800, "height": 400})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        page.goto(path.as_uri())
        page.hover("#host >> text")
        page.wait_for_timeout(300)
        shown = page.evaluate("""() => { const t = document.getElementById('host').shadowRoot
          .querySelector('.tip.visible'); return t && t.textContent; }""")
        assert not errors, errors
        assert shown == "name \u2014 required"
    finally:
        page.close()


def test_a_box_placed_by_other_code_wears_the_same_bubble(bubble_page):
    """The Tests tab's shield popover is drawn by testchapters.js, not by tip.js; it is the
    same bubble because it calls `HR.tipAim` once placed. That is the whole design system:
    one function, so no box has to remember the shape."""
    got = bubble_page.evaluate("""() => {
      const box = document.createElement('div');
      box.style.cssText = 'position:fixed;left:860px;top:660px;width:200px;height:40px;background:#141416';
      document.body.appendChild(box);
      HR.tipAim(box, document.getElementById('own'));
      return {tail: box.dataset.tail, border: getComputedStyle(box).borderTopWidth}; }""")
    assert got == {"tail": "top", "border": "3px"}
    chapters = (HERE / "hrbuild" / "assets" / "testchapters.js").read_text(encoding="utf-8")
    assert "HR.tipAim(pop, el)" in chapters, "the Tests tab's popover no longer wears the bubble"


def test_no_native_tooltips():
    found = offences()
    assert not found, (
        "Native tooltips found. Emit data-tip=\"…\" instead — the page's own tooltip "
        "component picks it up with no registration step:\n  " + "\n  ".join(found)
    )


if __name__ == "__main__":
    hits = offences()
    for hit in hits:
        print(hit, file=sys.stderr)
    print(f"[tooltips] {len(hits)} native tooltip(s)", file=sys.stderr)
    raise SystemExit(1 if hits else 0)

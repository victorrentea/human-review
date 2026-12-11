// One tooltip for the whole page. The native `title` is unstyleable, unresizable and
// waits ~500ms — long enough that a reviewer reads the icon, gives up, and moves on.
// Listeners are delegated on `document` so markup written later by any of the other
// scripts picks the behaviour up with no registration step.
(function () {
  var css = document.createElement('style');
  css.textContent =
    // 15px, the page's own body size, at normal weight. It was 1.05rem/600 -- a hint
    // set LARGER and heavier than the sentence it explains, which reads as the page
    // shouting an aside.
    // Opaque: at 96% the words of whatever the tip sat over showed through its own (UX
    // review, 7 Oct 2026). The same dark bubble in both schemes.
    '.tip{position:fixed;z-index:9999;pointer-events:none;background:#141416;' +
    'color:#fff;font:400 15px/1.5 -apple-system,BlinkMacSystemFont,Segoe UI,sans-serif;' +
    'padding:.6rem .9rem;border-radius:.6rem;max-width:22rem;box-shadow:0 10px 30px rgba(0,0,0,.35);' +
    // A repo-relative path is one long token as far as line breaking is concerned: no
    // spaces, and a slash is not a break opportunity. So the longest tip on the page --
    // the one naming a Java file five packages deep -- overflowed the bubble and was
    // clipped at its edge, which reads as the page running off the screen. `anywhere`
    // gives the browser leave to break inside the token; the max-width then holds, and
    // `place()` can keep a box it has correctly measured on screen.
    'overflow-wrap:anywhere;' +
    'opacity:0;transform:translateY(4px);transition:opacity 120ms ease,transform 120ms ease}' +
    '.tip.visible{opacity:1;transform:translateY(0)}' +
    // `.oneline` is the first thing tried for a plain-text tip: the whole label on one
    // row, as wide as it needs to be, up to the viewport. The 22rem wrap above had been
    // folding "Open in VS Code: petclinic-test/src/add-visit.spec.ts" in the middle of
    // the file name -- and a path broken across rows is a path the reader cannot read
    // at a glance, which is the one job that tip has. `show()` drops the class again
    // when the row would not fit, so a paragraph-sized hint still wraps.
    '.tip.oneline{white-space:nowrap;max-width:calc(100vw - 16px)}' +
    // A plain-text tip written on several lines keeps them: `\n` in a `data-tip` used to
    // collapse into one run-on row (the Call graphs tab's "complexity 0 ☢️ @Critical on this
    // method Changed by this PR…", 4 Dec 2026). Markup tips set their rows with <br>.
    '.tip.tiptext{white-space:pre-line}.tip.tiptext.oneline{white-space:pre}' +
    // Pinned (`data-tip-pin`, below): the bubble takes the pointer, a ring says it will
    // stay, and a row that goes somewhere (`data-tip-click`) says so under the pointer.
    '.tip.pinned{pointer-events:auto;outline:2px solid #a78bfa;outline-offset:2px}' +
    '.tip.pinned [data-tip-click]{cursor:pointer;border-radius:4px}' +
    '.tip.pinned [data-tip-click]:hover,.tip.pinned [data-tip-click]:focus-visible' +
    '{background:rgba(255,255,255,.14);outline:none}' +
    // A tip that lists identifiers lists them: one per line, in code type, with a marker
    // -- not welded into a comma-separated sentence the reader has to parse to find out
    // whether their own library is in it. `.tipfoot` is for the sentence that genuinely
    // is one, set apart and quieter so the list stays the thing being read.
    '.tip ul.tiplist{margin:0;padding-left:1.1rem;list-style:disc;' +
    'font:400 13px/1.6 ui-monospace,SFMono-Regular,Menlo,monospace}' +
    '.tip ul.tiplist li{margin:0}' +
    // A list of prose items (commit subjects): the page's own sans, only the `<code>` in
    // monospace, and the time dimmed after the subject.
    '.tip ul.tiplist.prose{font:400 13px/1.5 -apple-system,system-ui,"Segoe UI",sans-serif}' +
    '.tip ul.tiplist.prose li{margin:.15rem 0}' +
    '.tip ul.tiplist.prose code{font-family:ui-monospace,SFMono-Regular,Menlo,monospace}' +
    '.tip .tipwhen{opacity:.6;font-size:.9em;white-space:nowrap}' +
    '.tip p.tipfoot{margin:.5rem 0 0;font-size:13px;opacity:.72}' +
    '.tip p.tipfoot:first-child{margin:0;opacity:1}' +
    // One convention for the pointer: a mark that only explains itself gets the question
    // mark, so hovering tells you there is something to read AND that clicking does
    // nothing. Anything you can act on -- a link, a button, a row that opens -- keeps
    // the hand it already had.
    //
    // The last clause is about marks that live *inside* something actionable, which the
    // element-level list above cannot see. The tab strip's badges are the case that found
    // it: `Tests 1` is a <span role=img> with its own tooltip sitting inside the tab
    // <button>, so the cursor turned into a question mark over the badge and back into a
    // hand a pixel to its left -- while a click anywhere in there, badge included, opens
    // the tab. Excluding them is the whole fix: `cursor` inherits, so a badge that gets no
    // rule of its own simply keeps the pointer its button already set.
    '[data-tip]:not(a):not(button):not([role=button]):not(summary):not(label)' +
    ':not(:is(a,button,[role=button],summary,label) *)' +
    '{cursor:help}' +
    // ---- The bubble: one shape for every hover box on the page -------------------------
    // Victor, 1 Dec 2026: "un stil omogen pt toate tooltipurile din orice tab". The dark
    // face and the white type stay as they were; what is added is a thick border in the
    // colour of the thing hovered (its fill, else its border), and a tail on the side that
    // faces it, so the box reads as said BY that element, like a speech bubble 💬. Any box
    // that `HR.tipAim(box, el)` has placed wears it -- the plain tip, the walk-in list
    // below, the Tests tab's shield popover -- because the shape hangs off the
    // `data-tail` that function writes, not off a class each box would have to remember.
    // The tail is a square turned 45deg, half outside the box: its two outer sides carry
    // the border, its face covers the box's own border where the two meet, so the outline
    // runs unbroken from box to tip.
    '[data-tail]{border:3px solid var(--tip-edge,#8a8f98)}' +
    '[data-tail]::before{content:"";position:absolute;width:14px;height:14px;box-sizing:border-box;' +
    'background:inherit;border:0 solid var(--tip-edge,#8a8f98);pointer-events:none}' +
    '[data-tail=bottom]::before{left:var(--tail-at);bottom:-8.5px;margin-left:-7px;' +
    'border-right-width:3px;border-bottom-width:3px;transform:rotate(45deg)}' +
    '[data-tail=top]::before{left:var(--tail-at);top:-8.5px;margin-left:-7px;' +
    'border-left-width:3px;border-top-width:3px;transform:rotate(45deg)}' +
    '[data-tail=left]::before{top:var(--tail-at);left:-8.5px;margin-top:-7px;' +
    'border-left-width:3px;border-bottom-width:3px;transform:rotate(45deg)}' +
    '[data-tail=right]::before{top:var(--tail-at);right:-8.5px;margin-top:-7px;' +
    'border-right-width:3px;border-top-width:3px;transform:rotate(45deg)}';
  document.head.appendChild(css);

  // ---- The colour of the thing hovered ------------------------------------------------
  // Asked at show time, so a button that changes colour under the pointer lends the colour
  // the reader is looking at. A fill that is really there wins (the purple of a copy
  // button), then a border, then a faint tint taken at full strength (a chip's 12% wash is
  // the chip's hue), then type set in a colour of its own (a link). A plain emoji or a
  // word in body type has none of those, so the element it sits in is asked, two levels
  // up; past that, a neutral grey. A colour that would vanish on the bubble -- the page's
  // own background, or one as dark as the bubble's face -- is no answer; nor is grey type.
  function rgb(s) {
    if (!s || s === 'none' || s === 'transparent') return null;
    var m = /^rgba?\(([^)]*)\)/.exec(s);
    if (!m) return /^url\(/.test(s) ? null : {css: s, a: 1, raw: true};
    var p = m[1].split(/[\s,\/]+/).filter(Boolean).map(parseFloat);
    if (p.length < 3) return null;
    var a = p.length > 3 ? p[3] : 1;
    return {r: p[0], g: p[1], b: p[2], a: a,
            css: 'rgb(' + p[0] + ',' + p[1] + ',' + p[2] + ')'};
  }
  function near(c, d, by) {
    return c && d && !c.raw && !d.raw
      && Math.abs(c.r - d.r) + Math.abs(c.g - d.g) + Math.abs(c.b - d.b) < by;
  }
  var FACE = {r: 20, g: 20, b: 22};
  function usable(c, page) {
    return c && c.a > 0.04 && !near(c, FACE, 100) && !near(c, page, 30);
  }
  function edgeOf(el) {
    // The page's own body and root, never the stand-in's: the API viewer runs this file with
    // `document.body` bound to its shadow root, which is no Element, and `getComputedStyle`
    // threw on it -- so no tip inside that viewer ever showed (11 Dec 2026).
    var body = document.body instanceof Element ? document.body : window.document.body;
    var docEl = document.documentElement || window.document.documentElement;
    var page = rgb(getComputedStyle(body).backgroundColor);
    if (!page || page.a < 0.5) page = rgb(getComputedStyle(docEl).backgroundColor);
    var ink = rgb(getComputedStyle(body).color);
    for (var n = 0, at = el; at && at !== document.body && n < 3; n++, at = at.parentElement) {
      var cs = getComputedStyle(at), c;
      if (at instanceof SVGElement && !(at instanceof SVGSVGElement)) {
        c = rgb(cs.stroke); if (usable(c, page)) return c.css;
        c = rgb(cs.fill); if (usable(c, page)) return c.css;
      }
      var bg = rgb(cs.backgroundColor);
      if (usable(bg, page) && bg.a >= 0.5) return bg.css;
      var edge = null;
      ['Top', 'Right', 'Bottom', 'Left'].some(function (s) {
        var w = parseFloat(cs['border' + s + 'Width']);
        var bc = w >= 1 && cs['border' + s + 'Style'] !== 'none' && rgb(cs['border' + s + 'Color']);
        return usable(bc, page) && (edge = bc);
      });
      if (edge) return edge.css;
      if (usable(bg, page)) return bg.css;
      // An icon or a diagram box keeps its colour in the shapes it draws, not on itself:
      // the Tests tab's blue shield is a <path> inside the button, a package box's outline
      // is a <rect> inside its <g>. Asked before the element around it is.
      if (n === 0) {
        var shapes = at.querySelectorAll('path,rect,circle,ellipse,polygon,polyline,line');
        for (var i = 0; i < shapes.length && i < 6; i++) {
          var ss = getComputedStyle(shapes[i]);
          c = rgb(ss.fill); if (usable(c, page)) return c.css;
          c = rgb(ss.stroke); if (usable(c, page)) return c.css;
        }
      }
      // Grey type (body, muted) is no colour of the element's own: ask the one it sits in.
      c = rgb(cs.color);
      if (usable(c, page) && !near(c, ink, 40) && !c.raw
          && Math.max(c.r, c.g, c.b) - Math.min(c.r, c.g, c.b) > 40) return c.css;
    }
    return '#8a8f98';
  }

  // Dresses a box that is already where it will be shown: the border takes `el`'s colour,
  // the tail goes on the side of the box that faces `el`, level with `el`'s middle (kept
  // clear of the rounded corners). Shared, so a popover drawn by another script is the same
  // bubble as this one: `window.HR.tipAim(box, el)` after placing it.
  function aim(box, el) {
    var r = el.getBoundingClientRect(), b = box.getBoundingClientRect(), side, at;
    if (b.top >= r.bottom - 1) side = 'top';
    else if (b.bottom <= r.top + 1) side = 'bottom';
    else if (b.left >= r.right - 1) side = 'left';
    else side = 'right';
    if (side === 'top' || side === 'bottom') {
      at = r.left + r.width / 2 - b.left;
      at = Math.max(18, Math.min(at, b.width - 18));
    } else {
      at = r.top + r.height / 2 - b.top;
      at = Math.max(16, Math.min(at, b.height - 16));
    }
    box.setAttribute('data-tail', side);
    box.style.setProperty('--tail-at', at + 'px');
    box.style.setProperty('--tip-edge', edgeOf(el));
  }
  window.HR = window.HR || {};
  window.HR.tipAim = aim;

  var bubble = document.createElement('div');
  bubble.className = 'tip';
  bubble.setAttribute('role', 'tooltip');
  document.body.appendChild(bubble);
  var timer = null, current = null;

  // The pin's state, one per window (see `data-tip-pin` below).
  // The copy that listens is the first one whose `document` is the page's own: the API
  // viewer's copy runs with `document` bound to its shadow root, and cannot place a bubble
  // on a masthead pill.
  var PIN = window.__hrTipPin || (window.__hrTipPin = {el: null, passing: false, owner: false});
  var first = document === window.document && !PIN.owner;
  if (first) PIN.owner = true;
  function hide() {
    if (PIN.el) return;                      // a pinned bubble leaves only by `unpin`
    clearTimeout(timer);
    current = null;
    bubble.classList.remove('visible');
  }

  function place(el) {
    var r = el.getBoundingClientRect(), b = bubble.getBoundingClientRect(), left, top;
    // `data-tip-side="right"` is for a tip tall enough to be a panel rather than a
    // label: a stack of bullets floated above the phrase covers the sentence the reader
    // is in the middle of, and pushes the page's own content out of view. Beside it, the
    // sentence stays readable. Flips to the left margin when the right one is too narrow.
    // 14px off the element: room for the tail, whose tip then stops a few pixels short.
    // `data-tip-side="left"` is for a control with something worth reading right above
    // it (the Tests tab's "Show:" choice, under the tab strip): the bubble stands in the
    // margin before it. With no room there (a phone), above or below as any other tip.
    var side = el.getAttribute('data-tip-side');
    // A one-row bubble too wide for that margin wraps before it gives the side up: over
    // the open list it covered the options above the one pointed at (Victor, 4 Dec 2026).
    if (side === 'left' && r.left - b.width - 14 < 8 && bubble.classList.contains('oneline')) {
      bubble.classList.remove('oneline');
      b = bubble.getBoundingClientRect();
    }
    if (side === 'left' && r.left - b.width - 14 < 8) side = null;
    if (side === 'left') {
      left = r.left - b.width - 14;
      top = r.top + r.height / 2 - b.height / 2;
    } else if (side === 'right') {
      left = r.right + 14;
      if (left + b.width > window.innerWidth - 8) left = r.left - b.width - 14;
      top = r.top + r.height / 2 - b.height / 2;
    } else {
      left = r.left + r.width / 2 - b.width / 2;
      // Above by default; below when the top of the viewport is in the way.
      top = r.top - b.height - 14;
      if (top < 8) top = r.bottom + 14;
    }
    left = Math.max(8, Math.min(left, window.innerWidth - b.width - 8));
    top = Math.max(8, Math.min(top, window.innerHeight - b.height - 8));
    bubble.style.left = left + 'px';
    bubble.style.top = top + 'px';
    aim(bubble, el);
  }

  function show(el, said) {
    // `data-tip-html` is for a tip that has to SHOW a component rather than name it -- a
    // coverage badge, say, where "UI x2" in prose makes the reader translate back to the
    // badge they are looking at. The markup is the page's own; nothing user-supplied
    // reaches here. Plain `data-tip` stays the default and stays escaped.
    var html = said ? null : el.getAttribute('data-tip-html');
    var text = said || el.getAttribute('data-tip');
    if (!html && !text) return;              // data-tip="" shows nothing, by design
    // "Open in VS Code" says IntelliJ when that is the IDE the reader picked (editor.js):
    // reworded here, as it is shown, so a tip any script sets at any time follows the pick.
    if (window.HR && window.HR.ideWords) {
      html = window.HR.ideWords(html, el);
      text = window.HR.ideWords(text, el);
    }
    current = el;
    if (html) bubble.innerHTML = html; else bubble.textContent = text;
    bubble.classList.remove('visible');
    // One row when the row fits the screen; otherwise back to the wrapping box. Measured,
    // not guessed from the character count: a path and a sentence of the same length are
    // very different widths. A markup tip whose rows are set by hand with <br> keeps each
    // of them whole too, growing leftwards from the screen's edge rather than dropping one
    // word onto a row of its own (the grade pill's "visits / API", Victor, 6 Nov 2026).
    // Lists and paragraphs always wrap.
    var rows = !html || (/<br\b/i.test(html) && !/<(?:ul|ol|p)\b/i.test(html));
    bubble.classList.toggle('tiptext', !html);
    bubble.classList.toggle('oneline', rows);
    if (rows && bubble.scrollWidth > window.innerWidth - 16) bubble.classList.remove('oneline');
    place(el);
    timer = setTimeout(function () {
      if (current !== el) return;
      place(el);
      bubble.classList.add('visible');
    }, 150);
  }

  function trigger(ev) {
    // Online, a control that only works on a local copy says that, whatever its own tip
    // says about what it would do (server.js, `data-local`).
    var off = window.HR && window.HR.localOnly && window.HR.localOnly(ev.target);
    var el = off || (ev.target.closest && ev.target.closest('[data-tip],[data-tip-html]'));
    if (!el || el === current || PIN.el) return;
    hide();
    show(el, off ? window.HR.localHint(off) : null);
  }

  // ---- `data-tip-pin`: a click keeps the bubble ---------------------------------------
  // The grade pill's hover has rows worth reading slowly and clicking (Victor, 4 Dec 2026:
  // "when I click the bubble up here, keep the tooltip shown so I can hover it, until I
  // click somewhere else"). A click on an owner carrying `data-tip-pin` pins its bubble:
  // it stays while the pointer leaves, takes the pointer, and goes on a click anywhere
  // else, on Escape, or on a second click on the owner. What the owner's own click used to
  // do moves into the rows: a row with `data-tip-click="<selector>"` clicks that element
  // inside the owner (`self`: the owner), with the pin out of the way.
  // On `window`, capturing: ahead of every handler the page hangs on `document`.
  // This file is on a page twice when the API tab's viewer is embedded (it inlines its own
  // copy), so the pin is one per window, not one per copy: the state is shared, only the
  // first copy listens, and a pin clears every copy's plain bubble first. Two listening
  // copies undid each other: the second took the click a row forwards to the pill and
  // pinned again, so no row went anywhere (5 Dec 2026).
  function unpin(refocus) {
    var was = PIN.el;
    if (!was) return;
    PIN.el = null;
    bubble.classList.remove('pinned');
    bubble.removeAttribute('tabindex');
    was.removeAttribute('aria-expanded');
    hide();
    if (refocus) was.focus();
  }
  function pin(el) {
    unpin(false);
    window.dispatchEvent(new Event('hr-tip-clear'));
    show(el, null);
    clearTimeout(timer);
    place(el);
    bubble.classList.add('visible', 'pinned');
    bubble.setAttribute('tabindex', '-1');
    Array.prototype.forEach.call(bubble.querySelectorAll('[data-tip-click]'), function (row) {
      row.setAttribute('tabindex', '0');
      row.setAttribute('role', 'link');
    });
    el.setAttribute('aria-expanded', 'true');
    PIN.el = el;
  }
  function follow(row) {
    var sel = row.getAttribute('data-tip-click'), owner = PIN.el;
    var to = sel === 'self' ? owner : owner.querySelector(sel);
    unpin(false);
    if (!to) return;
    PIN.passing = true;
    try { to.click(); } finally { PIN.passing = false; }
  }
  window.addEventListener('hr-tip-clear', function () {
    clearTimeout(timer); current = null; bubble.classList.remove('visible');
  });
  if (first) window.addEventListener('click', function (ev) {
    if (PIN.passing || !ev.target.closest) return;
    if (PIN.el && bubble.contains(ev.target)) {
      var row = ev.target.closest('[data-tip-click]');
      if (row) follow(row);
      return;
    }
    var el = ev.target.closest('[data-tip-pin]');
    if (el) {
      ev.preventDefault();
      ev.stopPropagation();
      if (PIN.el === el) { unpin(false); return; }
      pin(el);
      // From the keyboard (Enter on the pill is a click with no pointer): into the bubble.
      if (ev.detail === 0) (bubble.querySelector('[data-tip-click]') || bubble).focus();
      return;
    }
    unpin(false);
  }, true);
  if (first) window.addEventListener('keydown', function (ev) {
    if (!PIN.el) return;
    if (ev.key === 'Escape') { ev.stopPropagation(); unpin(true); return; }
    var row = document.activeElement && bubble.contains(document.activeElement)
      && document.activeElement.closest('[data-tip-click]');
    if (!row) return;
    if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); follow(row); return; }
    if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
      var rows = Array.prototype.slice.call(bubble.querySelectorAll('[data-tip-click]'));
      var next = rows[rows.indexOf(row) + (ev.key === 'ArrowDown' ? 1 : -1)];
      ev.preventDefault();
      if (next) next.focus();
    }
  }, true);

  // ---- `data-tip-pop`: a tip you can walk into ------------------------------------------
  // The bubble above lets the pointer through, which is right for a label and wrong for a
  // list of files the reader wants to click: the files a package box or a `+26` chip
  // stands for. Those carry their list in `data-tip-pop` (the page's own markup, built at
  // build time), and get a second bubble that takes the pointer, scrolls when the list is
  // long, and holds its links in the Tab order: Tab or ↓ from the owner walks into it,
  // Escape walks back out. It stays open while the pointer is on the owner or on it, with
  // a quarter-second grace for the gap between the two.
  var pop = document.createElement('div');
  pop.className = 'tip tippop';
  pop.setAttribute('role', 'dialog');
  pop.tabIndex = -1;
  // The list scrolls inside `.tippopbody`, not the bubble itself: a box that scrolls clips
  // whatever sticks out of it, and the tail does.
  var popBody = document.createElement('div');
  popBody.className = 'tippopbody';
  pop.appendChild(popBody);
  css.textContent +=
    '.tip.tippop{pointer-events:auto;width:max-content;max-width:calc(100vw - 16px);padding:0}' +
    '.tip.tippop .tippopbody{max-height:min(60vh,28rem);overflow:auto;overscroll-behavior:contain;' +
    'padding:.55rem .8rem .65rem;border-radius:inherit' +
    // A scrollbar that stays drawn: the default one on a Mac is an overlay that shows only
    // while scrolling, so a cut-off list read as complete (Victor, 29 Oct 2026). Styling
    // `::-webkit-scrollbar` is what makes Chrome draw a classic one there, and only while
    // `scrollbar-color`/`-width` are unset, which would switch it off again.
    '}' +
    '.tip.tippop .tippopbody::-webkit-scrollbar{width:8px}' +
    '.tip.tippop .tippopbody::-webkit-scrollbar-track{background:transparent}' +
    '.tip.tippop .tippopbody::-webkit-scrollbar-thumb{background:rgba(255,255,255,.35);border-radius:4px}' +
    '.tip.tippop:not(.visible){visibility:hidden}' +
    '.tip.tippop .tippophead{margin:0 0 .3rem;font-size:13px;opacity:.75}' +
    '.tip.tippop ul.tiplist{padding-left:1.1rem}' +
    '.tip.tippop ul.tiplist li{white-space:nowrap}' +
    '.tip.tippop a{color:#8ab4f8;text-decoration:none;cursor:pointer}' +
    '.tip.tippop a:hover,.tip.tippop a:focus-visible{text-decoration:underline}' +
    '.tip.tippop .tipnum{font-family:-apple-system,system-ui,sans-serif;font-size:12px;' +
    'opacity:.7;margin-left:.45rem;font-variant-numeric:tabular-nums}' +
    '[data-tip-pop]{cursor:help}';
  document.body.appendChild(pop);
  var popFor = null, popShow = null, popHide = null;

  function popClose(refocus) {
    clearTimeout(popShow); clearTimeout(popHide);
    var was = popFor;
    popFor = null;
    pop.classList.remove('visible');
    if (refocus && was && pop.contains(document.activeElement)) ownerFocus(was);
  }
  // A package box is focused through the link it wraps; a chip's number through itself.
  function ownerFocus(el) {
    var t = el.matches('a,button,[tabindex]') ? el : el.querySelector('a,button,[tabindex]');
    (t || el).focus();
  }
  function popSoon() { clearTimeout(popHide); popHide = setTimeout(function () { popClose(false); }, 250); }
  function popOpen(el) {
    clearTimeout(popHide);
    if (popFor === el) return;
    hide();
    popFor = el;
    popBody.innerHTML = el.getAttribute('data-tip-pop');
    popBody.scrollTop = 0;
    pop.classList.remove('visible');
    var keep = bubble;
    bubble = pop; place(el); bubble = keep;     // the same placement rule as the plain tip
    pop.classList.add('visible');
  }
  function popOwner(t) { return t && t.closest && t.closest('[data-tip-pop]'); }

  document.addEventListener('pointerover', function (ev) {
    if (pop.contains(ev.target)) { clearTimeout(popHide); return; }
    var el = popOwner(ev.target);
    if (!el) return;
    clearTimeout(popHide);
    if (el === popFor) return;
    clearTimeout(popShow);
    popShow = setTimeout(function () { popOpen(el); }, 150);
  });
  document.addEventListener('pointerout', function (ev) {
    var to = ev.relatedTarget;
    if (!popFor && !popShow) return;
    if (to && (pop.contains(to) || (popFor && popFor.contains(to)))) return;
    if (pop.contains(ev.target) || popOwner(ev.target)) { clearTimeout(popShow); popShow = null; popSoon(); }
  });
  document.addEventListener('focusin', function (ev) {
    if (pop.contains(ev.target)) { clearTimeout(popHide); return; }
    var el = popOwner(ev.target);
    if (el) popOpen(el); else if (popFor) popClose(false);
  });
  document.addEventListener('keydown', function (ev) {
    if (!popFor) return;
    if (ev.key === 'Escape') { popClose(true); return; }
    var inside = pop.contains(document.activeElement);
    if (!inside && popFor.contains(document.activeElement)
        && ((ev.key === 'Tab' && !ev.shiftKey) || ev.key === 'ArrowDown')) {
      var first = pop.querySelector('a,button,[tabindex]');
      ev.preventDefault();
      (first || pop).focus();
    } else if (inside && (ev.key === 'ArrowDown' || ev.key === 'ArrowUp')) {
      var links = Array.prototype.slice.call(pop.querySelectorAll('a,button'));
      var i = links.indexOf(document.activeElement);
      if (i < 0) return;
      ev.preventDefault();
      var next = links[i + (ev.key === 'ArrowDown' ? 1 : -1)];
      if (next) next.focus();
    } else if (inside && ev.key === 'Tab' && ev.shiftKey
               && document.activeElement === pop.querySelector('a,button')) {
      ev.preventDefault();
      ownerFocus(popFor);
    }
  });
  pop.addEventListener('focusout', function (ev) {
    var to = ev.relatedTarget;
    if (!pop.contains(to) && !(popFor && to && popFor.contains(to))) popClose(false);
  });

  document.addEventListener('pointerover', function (ev) {
    // Inside the walk-in bubble, or on its owner, the plain tip stays down.
    if (pop.contains(ev.target) || popOwner(ev.target)) return;
    trigger(ev);
  });
  document.addEventListener('focusin', function (ev) {
    if (pop.contains(ev.target) || popOwner(ev.target)) return;
    trigger(ev);
  });   // focus/blur do not bubble
  document.addEventListener('pointerout', function (ev) {
    if (current && !current.contains(ev.relatedTarget)) hide();
  });
  document.addEventListener('focusout', hide);
  document.addEventListener('touchstart', function (ev) {
    hide();
    if (!pop.contains(ev.target)) popClose(false);
  }, {passive: true});
  // A fixed bubble would float away from what it explains. Scrolling inside the walk-in
  // bubble is the one scroll that must not close it.
  window.addEventListener('scroll', function (ev) {
    hide();
    if (!(ev.target instanceof Node && pop.contains(ev.target))) popClose(false);
  }, true);
  document.addEventListener('keydown', function (ev) { if (ev.key === 'Escape') hide(); });
})();

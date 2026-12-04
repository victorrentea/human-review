// The tab strip. Runs *last* on purpose: every panel is in the document and visible
// while the earlier scripts measure it, because getBBox() on anything inside a
// display:none subtree returns zeros — which would silently cost every sequence
// diagram its click targets. This script is what hides them, after the measuring.
(function () {
  var strip = document.querySelector('.tabstrip');
  if (!strip) return;
  var tabs = Array.prototype.slice.call(strip.querySelectorAll('button.tab'));
  var panels = tabs.map(function (t) { return document.getElementById(t.getAttribute('aria-controls')); });
  // Outside the strip now — at the foot of the page — so it is looked up on the document.
  var showAll = document.querySelector('button.allbtn');
  var active = 0;
  // What is actually stuck to the top of the viewport. The strip travels inside the
  // masthead, so the block that pins -- and whose height a deep link has to clear -- is
  // the masthead, not the strip inside it. A page built without one falls back to the
  // strip, which is what every measurement below used to be about.
  var sticky = strip.closest('.masthead') || strip;

  // How far a deep link has to clear the sticky strip is the strip's rendered height,
  // and that is not a constant: the pills wrap to a second row as soon as they outgrow
  // the track, which happens on a narrow window and happened for good the day the
  // thirteenth tab landed. Publish the measurement as `--strip-h` and let the CSS do
  // the arithmetic, so one row, two rows and whatever the next tab does are all correct
  // without anyone editing a number.
  function syncStripHeight() {
    var h = sticky.getBoundingClientRect().height;
    if (h > 0) document.documentElement.style.setProperty('--strip-h', h + 'px');
    // The counts line pins under the masthead, so a deep link has to clear both. Same
    // reasoning, same trick: publish the measurement, let the CSS add them up.
    var lede = document.querySelector('.panel .counts.pilelede');
    if (lede) {
      var lh = lede.getBoundingClientRect().height;
      if (lh > 0) document.documentElement.style.setProperty('--lede-h', lh + 'px');
    }
  }
  syncStripHeight();
  if (window.ResizeObserver) new ResizeObserver(syncStripHeight).observe(sticky);
  else window.addEventListener('resize', syncStripHeight);

  // `position:sticky` gives no state to style against: the strip looks identical whether
  // it is sitting in the masthead or pinned over the text. Compare its rendered top with
  // where it would sit unpinned -- offsetTop is relative to `.wrap`, which is static, so
  // the difference IS the scroll the strip has absorbed. Marks the pinned state so the
  // stylesheet can put an edge under it; nothing here measures or sets a height.
  //
  // The second half is not a threshold — it is the other half of the same comparison.
  // A rendered top of 0 means "pinned" only for a strip that sits lower down the page
  // unpinned, which is what this was written against. In the masthead it is the first
  // thing in `.wrap`, and `.wrap:has(.masthead)` zeroes the padding above it, so its
  // rendered top is 0 at rest too and the edge was drawn over text nothing had scrolled
  // under yet. `pageYOffset` says whether anything has scrolled at all; it hardcodes no
  // height and survives the masthead changing shape, which is the whole point.
  function syncPinned() {
    var pinned = sticky.getBoundingClientRect().top <= 0.5 && window.pageYOffset > 0.5;
    sticky.classList.toggle('pinned', pinned);
  }
  syncPinned();
  window.addEventListener('scroll', syncPinned, {passive: true});
  window.addEventListener('resize', syncPinned);

  function paint() {
    var all = document.body.classList.contains('showall');
    tabs.forEach(function (t, i) {
      // In show-all there is no selected tab: leaving one lit makes the strip claim a
      // filter is applied while every panel is on screen.
      t.setAttribute('aria-selected', String(!all && i === active));
      t.tabIndex = i === active ? 0 : -1;
      if (panels[i]) panels[i].hidden = !all && i !== active;
    });
    if (showAll) {
      showAll.setAttribute('aria-pressed', String(all));
      var label = showAll.getAttribute(all ? 'data-label-on' : 'data-label-off');
      if (label) showAll.textContent = label;
    }
  }

  // A panel holding live media has to know when it comes and when it goes — the Video
  // panel starts its narration on the way in and pauses it on the way out, because a
  // voice-over playing under a panel nobody is looking at is a bug, not a feature.
  // In show-all no panel is *the* active one, so every panel counts as off and nothing
  // starts talking while the reader is somewhere else on the page.
  function announce() {
    var all = document.body.classList.contains('showall');
    panels.forEach(function (p, i) {
      if (!p) return;
      var on = !all && i === active;
      if (p.__panelOn === on) return;
      p.__panelOn = on;
      p.dispatchEvent(new CustomEvent(on ? 'panelshow' : 'panelhide'));
    });
  }

  // The hash is the shareable handle: a reviewer sends "look at #api" and it opens there.
  // pushState/replaceState rather than location.hash, which would scroll the page out
  // from under the click that caused it. `remember` is 'push' for a move the reader makes
  // to another tab (a click), so ← Back returns to the tab they left (Victor, 4 Dec 2026),
  // and `true` for a move that only re-labels where they already are (an arrow key
  // walking the strip, a click on the open tab), which must not pile up entries.
  function select(i, remember, keepScroll) {
    if (i < 0 || i >= tabs.length) return;
    // Written before the scroll below. The entry being left keeps its own offset as
    // `hrY`: the browser's own restoring runs while that entry's panel is still hidden and
    // the page is only as long as the one being left, so it lands at the top.
    var hash = '#' + tabs[i].getAttribute('aria-controls');
    if (remember && history.replaceState && location.hash !== hash) {
      if (remember === 'push' && history.pushState) {
        var st = history.state && typeof history.state === 'object' ? history.state : {};
        history.replaceState(Object.assign({}, st, {hrY: window.pageYOffset}), '');
        history.pushState(null, '', hash);
      } else history.replaceState(null, '', hash);
    }
    active = i;
    paint();
    announce();
    // Panels differ in height by thousands of pixels, so keeping the scroll offset across
    // a tab change drops the reader at an arbitrary point in the new panel — usually its
    // tail. Clicking "Review" and landing in the middle of "already fixed for you" reads
    // as if those were the open findings. Deep links (keepScroll) still scroll to their
    // target, which is the whole point of a deep link.
    // The target is where the masthead sits *unstuck*. Read off its live rect, a pinned
    // masthead reports top 0 wherever the page is, so every click landed 8px above the
    // current offset and the page crept up one click at a time (Victor, 9 Oct 2026).
    if (!keepScroll) {
      var was = sticky.style.position;
      sticky.style.position = 'static';
      var top = sticky.getBoundingClientRect().top + window.pageYOffset - 8;
      sticky.style.position = was;
      window.scrollTo(0, Math.max(0, top));
    }
  }

  function panelIndexOf(node) {
    for (var i = 0; i < panels.length; i++) {
      if (panels[i] && panels[i].contains(node)) return i;
    }
    return -1;
  }

  tabs.forEach(function (t, i) {
    // Clicking the tab already open is not a request to go anywhere: the reader is in
    // the middle of that panel, and the page stays where it is.
    t.addEventListener('click', function () {
      var here = i === active && !document.body.classList.contains('showall');
      select(i, here ? true : 'push', here);
    });
  });

  strip.addEventListener('keydown', function (ev) {
    var step = ev.key === 'ArrowRight' ? 1 : ev.key === 'ArrowLeft' ? -1 : 0;
    if (!step) return;
    ev.preventDefault();
    var next = (active + step + tabs.length) % tabs.length;
    select(next, true);
    tabs[next].focus();
  });

  if (showAll) {
    showAll.addEventListener('click', function () {
      document.body.classList.toggle('showall');
      paint();
      announce();
      // The page just changed length by an order of magnitude; the old offset means nothing.
      window.scrollTo(0, 0);
    });
  }

  // A link into a section that lives on another tab has to switch tabs first, or it
  // scrolls to something the browser is not showing.
  document.addEventListener('click', function (ev) {
    var link = ev.target.closest && ev.target.closest('a[href^="#"]');
    if (!link) return;
    var target = document.getElementById(decodeURIComponent(link.getAttribute('href').slice(1)));
    if (!target) return;
    var i = panelIndexOf(target);
    if (i >= 0 && i !== active) select(i, false, true);
  });

  // The masthead's ✅ ◔ (`grade_pill_with_risk`): to the MERGE RISK line, on whichever tab
  // holds it, opening the PR description it closes if that was folded, and a brief glow so
  // the eye lands on it (Victor, 29 Oct 2026). The number beside them keeps its own link.
  document.addEventListener('click', function (ev) {
    var mark = ev.target.closest && ev.target.closest('.ts-risk');
    var line = mark && document.getElementById('mergerisk');
    if (!line) return;
    ev.preventDefault();
    var i = panelIndexOf(line);
    if (i >= 0 && (i !== active || document.body.classList.contains('showall'))) {
      document.body.classList.remove('showall');
      select(i, 'push', true);
    }
    var fold = line.closest('details');
    if (fold && !fold.open) fold.open = true;
    line.scrollIntoView({block: 'center'});
    line.classList.remove('mr-flash');
    void line.offsetWidth;
    line.classList.add('mr-flash');
  });

  // The masthead's ☢️ (`grade_pill_with_risk`): to the Call graphs tab's row of the first
  // critical flow the branch changes, opened, with a brief glow (Victor, 21 Nov 2026).
  document.addEventListener('click', function (ev) {
    var mark = ev.target.closest && ev.target.closest('.titlecritical');
    if (!mark) return;
    var name = mark.getAttribute('data-cxname') || '';
    var rows = Array.prototype.slice.call(document.querySelectorAll('.cx-row.cx-crit'));
    var row = rows.filter(function (r) { return r.getAttribute('data-cxname') === name; })[0] || rows[0];
    if (!row) return;
    ev.preventDefault();
    ev.stopPropagation();
    var i = panelIndexOf(row);
    if (i >= 0 && (i !== active || document.body.classList.contains('showall'))) {
      document.body.classList.remove('showall');
      select(i, 'push', true);
    }
    if (row.tagName === 'DETAILS' && !row.open) row.open = true;
    row.scrollIntoView({block: 'center'});
    row.classList.remove('cx-crit-flash');
    void row.offsetWidth;
    row.classList.add('cx-crit-flash');
  }, true);

  // What the address asks for: the hash may name a tab, or anything inside one. Read the
  // same way on opening and on every ← Back / Forward.
  function fromUrl() {
    var wanted = decodeURIComponent((location.hash || '').slice(1));
    var at = {wanted: wanted, tab: 0, node: null};
    if (!wanted) return at;
    var byTab = tabs.findIndex(function (t) { return t.getAttribute('aria-controls') === wanted; });
    if (byTab >= 0) { at.tab = byTab; return at; }
    var node = document.getElementById(wanted);
    var inPanel = node ? panelIndexOf(node) : -1;
    if (inPanel >= 0) { at.tab = inPanel; at.node = node; }
    return at;
  }

  // Opening on a deep link.
  var start = fromUrl();
  if (start.node) setTimeout(function () { start.node.scrollIntoView(); }, 0);
  select(start.tab, false, Boolean(start.wanted));

  // ← Back / Forward change only the address; the page has to follow it, or the strip keeps
  // showing the tab the reader is leaving (Victor, 4 Dec 2026). Nothing is written back —
  // the entry being restored already says where it is — and the reader lands where they
  // left that entry (`hrY`, filed by `select`). `hashchange` too, for a plain `#…` link or
  // a hash typed into the address bar; either way a no-op when the address already names
  // the open tab.
  function follow(ev) {
    var at = fromUrl();
    if (at.node && at.node.tagName === 'DETAILS' && !at.node.open) at.node.open = true;
    if (at.tab !== active) select(at.tab, false, true);
    var y = ev && ev.type === 'popstate' && ev.state && ev.state.hrY;
    if (typeof y !== 'number') return;
    // Again after the browser's own restoring, which lands after this handler, measured
    // on a page that was still the short one: it would undo this.
    window.scrollTo(0, y);
    requestAnimationFrame(function () { window.scrollTo(0, y); });
  }
  window.addEventListener('popstate', follow);
  window.addEventListener('hashchange', follow);
})();

// The branch chip's `+N` badge (`outside_badge`) and the list of earlier commits it opens
// (`outside_note`), at the foot of the masthead. Outside the strip's closure because a page
// with no tab strip has the badge too. Esc, or a click anywhere outside both, closes it:
// eval run 8 had a reader hunting for the one control that would give the tab strip back.
(function () {
  var badge = document.querySelector('.sn-badge');
  var list = badge && document.getElementById(badge.getAttribute('aria-controls'));
  if (!list) return;
  function show(open) {
    list.hidden = !open;
    badge.setAttribute('aria-expanded', open ? 'true' : 'false');
  }
  badge.addEventListener('click', function (ev) {
    ev.preventDefault();
    show(list.hidden);
  });
  document.addEventListener('click', function (ev) {
    if (list.hidden || badge.contains(ev.target) || list.contains(ev.target)) return;
    show(false);
  });
  document.addEventListener('keydown', function (ev) {
    if (ev.key === 'Escape' && !list.hidden) show(false);
  });
})();

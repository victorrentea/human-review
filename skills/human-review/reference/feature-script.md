# The feature script (Step 5)

The skill owns the harness — launching, speaking each cue, timing the captions to the voice,
spotlighting the element a cue is about, annotating the footage. **You own the twenty lines
that say what to click**, in `.human-review/feature-script.js`, `human-review-feature.js` at
the repo root, or wherever `$HUMAN_REVIEW_FEATURE_SCRIPT` points:

```js
module.exports = async ({page, say, pause, get, app, apiUrl}) => {
  await page.goto(`${app}/some/screen`);
  const thing = page.locator("#the-new-thing");
  await say("This is the new part.", thing);   // spoken, captioned, spotlit on the frame
  await pause(2000);                           // a FLOOR — the narration may stretch it
  return {ok: true, note: "one line for the run summary"};
};
```

No script → step 5 is skipped with a stated reason, like any other missing hook.

This split exists because the narration and selectors of one project's feature used to live
inside the harness: filming the next feature meant editing *another git repository*, and the
selectors were generic enough to keep resolving — so you got a polished, correctly captioned
film of the **wrong feature**, under the one heading a reviewer trusts without reading.

## Short: at most ten lines spoken, about a minute of film

The reviewer is busy. One `say()` per behaviour the ticket names, the strongest example of
each, never a second sentence about the same screen state: **ten `say()` calls at most**,
short sentences. The reference film says 7 lines in 36 s; eval run 16 wrote 22 and filmed
almost two minutes. Pauses are cut to half a second in the film anyway — do not pad.

## Open cold: the payoff first, then how we got there

The Netflix opening (Victor, 6 Nov 2026): **the first line is the climax, and the context comes
after it.** The film has no title card and no silence: the recorder cuts everything before the
first `say()`, so that line is on the first frame, over a screen that is already showing the
result. A reviewer who opens on "this is the Owners page" has already started to skim.

1. **Beat one, the payoff.** Land on the end state, the screen the whole change exists for, and
   say what it means to someone: "This visit finally says who treated the animal." Use the
   strongest moment of the feature, not the first screen of the flow.
2. **Beat two, the stakes and the rewind.** One line on what was missing, then turn back:
   "Yesterday, nobody could tell. So how did it get there?"
3. **Then the walk**, in order, each step tied back to the opening: "This field was not here
   yesterday." The last line closes the loop with the first.

Both opening beats obey every rule below: the payoff is really on screen and waited for, and
the "before" is what the diff shows, never a drama the ticket does not support. Reach the
opening screen by URL or by setup done before the first `say()`, because that part is cut.

## Which screens the film must visit — derive them, never write them down

A rule about *your* script: the harness films whatever you drive it through and has no
opinion about which screens those are. **The film must pass through every screen the change
touched, and that list has to be derived from the diff at film time.** A hand-written list is
correct once and quietly incomplete the next time somebody adds a field — and a screen
missing from the film looks exactly like a screen the change did not affect.

Derive it: changed components → the routes that render them, climbing template containment to
**every** routed ancestor. Two details, each a real bug rather than a precaution:

- **Climb *past* a routed ancestor, do not stop at the first one.** A changed `pet-list`
  resolved to `/pets` and missed `/owners/:id` entirely. A component can be both routed and
  embedded, and stopping at the first hit is how one of the two screens goes unfilmed.
- **Parse with the TypeScript compiler, not a regex.** It is already on the recorder's
  `NODE_PATH`. A regex over routing modules returns an empty list after somebody reformats
  them, and **an empty list is indistinguishable from "nothing changed"** — so the film
  silently covers nothing and reports success.

**A route the URL cannot fill is reported, never skipped.** An `@Input`-driven component in
an app without `withComponentInputBinding()` has no URL that reaches it; say so in the run
summary. A gap in the film's coverage is the one thing a reviewer cannot see for themselves.

Give a screen a handler only to make its beat better: a screen with none is still filmed. The
default has to be *filmed plainly*, because "no handler" must never quietly mean "not visited".

**The default beat must not assert a layout.** Wait for something every screen renders (the
first of `h1, h2, h3, th, label`), not for one tag. Demo 1's script waited for an `h2` on
every screen without a handler; petclinic's `/pets` is a routed pet card with no heading at
all, so the wait timed out, the screen was reported `FAILED to reach`, and the film exited 3
("the feature did not hold") over a feature that held on all five screens (2-4 Dec 2026).

## Every cue waits for what it asserts, before it says it

A `say()` is a claim about what is on screen, spoken over the frame and burnt into it. So the
element the claim is about has to be **waited for** first, and the cue has to be *missed*
rather than spoken when it never arrives:

```js
const vetColumn = page.locator("#visitsTable th").filter({hasText: /^Vet$/});
await vetColumn.waitFor();                       // ← the assertion
await say("The all-visits page carries the same column.", vetColumn);
```

Not a precaution — this is the failure the recorder cannot catch for you. `say()` takes the
element only to draw a spotlight, and a locator that matches nothing yields a null box: the
caption is spoken anyway, burnt over a screen that does not contain the thing it names, and
the film comes out looking like a normal demo. `waitFor()` is what turns that into a thrown
error; a handler that lets the error out is a screen this run **missed**, which is a fact the
reader can act on.

So the loop that drives the handlers catches per screen, collects the misses, and returns
`{ok: false}` when there are any:

```js
try { await handler(screen); visited.push(screen.route); }
catch (e) { missed.push(`${screen.route} (${e.message.split("\n")[0]})`); }
…
return {ok: missed.length === 0, note: `${visited.length}/${ordered.length} filmed`
        + (missed.length ? ` | FAILED to reach: ${missed.join("; ")}` : "")};
```

`FAILED to reach:` and `not filmable:` are read back out of the run's log by `run-steps.py`
into `assets/feature.verdict.json`, which the page draws as a red band over the player. Keep
the two labels — they are the handle between the script and the page.

## Environment

`NARRATION=off` films silently and
spreads the words across the cue at a reading rate; `NARRATION_VOICE` (any name from
`say -v '?'`) and `NARRATION_RATE` (0..1, default 0.5) pick the voice and its speed. All of
it is local: nothing about the change is sent to a TTS service.

Both halves are plain programs — `narrate-cue.py` over `tts-cue.swift`, then
`annotate-feature-video.py` over ffmpeg — so re-cutting the film costs CPU, not tokens. The
per-cue `.wav`s stay in `<out>.narration/` beside `<out>.raw.webm`.

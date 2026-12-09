#!/usr/bin/env python3
"""Serve .human-review/ on loopback and print the report's URL.

The guide is finished work that someone reads; `open review.html` hands it to
whatever the OS thinks owns .html — another application, on whatever desktop it
happens to live on, while the terminal that built it is inside an editor. Both of
VS Code's embedded browsers can show it instead, but neither will load a
`file://` URL: the Simple Browser's iframe is bound by a `frame-src *` CSP, and a
CSP wildcard does not cover non-network schemes, so a file URL renders as a blank
panel with no error. Serving the directory is what makes the report addressable.

The server is deliberately small and mortal:

- **loopback only.** The guide quotes source, names people from CODEOWNERS, and
  deep-links a working tree. It is not for the network.
- **it exits on its own.** `.human-review/` is a throwaway, and a static server
  left running until the next reboot is a worse artifact than the folder it
  serves. Idle for `--idle-minutes` and it is gone.
- **a second run reuses the first.** Re-rendering the report and re-serving it is
  the normal loop; each run leaving another listener behind is not.
- **the open page follows the build.** Re-rendering is the normal loop, and the
  page a reader is looking at is the *previous* render until somebody presses F5
  — which, for the twenty seconds before they do, is a report that quietly
  disagrees with the disk. The server watches the directory it serves and the
  page reloads itself once the writing has stopped. `--no-watch` turns it off.

It is also, since the action server, the thing that makes three of the page's buttons
*do* what they otherwise only describe. `/__run__` runs a command — but never a command
the page sent. The page sends an **id**; the command behind it was written into
`.human-review/.actions.json` by the build, out of the same content file the button was
rendered from. So the allowlist is not a list somebody has to remember to maintain: it is
the build's own record of what this page is allowed to ask for, and a page from another
build, a page out of the zip, or a page on GitHub Pages can ask for nothing at all.

`/__rerun__` is the one exception to that indirection, and it proves the rule rather than
bending it. It takes no id, because the command is not the page's to name: it is
`refresh-report.py` with the producers that need nothing up, which is what the **Rerun** in
the masthead asks for. A page read off disk has no button there at all — the probe below
says whether this server can honour one, and the button rises only when it does.

`/__rerun_ai__` is the same exception with the model's half in front of it — `rerun-model.py`
(`claude -p --model sonnet` over the matrix prompt), then the same refresh with
`--allow-model` — and it is a **second endpoint rather than a flag** on the first, because
the two are not the same offer. One is free and reproducible; the other buys a judgement at
several dollars, and a page that forgot to send a boolean would have bought it. They share
one lock: two refreshes over one directory collide whichever button started them.

That mortality is not in tension with running commands, because every action here is a
batch: `start-docker.sh up` exits once the stack answers, the drawio rerun exits once the
picture is redrawn. Nothing here supervises a daemon — the environment reaps itself.

Usage:
  serve-review.py .human-review                      # prints the base URL
  serve-review.py .human-review --page review.html   # prints the page URL
  serve-review.py .human-review --stop
  serve-review.py .human-review --no-watch           # no live reload
"""
import argparse, collections, functools, hashlib, http.server, json, os, re, secrets, shlex, shutil, socket, socketserver, subprocess, sys, threading, time, urllib.error, urllib.parse, urllib.request
from pathlib import Path, PurePosixPath

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from hrbuild.shared.forge import api_forge, is_comment_url, pull_root  # noqa: E402

MARKER = "/__human_review__"
OPEN = "/__open__"
OPEN_DIFF = "/__open_diff__"
RUN = "/__run__"
RUN_STATUS = "/__run_status__"
RERUN = "/__rerun__"
# The same verb with the model's half in front of it. A second endpoint rather than a flag
# on the first, because the two are not the same offer: one is free and reproducible and
# the other buys a judgement at several dollars, and a boolean in a request body is the
# wrong place for that difference to live — a page that forgot to send it would have bought
# something. They share the lock and nothing else.
RERUN_AI = "/__rerun_ai__"
WATCH = "/__watch__"
# Polled by the VSC badge beside `Served`: is a VS Code window on this checkout, and is the
# checkout on the commit this guide quotes? A poll, so — like WATCH — it does not count as
# somebody using the server.
EDITOR = "/__editor__"
# Pressing that badge: open VS Code on the reviewed checkout, or bring forward the window
# that already has it. The folder is the server's own ROOT, never one the page names, and
# nothing in git is touched — no checkout, no branch switch, whatever commit it is on.
EDITOR_OPEN = "/__editor_open__"
# Pressing the page's own path in the footer: show that file selected in Finder. The page
# names which of the files this server serves it is, and nothing outside that directory.
REVEAL = "/__reveal__"
# A package's or a Maven module's box on the Structure tab: show that folder selected in
# the Explorer of the VS Code window that has the checkout, and raise it. The page names
# the folder relative to the checkout; anything not a folder inside ROOT is refused.
REVEAL_FOLDER = "/__reveal_folder__"
# The Demo tab's Running DB link: put the running app's database into the checkout's
# IntelliJ project as a data source and show it in IntelliJ's Database view. What gets
# written comes from the last `demo-env-db` run this server made, never from the page.
OPEN_DB = "/__open_db__"
# The Review tab's *in IntelliJ* on the PR line: that pull request selected in IntelliJ's
# GitHub "Pull Requests" tool window, in the IntelliJ window that has this checkout. The page
# names the PR, a github.com pull URL and nothing else; the window comes from ROOT.
OPEN_PR = "/__open_pr__"
# The Sequence tab's Bruno button on a request arrow's panel: that request written into a
# Bruno collection under the checkout's `.human-review/bruno/`, and Bruno asked to open the
# collection. Bruno has no deep link to a request (its `bruno://` scheme only takes OAuth2
# callbacks), but on macOS it answers `open-file` on a folder by opening it as a collection.
OPEN_BRUNO = "/__open_bruno__"
# The red ■ beside `Served`: shut this server down now instead of waiting out
# `--idle-minutes`. The page that pressed it stays on screen, and falls back to static.
STOP = "/__stop__"
# The Demo tab's Start, while it runs: which containers its `docker compose up` has made,
# and how each one is doing. Read-only, polled once a second by the row's chips.
COMPOSE = "/__compose__"
# Which of the review's PR threads are resolved on GitHub now — resolved in the browser or
# from an IDE's PR panel (Victor, 20 Oct 2026). Polled by the Review tab, which strikes the
# card through; the answer is cached a few seconds so many tabs cost one `gh` call.
PR_THREADS = "/__pr_threads__"
PR_THREADS_TTL = 4.0

# The page asks "is there a review server here?" and a *wrong* yes is expensive: the demo
# published on GitHub Pages is https, so the protocol check this replaced said yes, and
# four hundred and seventy-seven editor handles fetched github.io, took a 404, and toasted
# "Could not open X.java" at a reader who had done nothing wrong. So the answer has to be
# something only this server can say. GitHub's 404 page is HTML and does not parse; a
# JSON body that parses but lacks this key is somebody else's server on :7654.
MARKER_KEY = "humanReview"

# Written by build-review-html.py next to review.html. Dot-prefixed to sit on the right
# side of a split this repository already makes: `publish-demo.sh` copies everything in a
# run directory that does *not* start with a dot, and the zip offered at the foot of the
# page is built from that copy. So the published demo and the download carry no manifest,
# which is not a tidiness preference — it is the property that makes "a page out of the
# zip can ask for nothing" true by construction rather than by remembering to exclude it.
ACTIONS_FILE = ".actions.json"

# The refresh program, beside us in the skill. The header's Rerun is the one command this
# server runs that the build did NOT declare, and deliberately so: the manifest is the
# build's record of what *this page* may ask for, while "rebuild yourself from the
# repository as it is now" is a property of being served at all. A page out of the zip
# cannot ask for it because there is nobody there to ask.
REFRESH = Path(__file__).resolve().parent / "refresh-report.py"

# The model half of the skill, spelt as a command — `claude -p --model sonnet` over the
# matrix prompt. Beside us for the same reason `refresh-report.py` is: a directory somebody
# copied out of a run has no skill behind it, and the honest answer there is no button.
MODEL_STEP = Path(__file__).resolve().parent / "rerun-model.py"

# The id that rerun's Run wears in RUNS, so a second click can find the first one. Dunder
# so it can never collide with an action name out of a manifest.
RERUN_ACTION = "__rerun__"
RERUN_AI_ACTION = "__rerun_ai__"
# Run what takes long (`--force`), then rebuild: the Tests tab's ↺⏳ (`__rerun_tests__:
# requirements`, its suites) and the masthead's (`__rerun_tests__`, every slow producer).
# Free, so both ride `/__rerun__` with `mode: "tests"` — the same lock and the same reload
# hold — and neither is reachable through `/__run__`.
RERUN_TESTS_ACTION = "__rerun_tests__"
# The Tests tab's 🧬 Mutagent pair (`tabs/tests.py:declare_mutagent`), narrowed like the
# others (`…:requirements`): AI writes mutants of the PR's code — paid, so it comes through
# `/__rerun_ai__` with `mode: "mutagent"`, behind the spend dialog and never joined in
# silence — and a free, slow press runs each mutant's tests, through `/__rerun__` with the
# same mode. Both share the one lock: a mutant run beside a rebuild would rebuild over it.
MUTAGENT_ACTION = "__mutagent__"
MUTAGENT_RUN_ACTION = "__mutagent_run__"

# Both reruns, for the one question every guard here asks: "is a rerun already going?" One
# tuple rather than two comparisons, because the lock is shared and a second membership
# test added in one of the three places that ask would be a lock with a hole in it.
RERUN_ACTIONS = (RERUN_ACTION, RERUN_AI_ACTION, RERUN_TESTS_ACTION, MUTAGENT_ACTION,
                 MUTAGENT_RUN_ACTION)
#: The paid ones among them: a run of either is "a paid run" to the page's status probe.
PAID_ACTIONS = (RERUN_AI_ACTION, MUTAGENT_ACTION)

# What the paid reruns on this page have actually cost, written by `rerun-model.py` after
# each run. Beside the page and dot-prefixed like the manifest, so it never travels in the
# zip: it is a record of this machine's spending, not a fact about the branch.
MODEL_RUNS_FILE = ".model-runs.json"

# What the button says when the ledger is empty. A range and not a number, because a number
# with nothing behind it is a promise — and the one that was there, "~$5 on Sonnet", was
# wrong in the direction that matters: three real runs on this page came in at $4.00, $8.09
# and $10.63, so a reader who budgeted for the label was out by a factor of two.
PRICE_UNKNOWN = "~$5\u2013$10"
PRICE_SAMPLE = 5

# The Demo tab's 🤖 has its own program (`rerun-film.py`) and so its own ledger: a film
# script is a smaller piece of work than the matrix and its catalogue, and an average over
# the two would be the right price for neither. Its fallback is a range for the same reason
# the matrix's is — and it is a guess until the first run writes the ledger.
FILM_RUNS_FILE = ".film-runs.json"
FILM_PRICE_UNKNOWN = "~$1\u2013$3"

#: Every priced paid press, `{kind: (ledger, fallback)}` — the kinds are the build's
#: (`actions.PRICED`, worn on the button as `data-price`; absent means `model`).
PRICED_RUNS = {"model": (MODEL_RUNS_FILE, PRICE_UNKNOWN),
               "film": (FILM_RUNS_FILE, FILM_PRICE_UNKNOWN),
               # One no-tools call over the claims and the changed files: cents, not dollars.
               "mutagent": (".mutagent-runs.json", "~$0.10–$0.50"),
               # The re-review (`rerun-review.py`), a whole /code-review pass.
               "review": (".review-runs.json", "~$15–$40")}


def _program(name: str):
    """One of the paid programs beside this file, loaded once, to ask it which model it
    runs on. None when it is not there or will not load: the button then names no model."""
    if name not in _PROGRAMS:
        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location(
                "hr_serve_" + re.sub(r"\W", "_", name), Path(__file__).resolve().parent / name)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _PROGRAMS[name] = mod
        except Exception:              # noqa: BLE001 - no program, no model named
            _PROGRAMS[name] = None
    return _PROGRAMS[name]


_PROGRAMS: dict = {}


def rerun_model(kind: str, repo_root=None) -> str:
    """The model alias a press of that paid button WILL run on (`sonnet`, `opus`), asked of
    the program that makes the choice — its own setting, environment and, for the pairing,
    the repository's `human-review.json` — never a name typed here or into the markup.
    The presses are spawned by this process, so its environment is theirs. `""` when the
    program cannot say."""
    try:
        if kind == "model":
            root = Path(repo_root) if repo_root else Path.cwd()
            return str(_program("rerun-model.py").mapping_model(
                config=root / "human-review.json"))
        if kind == "film":
            return str(_program("rerun-model.py").MODEL)
        if kind == "mutagent":
            return str(_program("mutagent.py").MODEL)
        if kind == "review":
            return str(_program("rerun-review.py").MODEL)
    except Exception:                  # noqa: BLE001
        pass
    return ""


def _alias_name(alias: str) -> str:
    alias = str(alias or "").strip()
    return alias[:1].upper() + alias[1:]


def price_estimate(served_root, ledger: str = MODEL_RUNS_FILE,
                   unknown: str = PRICE_UNKNOWN, *, will: str = "") -> dict:
    """`{"text", "last", "n"}` — what to tell a reader before they spend.

    `will` is the alias the next press runs on (`rerun_model`). With it the answer's
    `model` is the model of the NEXT run: the last run's own name and version when that
    run was on the same alias (`Sonnet 5.5`), else the alias (`Haiku`) with the last run's
    in `lastModel`, so the button can say "with Haiku (last run: $0.19 on Sonnet 5.5)".
    With no run yet it is the alias alone: the estimate still names what it would run on.

    Derived from what this page's own paid runs cost, not from a constant somebody typed
    once. The average of the last few, because the spread is real: the same branch costs
    more on a day the matrix has more tests to map, and a single last-run figure would
    swing the label by a factor of two between two presses.

    `last` rides along separately and goes in the confirmation dialog rather than in the
    hover. An average is what a reader budgets with; the last real invoice is what makes
    them believe the average, and it belongs at the point of deciding rather than on a
    tooltip they may never open.

    No ledger, an unreadable one, or one with no costs in it yields the range and `n: 0`.
    A ledger that cannot be read is not an error here: it is a page nobody has spent money
    on yet, which is also what it looks like from outside.
    """
    try:
        doc = json.loads((Path(served_root) / ledger).read_text(encoding="utf-8"))
        runs = doc["runs"] if isinstance(doc, dict) else doc
        runs = [r for r in runs
                if isinstance(r, dict) and isinstance(r.get("cost"), (int, float))
                and float(r["cost"]) > 0]
    except Exception:
        runs = []
    # Only this branch's runs, on the model the newest of them used. The ledger lives in
    # `.human-review/`, which outlives a branch: eval run 8's chip quoted "~$0.16 on
    # Sonnet" out of a row written two hours before the branch forked, over a Haiku run.
    since, branch = _branch_scope(served_root)
    runs = [r for r in runs
            if (not r.get("branch") or not branch or r["branch"] == branch)
            and (since is None or (_stamp(r.get("when")) or since) >= since)]
    model = str(runs[-1].get("model") or "") if runs else ""
    if model:
        runs = [r for r in runs if str(r.get("model") or "") == model]
    costs = [float(r["cost"]) for r in runs]
    if not costs:
        out = {"text": unknown, "last": None, "n": 0}
        if will:
            out["model"] = _alias_name(will)
        return out
    recent = costs[-PRICE_SAMPLE:]
    out = {"text": f"~${sum(recent) / len(recent):.2f}", "last": round(costs[-1], 2),
           "n": len(recent)}
    name = _model_name(runs[-1])
    if name:
        out["model"] = name
    if will and model and will.strip().lower() != model.strip().lower():
        out["model"] = _alias_name(will)
        if name:
            out["lastModel"] = name
    elif will and not name:
        out["model"] = _alias_name(will)
    return out


def _stamp(raw):
    try:
        import datetime as _dt
        t = _dt.datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        return t if t.tzinfo else t.replace(tzinfo=_dt.timezone.utc)
    except (TypeError, ValueError):
        return None


def _branch_scope(served_root):
    """`(since, branch)`: when HEAD's branch forked from the review's base — the earlier of
    the base commit's time and the oldest author date after it — and its name. The base is
    the one the review recorded (`review-commits.json`, `review/state.json`): `origin/main`
    can sit days behind it. `(None, "")` when git or the base cannot say."""
    import datetime as _dt
    root = Path(served_root)
    base = None
    for name in ("review-commits.json", "review/state.json"):
        try:
            base = json.loads((root / name).read_text(encoding="utf-8")).get("base")
        except (OSError, ValueError, AttributeError):
            continue
        if base:
            break
    repo = git_root(root)
    if repo is None:
        return None, ""

    def run(*args):
        out = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
        return out.stdout.strip() if out.returncode == 0 else ""
    branch = run("rev-parse", "--abbrev-ref", "HEAD")
    if not base or not REF_RE.match(base):
        return None, branch
    secs = run("log", "-1", "--format=%ct", base).split()
    secs += run("log", "--format=%at", f"{base}..HEAD").split()
    secs = [int(x) for x in secs if x.isdigit()]
    since = _dt.datetime.fromtimestamp(min(secs), _dt.timezone.utc) if secs else None
    return since, branch


_MODEL_ID = re.compile(r"claude-(?P<fam>[a-z]+)-(?P<major>\d+)(?:-(?P<minor>\d{1,2}))?(?=$|[-@\[])")


def _model_name(run) -> str:
    """`Haiku 4.5` from the CLI's own model id when the run kept it, else the alias it
    was asked for (`haiku` → `Haiku`)."""
    for mid in (run.get("models") or {}) if isinstance(run.get("models"), dict) else ():
        hit = _MODEL_ID.match(str(mid))
        if hit:
            return (f"{hit['fam'].capitalize()} {hit['major']}"
                    + (f".{hit['minor']}" if hit["minor"] else ""))
    alias = str(run.get("model") or "").strip()
    return alias[:1].upper() + alias[1:] if alias else ""

# A ref, and nothing that could be a flag or a second argument. `git show` is invoked
# without a shell, so this is not about quoting — it is about `--upload-pack=…` and
# friends arriving from a query string. Hence the first character: a ref may not open with
# `-`, which is the whole of the attack this guards.
#
# It used to be `[0-9a-fA-F]{7,40}` — a raw sha and nothing else. But the base every
# snippet on the page is written against is `origin/main` (HUMAN_REVIEW_DIFF_BASE), so
# every editor handle in the report hit this and came back "Not a usable git ref": the
# page's most-clicked button, refused by the one check that was supposed to let it
# through. A name is not less safe than a sha here — it is resolved through git before it
# reaches anything, and a name git cannot resolve is refused exactly as before.
REF_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._/+^~{}-]{0,100}$")


def resolve_ref(base):
    """`origin/main`, `HEAD^`, a sha — to the commit it names, or None.

    Asked of git rather than pattern-matched, because "does this ref exist in this
    checkout?" is not a question a regex can answer, and the answer is what the rest of
    the diff is built from: the resolved sha names the before-image on disk, so a name
    that moved between two clicks cannot leave two different files wearing one label."""
    if ROOT is None or not REF_RE.match(base or ""):
        return None
    out = subprocess.run(
        ["git", "-C", str(ROOT), "rev-parse", "--verify", "--quiet", f"{base}^{{commit}}"],
        capture_output=True, text=True)
    return out.stdout.strip() or None

# Everything the server will open must live under here — the repository the guide is
# about. A loopback endpoint that opens any path in the editor is a wider door than this
# needs, and the guide only ever references its own working tree.
ROOT = None


def git_root(start):
    try:
        out = subprocess.run(["git", "-C", str(start), "rev-parse", "--show-toplevel"],
                             capture_output=True, text=True, timeout=5)
        return Path(out.stdout.strip()) if out.returncode == 0 else None
    except Exception:
        return None


#: Where VS Code windows publish their bridge (`vscode-<pid>.json`: port and token): the
#: Human Review extension's own registry (vscode-extension/ in this repo) first, then
#: victor-vsc's, where the bridge was born and which still carries it.
BRIDGE_REGISTRIES = (Path(".human-review") / "ide", Path(".walkie-talkie") / "ide")

#: The editors a bridge can belong to, by the `app` its registry file is named after and its
#: /ping answers with, and what the page calls each. IntelliJ's plugin (intellij-plugin/ in
#: this repo) speaks the VS Code extension's protocol, as `idea-<pid>.json`; its one process
#: hosts every IntelliJ window, so its /ping lists the roots of every open project. VS Code
#: first: a VS Code window and an IntelliJ project with an equal claim on a path is a tie,
#: and a reader who asked for neither gets what they always got.
IDES = {"vscode": "VS Code", "idea": "IntelliJ"}


def app_of(info) -> str:
    """Which editor a /ping answer is from. A bridge too old to say is VS Code's: it was the
    only one there was."""
    return (info or {}).get("app") or "vscode"


def wanted_ide(raw) -> str | None:
    """The `ide` a request asked for, or None for anything that is not one of `IDES` — and
    None is today's routing exactly, VS Code windows only."""
    return raw if raw in IDES else None


def bridge_files():
    """Every bridge registry entry, the extension's own first. One file name is one extension
    host, so a window running both extensions is asked once, through the extension's entry.
    VS Code's before IntelliJ's in each registry, so routing ties break the way they always
    did (`IDES`)."""
    seen = set()
    for rel in BRIDGE_REGISTRIES:
        for app in IDES:
            for f in sorted((Path.home() / rel).glob(f"{app}-*.json")):
                if f.name not in seen:
                    seen.add(f.name)
                    yield f


def owning_windows(target: Path):
    """The VS Code windows whose workspace folders contain `target`, best claim first.

    Each window's extension host publishes {port, token} (`bridge_files`) and
    answers /ping with the absolute paths of its workspace folders. We pick by longest
    matching prefix, so a window opened on the checkout beats one opened on the directory
    above it — the deeper folder is the more specific claim on the path.

    Selecting by *name* (what this used to do) is the bug this replaces. A name is not an
    address: two checkouts of the same project are both called `petclinic`, and handing a
    file to the wrong one opens the right absolute path inside a window belonging to
    another tree — where the `path:line` reference beside it, pasted into Quick Open,
    resolves to the same relative path with different content. Nothing errors; the reader
    just reads the wrong file.

    A registry file is a claim, not a fact — a window that crashed never got to delete its
    own. So an entry is trusted only once the process it names answers on its port with
    our token. An entry whose port is *refused* is deleted, that being proof the window is
    gone; a timeout proves nothing and deletes nothing, because unplugging a live window
    from the bridge would cost it until its next activation."""
    ranked = []
    for f in bridge_files():
        try:
            entry = json.loads(f.read_text())
            ping = urllib.request.Request(
                f"http://127.0.0.1:{entry['port']}/ping", headers={"x-relay-token": entry["token"]})
            info = json.load(urllib.request.urlopen(ping, timeout=2))
        except urllib.error.URLError as e:
            if isinstance(e.reason, ConnectionRefusedError):
                f.unlink(missing_ok=True)
            continue
        except Exception:
            continue
        if not info.get("ok") or info.get("app") not in IDES:
            continue
        # Older builds of the bridge only publish the first folder's *name*. Falling back
        # to it keeps them working — worse routing, not none — while a current build wins
        # on the prefix score below.
        best = 0
        for folder in info.get("folders") or []:
            for spelling in (folder.get("path"), folder.get("realPath")):
                # A checkout reached through a symlink is one tree under two names, and
                # which one we hold is an accident of how the path was computed.
                if not spelling:
                    continue
                root = Path(spelling)
                if target == root or root in target.parents:
                    best = max(best, len(str(root)))
        if not best and not info.get("folders") and ROOT and info.get("folder") == ROOT.name:
            best = 1
        if best:
            ranked.append((best, entry, info))
    ranked.sort(key=lambda t: -t[0])
    return [(e, i) for _, e, i in ranked]


def windows_of(app: str, target: Path):
    """`owning_windows`, only the ones of editor `app`. Every route but the choice itself
    goes through here, so a request that named no IDE (`app` "vscode") reaches exactly the
    windows it reached before IntelliJ had a bridge."""
    return [(e, i) for e, i in owning_windows(target) if app_of(i) == app]


def pick_ide(ide: str | None, *targets: Path) -> tuple[str, bool]:
    """`(app, fell_back)`: the editor a click the page aimed at `ide` goes to.

    Always the one the reader chose: its bridge opens a file no window of it has yet, so
    there is nothing to rescue by sending the click to the other editor (Victor, 20 Oct 2026:
    IntelliJ connected, and a click opened VS Code — "do you want to route them to VSC?").
    `fell_back` stays in the shape for the callers and the page, and is never true now.
    No `ide` asks nothing of the bridges: VS Code, as before."""
    if ide not in IDES:
        return "vscode", False
    return ide, False


def os_open_url(app: str, path, line) -> str:
    """What `open` is handed when no bridge took the click: each editor's own scheme. Both
    route to the window that has the file's project, or open one."""
    if app == "idea":
        return "idea://open?" + urllib.parse.urlencode({"file": str(path), "line": line})
    return f"vscode://file/{path}:{line}:1"


# The longest `path:from-to` a click may ask the editor to select and fade the rest around.
# A range wider than this is a whole file in all but name; it opens at its first line.
MAX_SPAN = 2000


def line_span(q: dict) -> tuple[int, int | None]:
    """`(line, endLine)` from a click's query: `line` defaulting to 1, `endLine` only for a
    real range — a positive int past `line`, no wider than `MAX_SPAN` lines. Anything else
    drops the end and keeps the line, because a malformed range is still a good line."""
    def num(key):
        raw = (q.get(key) or [""])[0]
        return int(raw) if raw.isdigit() and int(raw) > 0 else None
    line = num("line") or 1
    end = num("endLine")
    if end is None or end <= line or end - line + 1 > MAX_SPAN:
        return line, None
    return line, end


def comment_aim(q: dict, line: int) -> dict:
    """The PR comment thread a click asks the editor to bring up, as `open_in_editor` /
    `review_open` keyword arguments: `{"comment": True}`, plus `comment_line` when GitHub
    anchored the thread on another line than the reference starts on, and `comment_url`,
    the comment on GitHub — what IntelliJ offers to open, since it cannot expand the thread
    in the file. Empty for anything but an explicit `comment=1`/`true`; a malformed
    `commentLine` is dropped, not guessed — the bridge then looks on the reference's own
    first line — and so is a `commentUrl` that is not a GitHub pull request's."""
    if (q.get("comment") or [""])[0] not in ("1", "true"):
        return {}
    raw = (q.get("commentLine") or [""])[0]
    at = int(raw) if raw.isdigit() and int(raw) > 0 else None
    url = (q.get("commentUrl") or [""])[0]
    return {"comment": True, **({"comment_line": at} if at and at != line else {}),
            **({"comment_url": url} if is_comment_url(url) else {})}


def _comment_fields(comment, comment_line, comment_url=None):
    """What the bridge is sent for a comment: nothing unless asked, so a bridge too old to
    know it gets the request it always did."""
    if not comment:
        return {}
    return {"comment": True, **({"commentLine": comment_line} if comment_line else {}),
            **({"commentUrl": comment_url} if comment_url else {})}


def open_in_editor(path, line, end_line=None, comment=False, comment_line=None, app="vscode",
                   comment_url=None):
    """Land the reader in the class. Through the VS Code window that has this file's
    folder open where the bridge is installed, and through the OS otherwise. `app` "idea"
    is the same through IntelliJ's (`pick_ide` chose it): one route, two editors.

    `end_line` makes it a range: the bridge selects `line..end_line`, highlights it and
    fades the rest until the reader moves. Sent only when there is one, so a bridge too
    old to know it still gets the request it always did. The OS route cannot carry it.

    `comment` asks the bridge to bring up the PR comment thread on the reference too —
    expanded and focused, on `comment_line` when GitHub anchored it on another line than
    `line` — so the reader can reply or resolve it right there. `comment_url`, the comment on
    GitHub, is what IntelliJ offers to open instead: it has no API to expand the thread.

    The page cannot do this itself: its references are `vscode://file/...` links, and the
    embedded browser's iframe is sandboxed under a `frame-src *` CSP, so a webview cannot
    hand a custom scheme to the OS — the click does nothing whatever the anchor says. It
    *can* fetch its own origin, which is how the request gets here."""
    target = Path(path)
    try:
        resolved = target.resolve()
    except OSError:
        resolved = target
    for candidate in (target, resolved):
        for entry, info in windows_of(app, candidate):
            try:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{entry['port']}/open-file", method="POST",
                    # `focus`: showTextDocument moves the caret inside that window but
                    # leaves the window itself behind the browser the click came from.
                    # Measured — the file opened and the frontmost app never changed, so
                    # the click read as a no-op and the file waited to be found by
                    # accident. The bridge raises the window natively.
                    data=json.dumps({"path": str(path), "line": line, "focus": True,
                                     **({"endLine": end_line} if end_line else {}),
                                     **_comment_fields(comment, comment_line, comment_url)}).encode(),
                    headers={"x-relay-token": entry["token"], "Content-Type": "application/json"})
                # A comment adds the bridge's wait for the PR extension's threads (≤ ~2 s).
                urllib.request.urlopen(req, timeout=8 if comment else 5).read()
                return "relay"
            except Exception:
                continue
        if resolved == target:
            break
    # Nobody owns it, or the owner would not take it: hand it to the OS. VS Code 1.135
    # routes `vscode://file/<abs>` to the window whose workspace contains the path and
    # raises it — measured, across three windows on three checkouts of one project — so
    # this is a good fallback, not a bad one. It degrades to the last-active window only
    # when no window owns the path at all, which is also the one case nothing better
    # exists. IntelliJ's `idea://open` does the same for a project it has.
    subprocess.run(["open", os_open_url(app, path, line)], capture_output=True)
    return "os"


def review_open(path, line, sha, root, branch, end_line=None, comment=False, comment_line=None,
                app="vscode", comment_url=None):
    """Ask the editor bridge to open `path` in a window holding the *reviewed* version of it.

    Any window will do as the one asked: the extension compares the file at each window's
    HEAD with the blob at `sha` and hands the click to a window that matches, or refuses
    with a sentence and a prompt for an agent (409). Returns `(status, body)` from the first
    window that answers, or None when no bridge is listening — then the caller opens the file
    the way it always has, because without the bridge there is nothing to check against.

    Only `app`'s bridges are asked. One that does not have the route yet — IntelliJ's answers
    501 — is passed over like one too old to know it (404), so the caller's plain open-file
    lands in *that* editor rather than the click switching IDE behind the reader's back."""
    payload = json.dumps({"file": str(path), "line": line, "sha": sha, "root": root,
                          "branch": branch,
                          **({"endLine": end_line} if end_line else {}),
                          **_comment_fields(comment, comment_line, comment_url)}).encode()
    for f in bridge_files():
        if not f.name.startswith(f"{app}-"):
            continue
        try:
            entry = json.loads(f.read_text())
            req = urllib.request.Request(
                f"http://127.0.0.1:{entry['port']}/review-open", method="POST", data=payload,
                headers={"x-relay-token": entry["token"], "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            # 404: a bridge too old to know the route — the next window may be newer.
            # 501: one that does not do it yet (IntelliJ's) — the same, as far as we care.
            if e.code in (404, 501):
                continue
            return e.code, e.read()
        except Exception:
            continue
    return None


def refused_blind(answer, path, sha, root, app="vscode") -> bool:
    """Whether a bridge's "no window is on this commit" is contradicted by the facts: `app`
    has a window owning `path`, and the file at `root`'s HEAD is the blob at `sha`.

    A bridge decides by running git, and an IntelliJ can lose that without a word. Toolbox
    updated one on disk while it ran (5 Nov 2026): its JVM still spawns through
    `lib/jspawnhelper`, now a newer JDK's, so every process start failed the version check,
    every git answer came back empty, and each click read "No open IntelliJ window is on this
    commit" with that window open on that commit. This process can still run git, and opening
    a file needs none, so the click goes through here; a refusal that is true stays one."""
    status, body = answer
    if status != 409 and status != 503:
        return False
    try:
        said = json.loads(body or b"{}")
    except ValueError:
        return False
    if not isinstance(said, dict) or said.get("error") not in ("no-window", "cannot-run-git"):
        return False
    try:
        rel = Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
    except (OSError, ValueError):
        return False
    want = _git(root, "rev-parse", "--verify", "--quiet", f"{sha}:{rel}")
    return bool(want) and want == _git(root, "rev-parse", "--verify", "--quiet", f"HEAD:{rel}") \
        and bool(windows_of(app, Path(path)) or windows_of(app, Path(path).resolve()))


def untracked(root, path) -> bool:
    """Whether `root` is a checkout and git does not track `path` in it — a generated or
    ignored file, which has no version at any commit for a bridge to compare. Outside a
    checkout this says nothing (False): the bridge decides, as it always did."""
    return bool(root) and bool(_git(root, "rev-parse", "--git-dir")) \
        and not _git(root, "ls-files", "--", str(path))


def _git(cwd, *args) -> str:
    try:
        r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True,
                           timeout=5)
    except Exception:
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def _pings(timeout=1.5):
    """(registry entry, /ping answer) for every editor window whose bridge answers — VS
    Code's and IntelliJ's; the caller keeps the ones it is about (`app_of`)."""
    out = []
    for f in bridge_files():
        try:
            entry = json.loads(f.read_text())
            req = urllib.request.Request(f"http://127.0.0.1:{entry['port']}/ping",
                                         headers={"x-relay-token": entry["token"]})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                ping = json.loads(r.read())
        except Exception:
            continue
        if ping.get("ok") and ping.get("app") in IDES:
            out.append((entry, ping))
    return out


def connected_ides(pings, spellings) -> list[dict]:
    """The editors with a window on this checkout, for the page's IDE picker: one entry per
    editor however many of its windows claim it, VS Code first. `label` is the product's
    own name where its bridge says one ("IntelliJ IDEA"); `focused`, whether one of those
    windows is the frontmost app's."""
    out = {}
    for _entry, ping in pings:
        if not _claim(ping.get("folders") or [], spellings):
            continue
        app = app_of(ping)
        had = out.get(app)
        out[app] = {"app": app, "label": ping.get("ide") or IDES[app],
                    "focused": bool(ping.get("focused")) or bool(had and had["focused"])}
    return [out[a] for a in IDES if a in out]


def _claim(folders, spellings) -> int:
    """How specifically a window's folders claim a checkout: the length of the deepest
    folder that *is* it or sits above it (~/workspace), 0 when none does. Both spellings
    of each side, because a checkout reached through a symlink is one tree under two names."""
    best = 0
    for f in folders:
        for p in (f.get("path"), f.get("realPath")):
            if p and any((s + "/").startswith(p.rstrip("/") + "/") for s in spellings if s):
                best = max(best, len(p))
    return best


def checkout_prompt(root, sha, branch) -> str:
    """What to paste to a coding agent so `root` holds the reviewed commit. Words only: the
    server and the editor never move a checkout themselves."""
    what = f"branch {branch} at {sha}" if branch else f"commit {sha}"
    return (f"In {root}, check out {what} (stash or commit local changes first if any; "
            "don't discard them), then confirm with git status.")


def editor_state(sha, root, branch, ide=None) -> dict:
    """Is there a VS Code window on *this checkout*, and is the checkout on the reviewed
    commit? Three colours, and they are the three things a press on the badge will do:

    `on`: a window has `root` open and HEAD is the reviewed commit — the press brings that
    window to the front.
    `near`: a window has `root` open but it is on another branch, or behind/ahead — the
    press brings it forward and offers a prompt (`prompt`) to check the commit out.
    `off`: no window has `root` — the press opens VS Code on it.

    "Has it open" means a workspace folder that is the checkout or a directory above it,
    the same claim `owning_windows` routes clicks by. It used to be "any window on any
    checkout at this sha", which is a fact about links, not about the press: a window on
    another clone at the same commit turned the badge green, the press then asked VS Code
    for `root`, and VS Code — which only reuses a window whose folder *is* that path —
    opened a new one. Other checkouts on the reviewed commit are still named in the tip,
    because a file:line click does reach them.

    `checkout` is where `root` is now and `reviewed` what the page quotes, so the page can
    say both without asking again. Read with git here, not from the windows: a badge that
    polls must not cost a window a round of git calls every few seconds.

    `ide` "idea" asks all of it of IntelliJ's windows instead, in tips that name IntelliJ.
    Whichever is asked, `ides` lists every editor with a window on the checkout
    (`connected_ides`): the page offers a choice between those and no others."""
    every = _pings()
    app = wanted_ide(ide) or "vscode"
    pings = [(e, p) for e, p in every if app_of(p) == app]
    ed = IDES[app]
    root = root or ""
    real = os.path.realpath(root) if root else ""
    head = _git(root, "rev-parse", "HEAD") if root else ""
    on = (_git(root, "branch", "--show-current") or "detached") if head else ""
    at = bool(head and sha and head.startswith(sha))
    rel = ""
    if head and sha and not at:
        if subprocess.run(["git", "-C", root, "merge-base", "--is-ancestor", head, sha],
                          capture_output=True).returncode == 0:
            rel = "behind the reviewed commit"
        elif subprocess.run(["git", "-C", root, "merge-base", "--is-ancestor", sha, head],
                            capture_output=True).returncode == 0:
            rel = "ahead of the reviewed commit"
    prompt = checkout_prompt(root, sha, branch) if head and sha and not at else None
    where = f"{on} @ {head[:8]}" + (f", {rel}" if rel else "")
    wanted = f"{branch + ' @ ' if branch else ''}{sha[:8]}"
    facts = {"checkout": {"path": root, "branch": on, "head": head},
             "reviewed": {"branch": branch, "sha": sha}, "prompt": prompt,
             "note": (f"This checkout is on {where}, not the reviewed {wanted}."
                      if prompt else None),
             "ides": connected_ides(every, (root, real))}
    # Two lines, the press first: what a click does is the question a hover is asked, so
    # it is the first line, in Victor's words, and the state behind the colour is the
    # second (editor.js sets the first line apart). It was one paragraph — "No VS Code
    # window has /Users/…/petclinic-pr-owner-grid-paginated open. Open: nothing in a git
    # checkout. Click: open this checkout in VS Code." — with the click at its far end.
    folder = Path(root).name if root else "this checkout"
    open_here = f"Click to open a new {ed} in {folder}"
    if not pings:
        what = ("plugin installed in IntelliJ" if app == "idea"
                else "extension (victor-rentea.human-review) installed")
        return {"state": "off", "window": None, **facts,
                "tip": f"{open_here}\nNo {ed} window answers: is the Human Review {what}?"}
    holder, claim = None, 0
    for _entry, ping in pings:
        c = _claim(ping.get("folders") or [], (root, real))
        if c > claim:
            holder, claim = ping, c
    name = holder and (holder.get("folder") or Path(root).name)
    if holder and at:
        return {"state": "on", "window": name, **facts,
                "tip": f"Click to bring {ed} window {name} to the front\n"
                       f"On the reviewed commit ({on} @ {head[:8]})."}
    if holder:
        return {"state": "near", "window": name, **facts,
                "tip": f"Click to bring {ed} window {name} to the front and get a "
                       f"prompt to check out {wanted}\nIt is on {where}: links open only "
                       "files unchanged since."}
    # No window on the checkout. Say what *is* open, and which of it a link still reaches.
    seen, there = [], []
    for _entry, ping in pings:
        for f in ping.get("folders") or []:
            d = f.get("realPath") or f.get("path") or ""
            top = d and _git(d, "rev-parse", "--show-toplevel")
            if not top:
                continue
            h = _git(top, "rev-parse", "HEAD")
            label = f"{f.get('name') or Path(top).name} " \
                    f"({_git(top, 'branch', '--show-current') or 'detached'} @ {h[:8] or '?'})"
            if label not in seen:
                seen.append(label)
            if h and sha and h.startswith(sha):
                there.append(f.get("name") or Path(top).name)
    state = f"Open now: {', '.join(seen) if seen else 'nothing in a git checkout'}."
    if there:
        state += f" Links still open in {', '.join(there)}, on the reviewed commit."
    if prompt:
        state += f"\nCheckout: {where} — the click also offers a prompt to check out {sha[:8]}."
    return {"state": "off", "window": None, **facts, "tip": f"{open_here}\n{state}"}


def focus_window(entry) -> bool:
    """Ask one window's bridge to raise itself — `workbench.action.focusWindow`, the same
    native raise `/open-file` does after showing a file. False from a bridge too old to
    allow it (400), or one that does not answer."""
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{entry['port']}/command?id=workbench.action.focusWindow",
            method="POST", data=b"", headers={"x-relay-token": entry["token"]})
        return bool(json.loads(urllib.request.urlopen(req, timeout=3).read() or b"{}").get("ok"))
    except Exception:
        return False


def _launch(folder, app="vscode") -> None:
    """`open -a`, not `code`: without VSCODE_IPC_HOOK_CLI the CLI can start a second VS Code
    instead of a window in the running one. IntelliJ takes a folder the same way, as a
    project — the one it has open already if it has, a new one if not."""
    subprocess.Popen(["open", "-a", LAUNCH_AS[app], str(folder)],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


#: The application `open -a` starts for each editor.
LAUNCH_AS = {"vscode": "Visual Studio Code", "idea": "IntelliJ IDEA"}


def _launch_in(app, folder) -> None:
    """`_launch`, with the editor named only when it is not VS Code — the call a request
    with no `ide` makes is the one it always made."""
    if app == "vscode":
        _launch(folder)
    else:
        _launch(folder, app)


def open_editor(root: Path, app="vscode") -> dict:
    """Bring forward the VS Code window that has `root` open, or open one on it.

    Through the window itself when one has it: `open -a <root>` reaches VS Code as a Finder
    "open this", which prefers a new window and reuses one only when its folder is exactly
    `root` — so a window opened on ~/workspace, or on a multi-root workspace holding the
    checkout, got a duplicate beside it. The bridge knows which window it is and raises it.
    A bridge from before it allowed that gets `open -a` on the folder *it* reports, the one
    spelling VS Code matches to that window. Nothing in git is touched either way.

    `app` "idea": the same of IntelliJ — its plugin takes the same focus command."""
    root = Path(root)
    for candidate in dict.fromkeys((root, root.resolve())):
        for entry, info in windows_of(app, candidate):
            name = info.get("folder") or root.name
            if focus_window(entry):
                return {"how": "focused", "window": name}
            folders = info.get("folders") or []
            if len(folders) == 1 and folders[0].get("path"):
                _launch_in(app, folders[0]["path"])
                return {"how": "focused", "window": name}
    _launch_in(app, root)
    return {"how": "opened", "window": None}


def checkout_folder(root, rel):
    """`(as spelt, resolved)` for the folder `rel` names inside the checkout `root`, or
    None. Relative, no `..` and no backslash before anything touches the disk; then
    resolved, so a symlink out of the checkout is refused too, and it has to be a folder."""
    if root is None or not isinstance(rel, str) or not rel.strip() or "\x00" in rel \
            or "\\" in rel:
        return None
    pure = PurePosixPath(rel)
    if pure.is_absolute() or ".." in pure.parts or rel.startswith("~"):
        return None
    base = Path(root).resolve()
    spelt = Path(root) / pure
    try:
        target = spelt.resolve()
    except OSError:
        return None
    if not (target == base or target.is_relative_to(base)) or not target.is_dir():
        return None
    return spelt, target


def reveal_folder(spelt: Path, target: Path, app="vscode") -> dict | None:
    """Show `target` selected in the Explorer of the window that owns it, and raise that
    window. Both spellings, because the bridge takes the uri only inside one of *its*
    folders, and a window opened through a symlink holds the other one.

    `revealed`, or `focused` when the window's bridge is too old to take a uri (it still
    comes forward); None when no window has the checkout. `app` "idea" asks IntelliJ's
    Project view, through the same command id its plugin answers to."""
    for candidate in dict.fromkeys((spelt, target)):
        for entry, info in windows_of(app, candidate):
            name = info.get("folder") or candidate.name
            query = urllib.parse.urlencode({"id": "revealInExplorer", "uri": candidate.as_uri()})
            try:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{entry['port']}/command?{query}", method="POST",
                    data=b"", headers={"x-relay-token": entry["token"]})
                ok = json.loads(urllib.request.urlopen(req, timeout=5).read() or b"{}").get("ok")
            except Exception:
                ok = False
            if ok:
                focus_window(entry)
                return {"how": "revealed", "window": name}
            if focus_window(entry):
                return {"how": "focused", "window": name}
    return None


#: The data source the Running DB link writes, one per checkout: re-pressed, it is updated
#: in place (a new Start means a new port), never duplicated.
DB_SOURCE_NAME = "Running DB (human-review)"


def db_jdbc_url(facts: dict) -> str | None:
    """The JDBC URL the Running DB row shows: the host's `JDBC_URL`, with the login added as
    `?user=…&password=…` — the form pgjdbc reads, and one string a reader can paste."""
    url = (facts or {}).get("JDBC_URL") or ""
    if not re.fullmatch(r"jdbc:[a-z0-9]+://(localhost|127\.0\.0\.1):[0-9]{1,5}/[\w.-]+"
                        r"(\?[\w.%=&-]*)?", url):
        return None
    extra = [(k, facts[v]) for k, v in (("user", "DB_USER"), ("password", "DB_PASSWORD"))
             if facts.get(v) and f"{k}=" not in url]
    if extra:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(extra)
    return url


def last_db_facts() -> dict | None:
    """What the newest finished `demo-env-db` run printed, or None."""
    with RUNS_LOCK:
        for run in reversed(RUNS.values()):
            if run.action == "demo-env-db" and run.state == "done":
                return dict(run.result)
    return None


def _upsert_source(path: Path, component: dict, uid: str, name: str, tags) -> None:
    """Replace the `<data-source uuid=uid>` of one IntelliJ storage file with `tags`
    (`[(tag, text), …]`), keeping every other data source and attribute as they were."""
    import xml.etree.ElementTree as ET
    try:
        tree = ET.parse(path)
        project = tree.getroot()
    except (OSError, ET.ParseError):
        project = ET.Element("project", version="4")
        tree = ET.ElementTree(project)
    comp = project.find(f"component[@name='{component['name']}']")
    if comp is None:
        comp = ET.SubElement(project, "component", **component)
    for old in comp.findall(f"data-source[@uuid='{uid}']"):
        comp.remove(old)
    attrs = {"source": "LOCAL"} if "format" in component else {}
    ds = ET.SubElement(comp, "data-source", **attrs, name=name, uuid=uid)
    for tag, text in tags:
        ET.SubElement(ds, tag).text = text
    ET.indent(tree, space="  ")
    tree.write(path, encoding="UTF-8", xml_declaration=True)


def write_data_source(root: Path, url: str) -> Path:
    """Upsert `DB_SOURCE_NAME` into the checkout's IntelliJ project, as IntelliJ itself
    stores one: the shared half in `.idea/dataSources.xml`, the per-machine half in
    `.idea/dataSources.local.xml` (`LocalDataSourceSerialization` splits them that way).
    Its uuid is derived from the checkout, so a second press updates it.

    Connection type *URL only* (`configured-by-url`) and authentication *No auth*
    (`auth-provider` `no-auth`): "the JDBC URL that you enter is used as is, including the
    database credentials" (JetBrains, PostgreSQL data source docs). With the default
    *User & Password* and its fields empty, IntelliJ prompts for a login on connect
    instead of letting the driver take the one in the URL (Victor, 27 Oct 2026)."""
    import uuid
    idea = Path(root) / ".idea"
    idea.mkdir(exist_ok=True)
    uid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"human-review:running-db:{Path(root).resolve()}"))
    driver = url.split(":", 2)[1]
    # The local half first: when IntelliJ reloads, the shared file names a data source
    # whose local settings are already there.
    _upsert_source(idea / "dataSources.local.xml", {"name": "dataSourceStorageLocal"},
                   uid, DB_SOURCE_NAME, [("auth-provider", "no-auth")])
    shared = idea / "dataSources.xml"
    _upsert_source(shared, {"name": "DataSourceManagerImpl", "format": "xml",
                            "multifile-model": "true"}, uid, DB_SOURCE_NAME,
                   [("driver-ref", driver), ("synchronize", "true"),
                    ("configured-by-url", "true"),
                    *([("jdbc-driver", "org.postgresql.Driver")] if driver == "postgresql"
                      else []),
                    ("jdbc-url", url), ("working-dir", "$ProjectFileDir$")])
    return shared


def open_db_in_idea(root: Path, url: str) -> dict | None:
    """Write the data source and ask the IntelliJ window that has `root` to show it
    (`humanReview.openDatabase`, the plugin's bridge). None when no IntelliJ window has the
    checkout open; `{"how": "focused"}` from a plugin too old to know the command."""
    for candidate in dict.fromkeys((Path(root), Path(root).resolve())):
        for entry, info in windows_of("idea", candidate):
            target = write_data_source(candidate, url)
            query = urllib.parse.urlencode({"id": "humanReview.openDatabase",
                                            "uri": target.as_uri()})
            try:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{entry['port']}/command?{query}", method="POST",
                    data=b"", headers={"x-relay-token": entry["token"]})
                ok = json.loads(urllib.request.urlopen(req, timeout=10).read() or b"{}").get("ok")
            except Exception:
                ok = False
            if ok:
                return {"how": "opened", "window": info.get("folder") or candidate.name,
                        "dataSources": str(target)}
            if focus_window(entry):
                return {"how": "focused", "window": info.get("folder") or candidate.name,
                        "dataSources": str(target)}
    return None


#: The two database clients the Running DB row offers besides IntelliJ, where they are when
#: installed the usual way. Asked, not assumed, like Bruno: a button for a tool that is not
#: there would answer the press with `open`'s error dialog.
DBEAVER_APPS = (Path("/Applications/DBeaver.app"), Path.home() / "Applications" / "DBeaver.app")
SQLDEV_APPS = (Path("/Applications/SQLDeveloper.app"),
               Path.home() / "Applications" / "SQLDeveloper.app")
#: Neither client gets its PostgreSQL driver from us by itself: SQL Developer ships none, and
#: DBeaver's own download (Maven `RELEASE` resolution) failed on this Mac with an
#: UnknownHostException while `curl` reached Maven Central fine. So the server downloads the
#: jar once and points both at that file.
PG_DRIVER_VERSION = "42.7.10"
PG_DRIVER_URL = ("https://repo1.maven.org/maven2/org/postgresql/postgresql/"
                 f"{PG_DRIVER_VERSION}/postgresql-{PG_DRIVER_VERSION}.jar")
SQLDEV_HOME = Path.home() / ".sqldeveloper"
SQLDEV_QUIT_SECONDS = 15.0
DBEAVER_DATA = Path.home() / "Library" / "DBeaverData" / "workspace6"
#: The URL the Running DB row pointed DBeaver at last, to tell a new port from a second press.
DBEAVER_LAST = Path.home() / ".human-review" / "dbeaver-running-db.json"
DBEAVER_QUIT_SECONDS = 15.0
#: The libraries of DBeaver's `postgres-jdbc` driver (its plugin.xml). The first is the
#: driver itself; the others are optional extras (PostGIS types, Windows SSPI login) that
#: DBeaver would otherwise still try to download before every first connect.
DBEAVER_PG_LIB = "maven:/org.postgresql:postgresql:RELEASE"
DBEAVER_PG_EXTRAS = ("maven:/net.postgis:postgis-jdbc:RELEASE",
                     "maven:/net.postgis:postgis-geometry:RELEASE",
                     "maven:/com.github.waffle:waffle-jna:RELEASE")


def _app(candidates) -> Path | None:
    return next((app for app in candidates if app.is_dir()), None)


def dbeaver_app() -> Path | None:
    return _app(DBEAVER_APPS)


def sqldeveloper_app() -> Path | None:
    return _app(SQLDEV_APPS)


def jdbc_parts(url: str) -> dict:
    """`jdbc:postgresql://localhost:5432/petclinic?user=u&password=p` → its pieces: the URL
    without the login, driver, host, port, database, user and password."""
    m = re.fullmatch(r"jdbc:(?P<driver>[a-z0-9]+)://(?P<host>[^:/?]+):(?P<port>\d+)/"
                     r"(?P<db>[^?]+)(?:\?(?P<query>.*))?", url)
    if not m:
        return {}
    query = dict(urllib.parse.parse_qsl(m["query"] or ""))
    rest = {k: v for k, v in query.items() if k not in ("user", "password")}
    bare = url.split("?", 1)[0] + ("?" + urllib.parse.urlencode(rest) if rest else "")
    return {"url": bare, "driver": m["driver"], "host": m["host"], "port": m["port"],
            "database": m["db"], "user": query.get("user", ""),
            "password": query.get("password", "")}


def _con_escape(value: str) -> str:
    """A `-con` value as DBeaver splits the spec: `|` separates, `\\` escapes `|` and `\\`."""
    return value.replace("\\", "\\\\").replace("|", "\\|")


def dbeaver_target(url: str) -> dict:
    """What the Running DB data source holds in DBeaver: its URL and driver properties.

    DBeaver's `-con` finds an existing data source by name and then updates its login and
    driver properties, but never its URL (`DataSourceUtils.getDataSourceSupplierBySpec`). So
    for PostgreSQL the URL names only the database (`jdbc:postgresql:petclinic`) and the
    host and port travel as pgjdbc's own `PGHOST`/`PGPORT` properties, which that URL form
    reads — and a new port after a restart lands in the one data source there is."""
    p = jdbc_parts(url)
    if p.get("driver") == "postgresql":
        return {"url": f"jdbc:postgresql:{p['database']}",
                "properties": {"PGHOST": p["host"], "PGPORT": p["port"]}}
    return {"url": p.get("url", url), "properties": {}}


def dbeaver_con(url: str) -> str:
    """DBeaver's `-con` argument (its documented command-line connection spec): the data
    source looked up *by name* — `id=` only matches an id DBeaver generated itself, so it
    made a new data source on every press — created on the first press (`save=true`),
    connected, with an SQL console open."""
    p, target = jdbc_parts(url), dbeaver_target(url)
    driver = {"postgresql": "postgresql", "oracle": "oracle", "mysql": "mysql"}.get(
        p.get("driver", ""), p.get("driver", ""))
    pairs = [("name", DB_SOURCE_NAME), ("driver", driver), ("url", target["url"]),
             ("user", p.get("user", "")), ("password", p.get("password", "")),
             ("savePassword", "true"),
             *((f"prop.{k}", v) for k, v in target["properties"].items()),
             ("connect", "true"), ("openConsole", "true"), ("save", "true")]
    return "|".join(f"{k}={_con_escape(v)}" for k, v in pairs if v)


def dbeaver_drivers_xml(text: str, jar: Path) -> str:
    """DBeaver's `drivers.xml` (`DriverDescriptorSerializerLegacy`) with its `postgres-jdbc`
    driver resolved to `jar`: the Maven library keeps its path and gets a `<file>` — what
    DBeaver itself records after a download — and the optional extras are `disabled`, so
    nothing is left to download. Every other provider, driver and library is kept."""
    import xml.etree.ElementTree as ET
    try:
        root = ET.fromstring(text) if text.strip() else ET.Element("drivers")
    except ET.ParseError:
        root = ET.Element("drivers")
    if root.tag != "drivers":
        root = ET.Element("drivers")
    provider = root.find("provider[@id='postgresql']")
    if provider is None:
        provider = ET.SubElement(root, "provider", id="postgresql")
    driver = provider.find("driver[@id='postgres-jdbc']")
    if driver is None:
        driver = ET.SubElement(provider, "driver", id="postgres-jdbc")
    ours = (DBEAVER_PG_LIB, *DBEAVER_PG_EXTRAS)
    for lib in [lib for lib in driver.findall("library") if lib.get("path") in ours]:
        driver.remove(lib)
    # No `version` on the library: a version below the plugin's preferred one makes DBeaver
    # drop the recorded files and download again ("ui.drivers.version.update").
    lib = ET.SubElement(driver, "library", type="jar", path=DBEAVER_PG_LIB, custom="false")
    ET.SubElement(lib, "file", id="org.postgresql:postgresql", version=PG_DRIVER_VERSION,
                  path=str(jar))
    for path in DBEAVER_PG_EXTRAS:
        ET.SubElement(driver, "library", type="jar", path=path, custom="false",
                      disabled="true")
    ET.indent(root, "\t")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, "unicode") + "\n"


def dbeaver_use_driver(data: Path, jar: Path) -> bool:
    """Write the driver into `<workspace>/.metadata/.config/drivers.xml` when it is not
    there yet. True when the file changed — a DBeaver already running will not see it: it
    reads that file only when it starts."""
    import xml.etree.ElementTree as ET
    conf = data / ".metadata" / ".config" / "drivers.xml"
    for attempt in range(5):
        # DBeaver rewrites this file whenever it resolves a driver; a read that lands in
        # the middle of that must not pass for "our driver is missing" and restart it.
        try:
            old = conf.read_text(encoding="utf-8")
        except OSError:
            old = ""
        try:
            if old.strip():
                ET.fromstring(old)
            break
        except ET.ParseError:
            time.sleep(0.2)
    new = dbeaver_drivers_xml(old, jar)
    if _same_driver(old, new):
        return False
    conf.parent.mkdir(parents=True, exist_ok=True)
    tmp = conf.with_name(conf.name + ".human-review.tmp")
    tmp.write_text(new, encoding="utf-8")
    os.replace(tmp, conf)
    return True


def _same_driver(a: str, b: str) -> bool:
    import xml.etree.ElementTree as ET

    def libs(text):
        try:
            d = ET.fromstring(text).find("provider[@id='postgresql']/driver[@id='postgres-jdbc']")
        except ET.ParseError:
            return None
        if d is None:
            return None
        return sorted((lib.get("path"), lib.get("disabled"),
                       tuple(f.get("path") for f in lib.findall("file")))
                      for lib in d.findall("library"))
    return libs(a) is not None and libs(a) == libs(b)


def dbeaver_sources(data: dict, url: str) -> dict:
    """DBeaver's `data-sources.json` with exactly one Running DB data source: the first one
    of that name kept and pointed at `url`, any others (left by earlier presses) dropped.
    None of that name: unchanged — the press's `-con` creates it."""
    conns = data.get("connections") if isinstance(data, dict) else None
    if not isinstance(conns, dict):
        return data
    named = [k for k, v in conns.items()
             if isinstance(v, dict) and v.get("name") == DB_SOURCE_NAME]
    if not named:
        return data
    keep, target = named[0], dbeaver_target(url)
    out = {k: v for k, v in conns.items() if k == keep or k not in named}
    cfg = dict(out[keep].get("configuration") or {})
    cfg["url"] = target["url"]
    props = {k: v for k, v in (cfg.get("properties") or {}).items()
             if k not in ("PGHOST", "PGPORT")}
    props.update(target["properties"])
    if props:
        cfg["properties"] = props
    else:
        cfg.pop("properties", None)
    out[keep] = {**out[keep], "configuration": cfg}
    return {**data, "connections": out}


def dbeaver_write_sources(data_dir: Path, url: str) -> bool:
    """Apply `dbeaver_sources` to the workspace's `General` project — only while DBeaver is
    not running, which keeps that file in memory and writes it back whole."""
    store = data_dir / "General" / ".dbeaver" / "data-sources.json"
    try:
        old = json.loads(store.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    new = dbeaver_sources(old, url)
    if new == old:
        return False
    tmp = store.with_name(store.name + ".human-review.tmp")
    tmp.write_text(json.dumps(new, indent=1), encoding="utf-8")
    os.replace(tmp, store)
    return True


def dbeaver_running() -> bool:
    return _apple_event('application "DBeaver" is running', 5) == "true"


def _dbeaver_args(app: Path, *args: str) -> None:
    """Hand DBeaver command-line arguments. `-n`: `open` without it only raises a running
    app and drops them; a second DBeaver started this way passes them to the running one
    over its instance server and exits."""
    subprocess.Popen(["open", "-n", "-a", str(app), "--args", *args],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def open_db_in_dbeaver(url: str) -> dict | None:
    """Show the Running DB in DBeaver: one data source, connected, with a console open.

    PostgreSQL first gets its driver (`dbeaver_use_driver`). A DBeaver that was running
    before that file existed has to start again to read it: it is quit (its own `-quit`)
    and None returned when it would not quit. With DBeaver not running, the data source in
    `data-sources.json` is fixed in place (one of them, this URL). Running, the `-con`
    updates it in memory; when the URL changed since the last press, DBeaver's connections
    are dropped first (`-disconnectAll`), since a connected data source keeps the host and
    port it connected with even after its properties change."""
    app = dbeaver_app()
    if url.startswith("jdbc:postgresql:") and dbeaver_use_driver(DBEAVER_DATA, pg_driver_jar()):
        if dbeaver_running():
            # Its own `-quit`: an Apple Event quit waits on DBeaver's exit confirmation.
            _dbeaver_args(app, "-quit")
            deadline = time.time() + DBEAVER_QUIT_SECONDS
            while dbeaver_running():
                if time.time() > deadline:
                    return None
                time.sleep(0.3)
    try:
        last = json.loads(DBEAVER_LAST.read_text(encoding="utf-8")).get("url")
    except (OSError, ValueError, AttributeError):
        last = None
    if dbeaver_running():
        if last and last != url:
            _dbeaver_args(app, "-disconnectAll")
            time.sleep(3)
    else:
        dbeaver_write_sources(DBEAVER_DATA, url)
    _dbeaver_args(app, "-con", dbeaver_con(url))
    DBEAVER_LAST.parent.mkdir(parents=True, exist_ok=True)
    DBEAVER_LAST.write_text(json.dumps({"url": url}), encoding="utf-8")
    return {"how": "dbeaver", "name": DB_SOURCE_NAME}


def pg_driver_jar() -> Path:
    """The PostgreSQL JDBC driver, downloaded once to `~/.human-review/drivers/`."""
    jar = Path.home() / ".human-review" / "drivers" / f"postgresql-{PG_DRIVER_VERSION}.jar"
    if not jar.is_file():
        jar.parent.mkdir(parents=True, exist_ok=True)
        tmp = jar.with_suffix(".part")
        with urllib.request.urlopen(PG_DRIVER_URL, timeout=60) as r:
            tmp.write_bytes(r.read())
        os.replace(tmp, jar)
    return jar


def sqldev_driver_line(jar: Path) -> str:
    """The `product.conf` line that puts `jar` on SQL Developer's classpath."""
    return f"AddJavaLibFile {jar}"


def sqldev_add_driver(home: Path, jar: Path) -> list[Path]:
    """`AddJavaLibFile <jar>` in every `~/.sqldeveloper/<version>/product.conf` that lacks
    it. Returns the files changed."""
    changed = []
    for conf in sorted(home.glob("[0-9]*/product.conf")):
        text = conf.read_text(encoding="utf-8", errors="replace")
        line = sqldev_driver_line(jar)
        if line in text.splitlines():
            continue
        conf.write_text(text.rstrip("\n") + f"\n\n# human-review: PostgreSQL driver for the "
                        f"Running DB connection\n{line}\n", encoding="utf-8")
        changed.append(conf)
    return changed


#: `oracle.dbtools.connections.security.ReferenceWorker`: the stored password is AES-GCM
#: under a key derived (PBKDF2-SHA256, this salt, 5000 rounds) from the install's
#: `db.system.id`, with the property name as associated data; Base64 of IV + ciphertext.
SQLDEV_SALT = bytes(b & 0xFF for b in (6, -74, 97, 35, 61, 104, 50, -72))


def sqldev_encrypt(secret: str, system_id: str, iv: bytes | None = None) -> str | None:
    """`secret` as SQL Developer stores a connection's `password`, or None when the
    `cryptography` package is not there to do AES-GCM (the password is then asked for)."""
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError:
        return None
    import base64
    key = hashlib.pbkdf2_hmac("sha256", system_id.encode(), SQLDEV_SALT, 5000, 32)
    iv = iv or secrets.token_bytes(12)
    return base64.b64encode(iv + AESGCM(key).encrypt(iv, secret.encode(), b"password")).decode()


def sqldev_system_id(system: Path) -> str | None:
    """The install's `db.system.id` (`o.sqldeveloper/product-preferences.xml`), which SQL
    Developer creates on its first start and keeps."""
    try:
        text = (system / "o.sqldeveloper" / "product-preferences.xml").read_text(
            encoding="utf-8", errors="replace")
    except OSError:
        return None
    m = re.search(r'<value\s+n="db\.system\.id"\s+v="([^"]+)"', text)
    return m[1] if m else None


def sqldev_connection(url: str, system_id: str | None = None) -> dict:
    """One entry of SQL Developer's `connections.json` (`oracle.dbtools.connections.impl.
    ConnectionsList`), as its PostgreSQL panel fills one (`PostgreSQLConnectionPanel`:
    RaptorConnectionType/subtype SDPostgreSQL, `hostname`, `port`, `customUrl`). Its
    PostgreSQL connector asks for a password whenever `password` is empty, so the password
    is stored the way SQL Developer stores it (`sqldev_encrypt`) when it can be."""
    p = jdbc_parts(url)
    info = {"RaptorConnectionType": "SDPostgreSQL", "subtype": "SDPostgreSQL",
            "driver": "org.postgresql.Driver", "hostname": p["host"], "port": p["port"],
            "customUrl": f"jdbc:postgresql://{p['host']}:{p['port']}/{p['database']}",
            "user": p.get("user", ""), "ConnName": DB_SOURCE_NAME}
    secret = (sqldev_encrypt(p["password"], system_id)
              if system_id and p.get("password") else None)
    if secret:
        info.update(password=secret, SavePassword="true")
    return {"name": DB_SOURCE_NAME, "type": "jdbc", "info": info}


def sqldev_upsert(data, entry: dict) -> dict:
    """`connections.json` content with `entry` in place of any connection of its name."""
    if not isinstance(data, dict) or not isinstance(data.get("connections"), list):
        data = {"connections": []}
    conns = [c for c in data["connections"]
             if not (isinstance(c, dict) and c.get("name") == entry["name"])]
    return {**data, "connections": [*conns, entry]}


def sqldev_write_connection(home: Path, url: str) -> list[Path]:
    """Upsert the Running DB connection into every SQL Developer system folder's
    `connections.json` (`StorageWrapper`: `<system>/o.jdeveloper.db.connection/`)."""
    written = []
    for system in sorted(home.glob("system*")):
        store = system / "o.jdeveloper.db.connection" / "connections.json"
        if store.is_dir():
            continue
        try:
            data = json.loads(store.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        data = sqldev_upsert(data, sqldev_connection(url, sqldev_system_id(system)))
        store.parent.mkdir(parents=True, exist_ok=True)
        tmp = store.with_name(store.name + ".human-review.tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(tmp, store)
        written.append(store)
    return written


def _apple_event(script: str, timeout: float) -> str:
    try:
        done = subprocess.run(["osascript", "-e", script], capture_output=True, text=True,
                              timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout.strip()


def sqldev_running() -> bool:
    return _apple_event('application "SQLDeveloper" is running', 5) == "true"


def open_db_in_sqldeveloper(url: str) -> dict | None:
    """SQL Developer reads its connections only when it starts, and nothing reaches a
    running one from outside — so, like Bruno: quit it (an Apple Event, never input), write
    the connection, start it again. None when it would not quit (an unsaved worksheet makes
    it ask first, and that question is the reader's)."""
    if not url.startswith("jdbc:postgresql:"):
        return None
    sqldev_add_driver(SQLDEV_HOME, pg_driver_jar())
    if sqldev_running():
        _apple_event('tell application "SQLDeveloper" to quit', SQLDEV_QUIT_SECONDS)
        deadline = time.time() + SQLDEV_QUIT_SECONDS
        while sqldev_running():
            if time.time() > deadline:
                return None
            time.sleep(0.3)
    if not list(SQLDEV_HOME.glob("system*")):
        # Never started: its first start creates the folders, and the next press fills them.
        (SQLDEV_HOME / "system").mkdir(parents=True, exist_ok=True)
    sqldev_write_connection(SQLDEV_HOME, url)
    subprocess.Popen(["open", "-a", str(sqldeveloper_app())],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return {"how": "sqldeveloper", "name": DB_SOURCE_NAME}


#: Said for a plugin that answers `/open-pr` as a route it does not know (404, no `error`).
PR_PLUGIN_TOO_OLD = ("The Human Review plugin in IntelliJ is too old to open PRs — "
                     "update it to 0.3.5 or later")


def open_pr_in_idea(root: Path, url: str) -> tuple[dict | None, str | None]:
    """Show pull request `url` selected in the GitHub "Pull Requests" tool window of the
    IntelliJ window that has `root`, and raise it (`/open-pr`, the plugin's bridge). Both
    spellings of the checkout, as `open_db_in_idea` tries them.

    `(answer, None)` when it did; `(None, sentence)` when the window answered no — its own
    sentence (GitHub plugin off, project not connected to that repository, no such PR…), or
    `PR_PLUGIN_TOO_OLD`; `(None, None)` when no IntelliJ window has the checkout open."""
    silent = None
    for candidate in dict.fromkeys((Path(root), Path(root).resolve())):
        for entry, info in windows_of("idea", candidate):
            req = urllib.request.Request(
                f"http://127.0.0.1:{entry['port']}/open-pr", method="POST",
                data=json.dumps({"url": url, "root": str(candidate)}).encode(),
                headers={"x-relay-token": entry["token"], "Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=10) as r:
                    status, raw = r.status, r.read()
            except urllib.error.HTTPError as e:
                status, raw = e.code, e.read()
            except Exception:
                silent = f"IntelliJ ({info.get('folder') or candidate.name}) did not answer"
                continue
            try:
                said = json.loads(raw or b"{}")
            except ValueError:
                said = {}
            said = said if isinstance(said, dict) else {}
            if 200 <= status < 300 and said.get("ok"):
                return {"how": "opened", "window": said.get("folder") or info.get("folder")
                        or candidate.name, "number": said.get("number")}, None
            if said.get("error"):
                return None, str(said["error"])
            if status == 404:
                return None, PR_PLUGIN_TOO_OLD
            return None, f"IntelliJ could not open the PR (HTTP {status})"
    return None, silent


#: How long a click that had to open the checkout in IntelliJ waits for that window's
#: bridge to answer before giving up: a cold project open plus the plugin's start.
IDEA_OPEN_WAIT_S = 180


def launch_idea_for_db(root: Path, url: str, wait=IDEA_OPEN_WAIT_S, poll=2.0) -> dict:
    """No IntelliJ window has `root`: open it there, then show the Database view once its
    bridge answers — in the background, so the click gets its answer now. The data source
    is written first, so the project IntelliJ opens already holds it even if the wait runs
    out (Victor, 29 Oct 2026: "open it there, then click again" was a chore the server can
    do itself)."""
    write_data_source(Path(root), url)
    _launch_in("idea", root)

    def finish():
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            time.sleep(poll)
            if open_db_in_idea(Path(root), url) is not None:
                return
    threading.Thread(target=finish, daemon=True).start()
    return {"how": "launching", "window": Path(root).name}


def reveal_in_finder(path: Path) -> None:
    """`open -R`: a Finder window on the folder with the file selected — the answer to
    "where is this?" that a path read off the screen leaves the reader to type."""
    subprocess.Popen(["open", "-R", str(path)],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


#: Where Bruno is when it is installed the usual way. Asked, not assumed: a page that offered
#: "open in Bruno" on a Mac without it would answer the press with `open`'s error dialog.
BRUNO_APPS = (Path("/Applications/Bruno.app"), Path.home() / "Applications" / "Bruno.app")
BRUNO_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")
#: What a trace put on the request to follow it, never what the caller meant to send:
#: replayed from Bruno it would stitch a hand-made request into the test run's trace.
TRACE_HEADERS = re.compile(r"^(?:traceparent|tracestate|baggage|b3|x-b3-[\w-]+|uber-trace-id|"
                           r"sentry-trace)$", re.I)
#: What the HTTP client sets for itself, which Bruno computes again — a stale
#: `content-length` on an edited body is a request the server refuses — and the two headers
#: that name the test run's own frontend, on a port that died with the run.
RUN_HEADERS = {"host", "content-length", "connection", "transfer-encoding", "origin", "referer"}
BRUNO_COLLECTION = {"version": "1", "name": "human-review", "type": "collection"}
#: The one environment the collection has. The requests name their server by a variable,
#: never by the address the trace saw: that was the run's ephemeral port, or a Docker
#: hostname (`http://notification:8090`) nothing outside the compose network resolves.
BRUNO_ENV = "local"
#: Where a browser's requests go when the app runs on this Mac.
BROWSER_BASE = "http://localhost:8080"
#: `Backend → NotificationService`, the panel's title once the build cut the route off it.
CALL_PARTIES = re.compile(r"^\s*(?P<src>[^:→>-]+?)\s*(?:→|->)\s*(?P<dst>[^:]+?)\s*(?::|$)")
COMPOSE_NAME = re.compile(r"(?:^|[-.])compose[\w.-]*\.ya?ml$|^docker-compose[\w.-]*\.ya?ml$")
COMPOSE_PORT = re.compile(r'^\s*-\s*["\']?(?:[\d.]+:)?(?P<host>\d+):(?P<target>\d+)(?:/\w+)?["\']?\s*(?:#.*)?$')


def bruno_app() -> Path | None:
    return next((app for app in BRUNO_APPS if app.is_dir()), None)


def _camel(words: str) -> str:
    parts = re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", words)
    return (parts[0].lower() + "".join(w.capitalize() for w in parts[1:])) if parts else ""


def compose_port(root, service: str, port: int | None) -> int | None:
    """The host port a compose file in `root` publishes `service`'s `port` on, if one does:
    `notification: … ports: - "8090:8090"`. A port left for Docker to pick (`127.0.0.1::8080`)
    is no answer, nor is a service that publishes nothing."""
    if root is None or not service or port is None:
        return None
    for folder, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in (".git", "node_modules", "target", "build",
                                                "dist", ".human-review", ".idea")]
        for name in names:
            if not COMPOSE_NAME.search(name):
                continue
            try:
                lines = (Path(folder) / name).read_text(encoding="utf-8").splitlines()
            except (OSError, UnicodeDecodeError):
                continue
            current = None
            for line in lines:
                svc = re.match(r"^  (?P<name>[\w.-]+):\s*$", line)
                if svc:
                    current = svc["name"]
                    continue
                m = COMPOSE_PORT.match(line) if current == service else None
                if m and int(m["target"]) == port:
                    return int(m["host"])
    return None


def bruno_variable(title: str, url: urllib.parse.SplitResult, root=None) -> tuple[str, str]:
    """The variable a request names its server by, and that variable's value in `local`.

    A browser's request goes to `{{baseUrl}}`, the app on this Mac. Any other caller's is
    named after the service it calls — `{{notificationServiceUrl}}` — on whichever host port
    the checkout's compose files publish that service on, or empty for the reader to fill."""
    parties = CALL_PARTIES.match(title or "")
    if not parties or parties["src"].strip().lower() == "browser":
        return "baseUrl", BROWSER_BASE
    name = (_camel(parties["dst"]) or "service") + "Url"
    published = compose_port(root, url.hostname or "", url.port)
    return name, f"http://localhost:{published}" if published else ""


def bruno_request(raw, title: str = "", root=None) -> dict | None:
    """The panel's `request` ({method, url, headers?, body?}) checked and made replayable, or
    None. The URL must be absolute http(s), as the sidecar writes it; what is kept of it is
    its path and query, behind the variable `bruno_variable` names."""
    if not isinstance(raw, dict):
        return None
    method, url = raw.get("method"), raw.get("url")
    if not isinstance(method, str) or method.upper() not in BRUNO_METHODS:
        return None
    if not isinstance(url, str) or len(url) > 8192 or any(c in url for c in "\r\n "):
        return None
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    headers = raw.get("headers") or {}
    body = raw.get("body")
    if not isinstance(headers, dict) or not (body is None or isinstance(body, str)):
        return None
    kept = []
    for name, value in headers.items():
        if not isinstance(name, str) or not isinstance(value, (str, int, float)):
            return None
        name = name.strip()
        if not name or TRACE_HEADERS.match(name) or name.lower() in RUN_HEADERS:
            continue
        kept.append((name, " ".join(str(value).split())))
    var, default = bruno_variable(title if isinstance(title, str) else "", parts, root)
    path = parts.path or "/"
    target = path + (f"?{parts.query}" if parts.query else "")
    return {"method": method.upper(), "url": "{{" + var + "}}" + target, "path": path,
            "query": parts.query, "headers": kept, "body": body or "",
            "var": var, "default": default}


def _bru_key(key: str) -> str:
    """A key as bruno-lang writes it (`getKeyString`): quoted once it holds `: " { }` or a
    space, which would otherwise end the key early."""
    if not any(c in key for c in ':"{} '):
        return key
    return '"' + key.replace('"', '\\"') + '"'


def _bru_block(name: str, text: str) -> str:
    """`name {` + the text indented two spaces + `}` — the indent is what lets a body line
    that starts with `}` stay inside the block: the parser ends it at a `}` in column one."""
    inner = "\n".join(f"  {line}" if line else "" for line in text.split("\n"))
    return f"{name} {{\n{inner}\n}}\n"


def bruno_name(req: dict) -> str:
    """What Bruno lists the request as in its sidebar: the verb and the path, as the arrow."""
    return f'{req["method"]} {req["path"]}'


def bruno_slug(req: dict) -> str:
    """`get-api-owners-1-3fa2c1`: verb, route and a hash of the request as written, so the
    same request pressed twice — or traced again on another port — is one file, and two
    bodies sent to one route are two."""
    words = re.sub(r"[^a-z0-9]+", "-", f'{req["method"]} {req["path"]}'.lower()).strip("-")[:60]
    same = {k: req[k] for k in ("method", "url", "headers", "body")}
    digest = hashlib.sha1(json.dumps(same, sort_keys=True).encode()).hexdigest()[:6]
    return f"{words}-{digest}"


def bru_text(req: dict, seq: int) -> str:
    """One request in Bruno's `.bru` format, as bruno-lang's `jsonToBru` writes it: `meta`,
    the verb block, the query parameters the URL carries, the headers, the body."""
    body = req["body"]
    try:
        pretty = json.dumps(json.loads(body), indent=2, ensure_ascii=False) if body.strip() else None
        mode = "json" if pretty is not None else "none"
    except ValueError:
        pretty, mode = body, "text"
    out = [_bru_block("meta", f"name: {bruno_name(req)}\ntype: http\nseq: {seq}"),
           _bru_block(req["method"].lower(), f'url: {req["url"]}\nbody: {mode}\nauth: none')]
    query = urllib.parse.parse_qsl(req["query"], keep_blank_values=True)
    if query:
        out.append(_bru_block("params:query", "\n".join(
            f"{_bru_key(k)}: {' '.join(v.split())}".rstrip() for k, v in query)))
    if req["headers"]:
        out.append(_bru_block("headers", "\n".join(
            f"{_bru_key(k)}: {v}".rstrip() for k, v in req["headers"])))
    if mode != "none":
        out.append(_bru_block(f"body:{mode}", pretty))
    return "\n".join(out)


def bruno_folder() -> Path:
    """The collection: the checkout's `.human-review/bruno/`, beside the page it serves."""
    return (Path(ROOT) / ".human-review" if ROOT is not None else Path(Handler.root)) / "bruno"


def write_bruno_env(folder: Path, var: str, default: str) -> Path:
    """`environments/local.bru`, with `var` in it. A value already there is the reader's —
    set by hand in Bruno, or by an earlier press — and stays as it is."""
    env = folder / "environments" / f"{BRUNO_ENV}.bru"
    env.parent.mkdir(parents=True, exist_ok=True)
    try:
        text = env.read_text(encoding="utf-8")
    except OSError:
        text = ""
    block = re.search(r"(?ms)^vars \{\n(?P<body>.*?)^\}", text)
    have = re.findall(r"^\s*~?([^\s:]+)\s*:", block["body"], re.M) if block else []
    if var in have:
        return env
    line = f"  {var}: {default}".rstrip()
    if block:
        text = text[:block.end("body")] + line + "\n" + text[block.end("body"):]
    else:
        text = (text.rstrip("\n") + "\n\n" if text.strip() else "") + f"vars {{\n{line}\n}}\n"
    env.write_text(text, encoding="utf-8")
    return env


def write_bruno_request(folder: Path, req: dict) -> Path:
    """Add `req` to the collection in `folder`, creating it on first use. A request already
    in it keeps its file and its place in the sidebar."""
    folder.mkdir(parents=True, exist_ok=True)
    manifest = folder / "bruno.json"
    if not manifest.is_file():
        manifest.write_text(json.dumps(BRUNO_COLLECTION, indent=2) + "\n", encoding="utf-8")
    # The collection is scratch, like the rest of `.human-review/`, and a PR branch may
    # commit that folder: it must not turn up in the reviewed checkout's `git status`.
    ignore = folder / ".gitignore"
    if not ignore.is_file():
        ignore.write_text("*\n", encoding="utf-8")
    write_bruno_env(folder, req["var"], req["default"])
    target = folder / f"{bruno_slug(req)}.bru"
    if not target.is_file():
        target.write_text(bru_text(req, len(list(folder.glob("*.bru"))) + 1), encoding="utf-8")
    return target


def open_in_bruno(folder: Path) -> None:
    """`open -a Bruno <folder>`: Bruno opens the folder as a collection (or brings forward
    the one it already has open), where the request just written is in the sidebar."""
    subprocess.Popen(["open", "-a", "Bruno", str(folder)],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# Where Bruno keeps what it had open — every collection's tabs, its active tab, its
# environment — and restores it from when it starts. Nothing reaches a running Bruno from
# outside (no deep link, no IPC), so the one way to hand it a request *selected* is to have
# it start with that request as its active tab: quit it, say so in this file, start it again
# (Victor, 10 Nov 2026: "poți să și selectezi request-ul nou adăugat?").
BRUNO_SNAPSHOT = Path.home() / "Library" / "Application Support" / "bruno" / "ui-state-snapshot.json"
BRUNO_QUIT_SECONDS = 8.0


def _osascript(script: str) -> str:
    """An Apple Event to Bruno itself — `is running`, `quit` — never input to the screen."""
    try:
        done = subprocess.run(["osascript", "-e", script], capture_output=True, text=True,
                              timeout=BRUNO_QUIT_SECONDS + 2)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout.strip()


def bruno_running() -> bool:
    return _osascript('application "Bruno" is running') == "true"


def quit_bruno() -> bool:
    """Ask Bruno to quit and wait for it to be gone. False when it stays: a request with
    unsaved edits makes it ask first, and that question is the reader's to answer."""
    _osascript('tell application "Bruno" to quit')
    deadline = time.time() + BRUNO_QUIT_SECONDS
    while time.time() < deadline:
        if not bruno_running():
            time.sleep(0.3)  # its last write of the snapshot lands as it exits
            return True
        time.sleep(0.25)
    return False


def select_in_bruno_snapshot(snapshot: Path, folder: Path, target: Path, name: str) -> bool:
    """Make `target` the active tab of the collection in `folder`, with the `local`
    environment selected, in Bruno's saved UI state. Only for a Bruno that is not running:
    a running one writes over this file from its own memory. False when there is no file
    to edit, or one this does not recognise — Bruno then opens as it would have anyway."""
    try:
        state = json.loads(snapshot.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(state, dict) or not isinstance(state.get("collections"), list):
        return False
    folder_s, target_s = str(folder), str(target)
    env = str(folder / "environments" / f"{BRUNO_ENV}.bru")
    workspace = state.get("activeWorkspacePath") or ""
    for ws in state.get("workspaces") or []:
        if isinstance(ws, dict) and ws.get("pathname") == workspace:
            if folder_s not in (ws.get("collections") or []):
                ws["collections"] = [*(ws.get("collections") or []), folder_s]
            ws["lastActiveCollectionPathname"] = folder_s
    entry = next((c for c in state["collections"]
                  if isinstance(c, dict) and c.get("pathname") == folder_s), None)
    if entry is None:
        entry = {"pathname": folder_s, "workspacePathname": workspace, "tabs": []}
        state["collections"].append(entry)
    entry.update({"isOpen": True, "isMounted": True,
                  "environment": {"collection": env, "global": ""},
                  "environmentPath": env, "selectedEnvironment": BRUNO_ENV,
                  "activeTab": {"accessor": "pathname", "value": target_s}})
    tabs = [t for t in entry.get("tabs") or [] if isinstance(t, dict)]
    if not any(t.get("pathname") == target_s for t in tabs):
        tabs.append({"type": "http-request", "accessor": "pathname", "permanent": True,
                     "pathname": target_s, "name": name,
                     "request": {"tab": "params", "width": None, "height": None},
                     "response": {"tab": "response", "format": None, "viewTab": None}})
    entry["tabs"] = tabs
    tmp = snapshot.with_name(snapshot.name + ".human-review.tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(tmp, snapshot)
    return True


def open_selected_in_bruno(folder: Path, target: Path, name: str) -> bool:
    """Bruno, started on the collection with `target` selected. True when it was selected;
    False when Bruno would not quit (it is then only brought forward, as before)."""
    if bruno_running() and not quit_bruno():
        open_in_bruno(folder)
        return False
    selected = select_in_bruno_snapshot(BRUNO_SNAPSHOT, folder, target, name)
    open_in_bruno(folder)
    return selected


def _field(raw: bytes, key: str):
    """One field of a POST's JSON body, None when the body is not a JSON object."""
    try:
        return (json.loads(raw) or {}).get(key)
    except Exception:
        return None


def served_file(root, page) -> Path | None:
    """The file `page` names inside the served directory, or None. Resolved before the
    check, so `../` and a symlink out of the folder are both refused."""
    base = Path(root).resolve()
    name = page.lstrip("/") if isinstance(page, str) and page.strip("/") else "review.html"
    target = (base / name).resolve()
    return target if target.is_relative_to(base) and target.is_file() else None


def bridge_diff(target: Path, sha: str, line: int, app="vscode", head: str | None = None) -> bool:
    """Ask the VS Code window that owns `target` to open the diff *and* put the caret on
    `line`. True when one took it.

    `code --diff` cannot do the second half: the CLI has no way to say where in a diff to
    land, so a fix five hundred lines down opens scrolled to the top and the reader hunts
    for it — which is the hunt the handle they clicked exists to end. The extension bridge
    can, because it opens the diff from inside the editor and then reveals the range.

    The ref goes over as the resolved sha, not the name that was clicked: the bridge takes
    a sha and this side has already resolved one, so the two ends cannot disagree about
    what `origin/main` meant between one click and the next.

    False, too, from an IntelliJ that does not do diffs yet (its /open-diff answers 501).

    `head`: a commit's own diff — `sha` its parent, `head` the commit — which the bridge
    opens as that commit's every file, landing on `target` at `line`. A bridge from before
    `head` shows `sha` against the working tree instead, which still holds the change."""
    for candidate in {target, target.resolve()}:
        for entry, _info in windows_of(app, candidate):
            try:
                payload = json.dumps({"file": str(target), "base": sha,
                                      **({"head": head} if head else {}),
                                      "line": line, "focus": True}).encode()
                req = urllib.request.Request(
                    f"http://127.0.0.1:{entry['port']}/open-diff", method="POST",
                    data=payload,
                    headers={"x-relay-token": entry["token"],
                             "Content-Type": "application/json"})
                body = json.loads(urllib.request.urlopen(req, timeout=5).read() or b"{}")
                if body.get("ok"):
                    return True
            except Exception:
                continue
    return False


def code_cli():
    """The `code` launcher, which is not on PATH in a GUI-launched terminal on macOS."""
    found = shutil.which("code")
    if found:
        return found
    mac = Path("/Applications/Visual Studio Code.app/Contents/Resources/app/bin/code")
    return str(mac) if mac.is_file() else None


def open_diff(rel, base, served_root, line=None, app="vscode", head=None):
    """Open `rel` as a diff — the file at `base` on the left, the working tree on the right,
    scrolled to `line` where anything on this machine can do that.

    Returns None on success, or the sentence to show the reader.

    The before-side is written out of git rather than reconstructed: `git show <ref>:<path>`
    or nothing. If the ref does not resolve, or the file did not exist in it, or the two
    sides are identical, this refuses — a diff with an invented left half would be worse
    than no diff, because it would look exactly like evidence.

    It lands beside the report, *inside the repository*, and that is deliberate. VS Code
    picks the window for a diff from the paths it is given; with the before-image in
    /tmp only the right-hand file carries a workspace, while under the served directory
    both sides do, so the window that owns this checkout wins outright. Named
    `<stem>@<short><ext>` rather than `<name>@<short>` so the extension survives and the
    left pane keeps its syntax highlighting — and so the editor tab reads
    `packages@cb0988f5.puml ↔ packages.puml`, which says what is being compared.

    `app` "idea" (`pick_ide`): IntelliJ's bridge first, as for VS Code, and where it cannot
    show the diff — its M1 answers /open-diff with 501 — the file at the line, in IntelliJ.
    Never `code --diff`: the reader chose the other editor, and a diff popping up in VS Code
    is not what they asked for.

    `head` (a Fixed card's fix commit, Victor 30 Oct 2026): the commit's own diff, `base`
    its parent — the bridge opens every file of the commit, landing on this one; `code
    --diff` gets this file at `base` and at `head`. Never the working tree on the right."""
    if ROOT is None:
        return "This server is not attached to a repository"
    sha = resolve_ref(base)
    if sha is None:
        return f"{base or 'that ref'} is not a ref this checkout knows"
    head_sha = resolve_ref(head) if head else None
    if head and head_sha is None:
        return f"{head} is not a commit this checkout knows"
    target = (ROOT / rel).resolve()
    try:
        target.relative_to(ROOT.resolve())
    except ValueError:
        return "That file is outside the repository"
    after = None
    if head_sha:
        got = subprocess.run(["git", "-C", str(ROOT), "show", f"{head_sha}:{rel}"],
                             capture_output=True)
        if got.returncode != 0:
            return f"{Path(rel).name} is not in {head_sha[:8]}"
        after = got.stdout
    elif not target.is_file():
        return f"{Path(rel).name} is no longer in the working tree"
    show = subprocess.run(["git", "-C", str(ROOT), "show", f"{sha}:{rel}"],
                          capture_output=True)
    short = sha[:8]
    # A file added since `sha` did not exist there: its recorded before-state is empty, and
    # an all-additions diff is a real one (the ref itself resolved, above).
    added = show.returncode != 0
    if not added and show.stdout == (after if after is not None else target.read_bytes()):
        return (f"{Path(rel).name} is unchanged in {head_sha[:8]}" if head_sha
                else f"{Path(rel).name} is unchanged since {short}")
    stem, ext = Path(rel).stem, Path(rel).suffix
    before = Path(served_root) / ".diffbase" / short / Path(rel).parent / f"{stem}@{short}{ext}"
    before.parent.mkdir(parents=True, exist_ok=True)
    before.write_bytes(b"" if added else show.stdout)
    # The bridge first, and only when there is a line to land on — it is the one route
    # that can place the caret inside a diff. Every other case keeps `code --diff`, which
    # is measured and known to pick the right window; swapping it out for a route with
    # nothing extra to offer would be churn.
    # Not for an added file: the bridge reads the left side out of git, where there is none.
    if line and (head_sha or not added) and bridge_diff(target, sha, line, app, head_sha):
        return None
    if app != "vscode":
        if target.is_file():
            open_in_editor(target, line or 1, app=app)
            return None
        return f"{Path(rel).name} is no longer in the working tree"
    if head_sha:
        # The commit's side too, beside the parent's, so `code --diff` shows the commit.
        hs = head_sha[:8]
        target = Path(served_root) / ".diffbase" / hs / Path(rel).parent / f"{stem}@{hs}{ext}"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(after)
    cli = code_cli()
    if not cli:
        # No VS Code launcher: fall back to what every other reference on the page does
        # rather than leaving the click silent. The reader loses the diff, not the file.
        subprocess.run(["open", f"vscode://file/{target}:{line or 1}:1"], capture_output=True)
        return None
    # Measured across four windows on three checkouts: with a *different* window raised
    # first, `--diff` still opened in the one owning this checkout and brought it to the
    # front. So this needs no window-routing of its own — unlike /open-file, whose single
    # path leaves VS Code guessing.
    subprocess.run([cli, "--diff", str(before), str(target)], capture_output=True)
    return None


def probe(port, timeout=1.0):
    """What is on this port — our server for which directory, or something else."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{MARKER}", timeout=timeout) as r:
            return json.load(r)
    except Exception:
        return None


#: Where a running server records who it is: beside the report it serves, dot-prefixed so
#: `publish-demo.sh` and the page's zip leave it behind. A hint, never the proof — it names a
#: port to ask first, and only the marker on that port decides (a stale file outlives a
#: server that idled out, and the port may since belong to somebody else).
IDENTITY_FILE = ".server.json"

#: How far past `--port` to look for a server already serving *this* report. Repeated
#: refreshes of one report once walked 7655 → 7656 → 7657, one new server each time,
#: because only the preferred port was asked and the rest were merely tested for "free".
PORT_SPAN = 20

#: How long the port the identity file names is given to answer. The scan's one second is
#: right for ports that are a guess; this one is the report's own server by its own account,
#: and a server that is merely slow — a busy Mac, or one a Background launchd job started at
#: priority 4 — took 5-15 s. Asked for a second, it read as "none", a new server started on
#: the next port, and one report ended up with three (19 Oct 2026).
RECORDED_PATIENCE = 8.0


def read_identity(directory: Path) -> dict:
    try:
        rec = json.loads((Path(directory) / IDENTITY_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return rec if isinstance(rec, dict) else {}


def write_identity(directory: Path, port: int) -> None:
    try:
        (Path(directory) / IDENTITY_FILE).write_text(json.dumps(
            {"served": str(Path(directory).resolve()), "port": port, "pid": os.getpid()}) + "\n",
            encoding="utf-8")
    except OSError:
        pass                       # a read-only report is still servable; the scan finds it


def drop_identity(directory: Path) -> None:
    """Only our own record: a newer server for the same report may have written its own."""
    if read_identity(directory).get("pid") == os.getpid():
        try:
            (Path(directory) / IDENTITY_FILE).unlink()
        except OSError:
            pass


def find_server(directory: Path, preferred: int, span: int = PORT_SPAN):
    """`(port, marker)` of a server already serving exactly `directory`, or None.

    Asked in order: the port the report's identity file names, then `preferred` and the
    `span` ports after it. Each answer is checked against the marker — this server's key
    and the canonical directory it serves — so another checkout's server on any of those
    ports is passed over, never reused and never touched."""
    want = str(Path(directory).resolve())
    ports = []
    rec_port = read_identity(directory).get("port")
    if isinstance(rec_port, int) and 0 < rec_port < 65536:
        ports.append(rec_port)
    ports += [p for p in range(preferred, min(preferred + span, 65536)) if p not in ports]
    for port in ports:
        info = probe(port, timeout=RECORDED_PATIENCE) if port == rec_port else probe(port)
        if isinstance(info, dict) and info.get(MARKER_KEY) and info.get("served") == want:
            return port, info
    return None


def free(port):
    """Can the server bind it — asked the way the server binds (`allow_reuse_address`).
    Without SO_REUSEADDR the connections a reloading tab left in TIME_WAIT made a port
    whose server had just been stopped look taken for half a minute, and a restart walked
    off to the next port, away from the URL the open tabs poll."""
    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


# --------------------------------------------------------------------------- #
# watching the served tree
# --------------------------------------------------------------------------- #

# Directories whose contents say nothing about the report. `.git` is the expensive one:
# a review served out of a working tree would otherwise be re-hashed on every index
# write, and every `git status` the reader runs in the terminal beside the page would
# read as "the report changed".
WATCH_SKIP = {".git", "__pycache__", "node_modules", ".pytest_cache"}

# And the review directory's own scratch, at its top level only: what the producers work
# *from*, never what the page shows. `coverage/` is the one that bit: a coverage run writes
# one `.exec` per test, a second or two apart, every gap is a quiet period, and a reader's
# tab reloaded about once a second for as long as the tests ran (19 Oct 2026). The page
# changes when the build writes it, and that is the write worth reloading for. The identity
# file too: a second server for the same report writing it is not a new report.
WATCH_SKIP_TOP = {"coverage", "logs", ".city-build", ".model-prev", ".tools", ".server.json"}

# A ceiling rather than a promise. The served directory is a report, not a source tree,
# and the biggest one so far is a few hundred files; a walk that finds twenty thousand
# is being pointed at something this was never meant to watch, and stopping is better
# than spending a third of a second of every second on it.
WATCH_MAX_FILES = 20000

WATCHER = None

# The page cut along its tabs, beside it: the build writes `tabs/<id>.html` per tab and this
# manifest last (`hrbuild/shared/panels.py`, `PANELS_DIR` / `PANELS_MANIFEST`). The watch
# answer carries it, so an open page can swap in place the tabs a rebuild changed instead
# of reloading whole (`assets/panels.js`).
PANELS_MANIFEST = Path("tabs") / "tabs.json"


def read_panels(root) -> dict | None:
    """The tab manifest in the served directory, or `None` (none, or caught mid-write —
    the page then reloads, which is what it did before there were pieces)."""
    try:
        found = json.loads((Path(root) / PANELS_MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return found if isinstance(found, dict) else None


def fingerprint(root: Path) -> str:
    """One short string for "the tree, as it is right now".

    Name, size and mtime — not content. Hashing the bytes of a directory that holds a
    12MB screencast is a different order of cost, and the thing being detected is a
    build rewriting files, which cannot do so without moving an mtime."""
    h = hashlib.blake2b(digest_size=12)
    seen = 0
    for base, dirs, files in os.walk(root):
        top = base == os.fspath(root)       # os.walk yields the root first, spelt as given
        dirs[:] = sorted(d for d in dirs if d not in WATCH_SKIP
                         and not (top and d in WATCH_SKIP_TOP))
        for name in sorted(files):
            if top and name in WATCH_SKIP_TOP:
                continue
            path = os.path.join(base, name)
            try:
                st = os.stat(path)
            except OSError:
                # Caught mid-rebuild: a file that vanished between the listing and the
                # stat is itself a change, and the next tick will see the tree settled.
                h.update(b"\0gone\0")
                continue
            h.update(f"{path}\0{st.st_mtime_ns}\0{st.st_size}\0".encode())
            seen += 1
            if seen >= WATCH_MAX_FILES:
                return h.hexdigest()
    return h.hexdigest()


class Watcher:
    """The published stamp changes once the tree has *finished* changing.

    The page reloads itself when this string moves, so the quiet period is not a
    nicety: `build-review-html.py` writes the html, then the diagrams, then the
    manifest, over seconds. A watcher that published the first write would reload the
    reader into a half-built report and then leave them there — the second write is not
    a change *the page is still around to see*. So a fingerprint has to hold still for
    `quiet` seconds before it is handed out.

    The first fingerprint is published immediately, on purpose: it is the baseline the
    page is served against, and a stamp that arrived empty and filled in half a second
    later would spend that half-second looking like a change.

    Quiet is not enough while *we* are the ones rebuilding. `refresh-report.py` runs eight
    producers and a build: between two of them the tree holds still for whole seconds
    while a program computes, and six tenths of a second of stillness is all this asks for
    — so a rerun would reload the reader's tab several times on its way through, each time
    into a directory one step into being rewritten, and each time out from under the
    button they pressed. `hold()` is how the rerun says "I am not finished"; the stamp is
    published at the first quiet tick after it is released, which is the single reload the
    reader wanted. Held per-caller, counted, because nothing here is allowed to assume
    there is only ever one."""

    def __init__(self, root, quiet=0.6):
        self.root = Path(root)
        self.quiet = quiet
        self._lock = threading.Lock()
        self._stamp = self._seen = fingerprint(self.root)
        self._since = time.time()
        self._holds = 0
        # Read when a stamp is published, not when it is asked for: the manifest an open
        # page is handed is the one of the tree that stamp describes.
        self._panels = read_panels(self.root)

    @property
    def stamp(self) -> str:
        with self._lock:
            return self._stamp

    def answer(self) -> dict:
        """What `/__watch__` says: the stamp, and the tab manifest that goes with it."""
        with self._lock:
            return {"stamp": self._stamp, "panels": self._panels}

    def hold(self) -> None:
        with self._lock:
            self._holds += 1

    def release(self) -> None:
        # Never below zero: a release that outnumbers its hold must not leave the watcher
        # permanently unable to publish, which is what a negative counter would do.
        with self._lock:
            self._holds = max(0, self._holds - 1)

    def settle(self) -> str:
        """Publish the tree as it is now, without waiting for it to be quiet.

        For a run that has changed the page *and* told the open page what changed — a
        draw.io card's redraw hands its new markup back in the response, and the page swaps
        it in place. The stamp moving a second later would reload that page anyway, out
        from under the card it just swapped; so the run says it is finished, the stamp moves
        now, and the page that pressed is handed the new stamp along with the card."""
        found = fingerprint(self.root)
        panels = read_panels(self.root)
        with self._lock:
            self._stamp = self._seen = found
            self._since = time.time()
            self._panels = panels
            return found

    def tick(self, now=None) -> str:
        now = time.time() if now is None else now
        found = fingerprint(self.root)
        with self._lock:
            if found != self._seen:
                self._seen, self._since = found, now
            elif (found != self._stamp and not self._holds
                  and now - self._since >= self.quiet):
                self._stamp = found
                self._panels = read_panels(self.root)
            return self._stamp

    def run(self, interval=0.4):
        while True:
            try:
                self.tick()
            except Exception:
                # A watcher is a convenience; a watcher that can take the server down
                # with it is not. Whatever went wrong, the next tick tries again.
                pass
            time.sleep(interval)


class DrawioWarmer:
    """Draw a saved draw.io diagram's pictures before anybody asks for them.

    The card's green ring redraws one diagram (`refresh-card.py`), and nearly all of that
    second is draw.io's desktop app starting up to export two SVGs. The reader's own
    sequence gives that time away for free: they save in draw.io, switch to the browser,
    find the card, press — several seconds in which nothing is happening. So this watches
    the files the page's draw.io cards were drawn from (each `assets/<name>-diff.json`
    names its `diagram` and the `drawio-diff.py` line that drew it), and when one is saved
    and has held still for a moment it runs that same line with `--warm`: the exports go
    into draw.io's render cache and nothing else is written. The press then finds them
    there — or, if it lands while the export is still going, waits for that one rather
    than starting a second (`drawio-diff.drawio_export` holds a lock per picture).

    Nothing on the page changes until the reader presses: warming writes no asset and no
    page, so it cannot move the watcher's stamp. A file that changes again while it is
    being warmed is warmed again after."""

    def __init__(self, served_root, root, settle=0.25):
        self.assets = Path(served_root) / "assets"
        self.root = Path(root)
        self.settle = settle
        self._verdicts = {}             # verdict path -> (mtime_ns, (diagram, command))
        self._seen = {}                 # diagram path -> (mtime_ns, size)
        self._pending = {}              # diagram path -> (command, when it last moved)
        self._running = {}              # diagram path -> Popen
        self.started = 0

    def diagrams(self) -> list[tuple[Path, str]]:
        out = []
        for vfile in sorted(self.assets.glob("*-diff.json")):
            try:
                mtime = vfile.stat().st_mtime_ns
            except OSError:
                continue
            held = self._verdicts.get(vfile)
            if not held or held[0] != mtime:
                found = None
                try:
                    doc = json.loads(vfile.read_text(encoding="utf-8"))
                    cmd, rel = doc["rerun"]["command"], doc["diagram"]
                    first = shlex.split(cmd)[0]
                    if first.endswith("drawio-diff.py") and isinstance(rel, str) and rel:
                        found = (self.root / rel, cmd)
                except Exception:
                    found = None
                held = self._verdicts[vfile] = (mtime, found)
            if held[1]:
                out.append(held[1])
        return out

    def tick(self, now=None) -> None:
        now = time.time() if now is None else now
        for path, cmd in self.diagrams():
            try:
                st = path.stat()
                mark = (st.st_mtime_ns, st.st_size)
            except OSError:
                mark = None
            if path not in self._seen:
                self._seen[path] = mark     # the baseline: what the page was drawn from
                continue
            if mark != self._seen[path]:
                self._seen[path] = mark
                if mark is not None:
                    self._pending[path] = (cmd, now)
        for path, (cmd, when) in list(self._pending.items()):
            proc = self._running.get(path)
            if now - when < self.settle or (proc and proc.poll() is None):
                continue
            del self._pending[path]
            try:
                self._running[path] = subprocess.Popen(
                    ["/bin/sh", "-c", f"{cmd} --warm"], cwd=str(self.root),
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, start_new_session=True)
                self.started += 1
            except OSError:
                pass

    def run(self, interval=0.2):
        while True:
            try:
                self.tick()
            except Exception:
                pass                    # a convenience; never the reason the server dies
            time.sleep(interval)


# --------------------------------------------------------------------------- #
# the action registry
# --------------------------------------------------------------------------- #

# What a declared parameter is allowed to be. The command itself never comes from the
# page, so this is not the main gate — the manifest is — but a template like
# `drive-to-cue.js --app {base} --cue {n}` still has two holes in it, and a hole a page
# can fill is a hole an attacker can fill if a page is ever tricked into filling it.
#
# Two locks, deliberately: the value has to match the shape its parameter was declared
# with, *and* it is shell-quoted on the way in. Either alone would do on a good day. The
# pair is what makes a mistake in one of them a bug rather than a shell.
PARAM_SHAPES = {
    "int": re.compile(r"^[0-9]{1,9}$"),
    # A loopback base URL and nothing else. The environments this drives are started on
    # this machine by the command in the bar above it; a `base` pointing anywhere else is
    # not a case that exists, so it is not a case that is allowed.
    "url": re.compile(r"^https?://(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?"
                      r"(?:/[A-Za-z0-9._~!$&'()*+,;=:@%/-]*)?$"),
    "word": re.compile(r"^[A-Za-z0-9._/-]{1,200}$"),
}

_manifest = {"mtime": None, "actions": {}}


def actions(served_root) -> dict:
    """The declared actions, re-read whenever the file underneath has moved.

    Not cached at startup, because one of the actions *is* the rebuild: the drawio rerun
    re-runs the generator, which rewrites review.html and rewrites this manifest beside
    it. A registry read once would answer for the build before the one the reader is
    looking at — which is the exact shape of bug this whole indirection exists to kill.

    A manifest that is missing, unparseable, or not shaped like a manifest yields no
    actions at all rather than an error: the page degrades to clipboard-and-toast, which
    is what it does everywhere this server is not, and that path is the tested one."""
    path = Path(served_root) / ACTIONS_FILE
    try:
        mtime = path.stat().st_mtime_ns
    except OSError:
        _manifest.update(mtime=None, actions={})
        return {}
    if _manifest["mtime"] == mtime:
        return _manifest["actions"]
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        declared = doc["actions"]
        if not isinstance(declared, dict):
            raise TypeError
    except Exception:
        declared = {}
    good = {}
    for name, entry in declared.items():
        if not isinstance(entry, dict) or not isinstance(entry.get("command"), str):
            continue
        params = entry.get("params") or {}
        if not isinstance(params, dict) or any(p not in PARAM_SHAPES for p in params.values()):
            continue
        good[name] = entry
    _manifest.update(mtime=mtime, actions=good)
    return good


def resolve_command(entry: dict, params: dict):
    """`(argv, problem)` — the shell line to run, or the sentence to refuse with.

    Every `{name}` in the declared command must be a parameter the manifest declared, and
    every parameter the manifest declared must arrive. Both halves matter: an undeclared
    hole left unfilled would reach the shell as a literal `{base}`, and a value for a hole
    that does not exist is a caller working from a different manifest than this one."""
    shapes = entry.get("params") or {}
    command = entry["command"]
    for name, value in params.items():
        if name not in shapes:
            return None, f"{name} is not a parameter of this action"
        if not isinstance(value, str) or not PARAM_SHAPES[shapes[name]].match(value):
            return None, f"{name} is not a valid {shapes[name]}"
    for name in shapes:
        if name not in params:
            return None, f"this action needs {name}"
        command = command.replace("{" + name + "}", shlex.quote(params[name]))
    left = re.search(r"\{[A-Za-z_][A-Za-z0-9_]*\}", command)
    if left:
        return None, f"{left.group(0)} was never declared as a parameter"
    # `sh -c` rather than an argv: the declared commands are shell lines by nature —
    # `cd <repo> && ./start-docker.sh up`, or the rerun's three-stage `&&` chain — and
    # that shape is the one the page has always shown the reader to paste. Splitting it
    # would mean the button ran something other than what the box beside it says.
    return ["/bin/sh", "-c", command], None


# `KEY=value`, one per line: what a `scrape: kv` command reports (the host's `db` command,
# for the Running Database row). Upper-case keys only, so a stray log line is not a fact.
KV_IN_OUTPUT = re.compile(r"^([A-Z][A-Z0-9_]*)=(.*)$")

# The last loopback URL a command printed. `start-docker.sh up` ends by printing the port
# it got, and that port is the one thing the page could not know at build time — the whole
# reason there is a box asking the reader to paste it. Scraping it is what turns two
# paste-and-switch-window round trips into one click.
URL_IN_OUTPUT = re.compile(r"https?://(?:localhost|127\.0\.0\.1)(?::[0-9]{1,5})?(?:/\S*)?")


class Run:
    """One command, running, with its tail readable while it runs.

    Readable *while it runs* is the whole design. `./start-docker.sh up` is a docker build:
    minutes, during which it prints layer after layer. A button that blocks until that is
    over is indistinguishable from a button that is broken — the reader clicks it again,
    then gives up and goes to the terminal they were told they would not need. So the POST
    returns a handle immediately and the page polls a tail.

    Only the last `KEEP` lines are held. A docker build prints thousands and the page
    shows six; keeping all of them would be a memory leak with a status bar in front of
    it. The URL scrape runs over every line as it arrives, so it does not depend on the
    interesting line still being inside the window at the end."""

    KEEP = 200
    DEFAULT_TIMEOUT = 40 * 60

    def __init__(self, action_id, entry, argv, cwd, on_done=None):
        self.id = secrets.token_urlsafe(9)
        self.action = action_id
        self.state = "running"
        # When it started, because "is something running" is not the question a reader
        # arrives with — "is the thing running *mine*" is, and the answer is a clock.
        self.started = time.time()
        # How many presses have been handed this run instead of one of their own. Reported
        # rather than counted for its own sake: three joins on one run is three readers who
        # each think they started it.
        self.joins = 0
        self.exit = None
        self.result = {}
        self.reload = bool(entry.get("reload"))
        self._scrape = entry.get("scrape")
        self._on_done = on_done
        try:
            # A ceiling, not a schedule. Nothing here is meant to run for forty minutes;
            # what it stops is a command that wedged on a prompt nobody can answer,
            # holding the reaper open behind it for the rest of the day.
            self._timeout = float(entry.get("timeout") or self.DEFAULT_TIMEOUT)
        except (TypeError, ValueError):
            self._timeout = float(self.DEFAULT_TIMEOUT)
        self._lines = collections.deque(maxlen=self.KEEP)
        self._lock = threading.Lock()
        # Set once the run is over *and* its `on_done` has run — the moment a caller that
        # waits for the run (a draw.io card's redraw, `wait`) can read the tree it left.
        self.finished = threading.Event()
        # What `docker compose` has said so far about the stack this run is bringing up —
        # see `compose_scrape`. Empty for every command that is not a compose up.
        self.compose = {}
        self._proc = subprocess.Popen(
            argv, cwd=str(cwd), stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1, errors="replace",
            # Its own process group, so the timeout can take the whole tree down. A
            # `sh -c 'cd x && ./y'` killed by pid leaves ./y running and unowned.
            start_new_session=True)
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self):
        watchdog = threading.Timer(self._timeout, self._kill)
        watchdog.daemon = True
        watchdog.start()
        try:
            for line in self._proc.stdout:
                line = line.rstrip("\n")
                with self._lock:
                    self._lines.append(line)
                    compose_scrape(self.compose, line)
                    if self._scrape == "url":
                        found = URL_IN_OUTPUT.findall(line)
                        if found:
                            # The last one on the line, and the last line that has one:
                            # `up` prints the URL once at the end, and prints it again to
                            # say it copied it to the clipboard.
                            self.result["base"] = found[-1].rstrip(".,)")
                    elif self._scrape == "kv":
                        kv = KV_IN_OUTPUT.match(line.strip())
                        if kv:
                            self.result[kv.group(1)] = kv.group(2)
        finally:
            watchdog.cancel()
            code = self._proc.wait()
            with self._lock:
                self.exit = code
                # Not unconditional: the watchdog may already have called this failed, and
                # a process killed by a signal reports a plausible-looking code.
                if self.state == "running":
                    self.state = "done" if code == 0 else "failed"
            # After the state is final and outside the lock: whatever this releases (the
            # watcher's hold, for a rerun) must be released on every path out, including
            # the one where the command died, and must not be able to deadlock doing it.
            if self._on_done:
                try:
                    self._on_done(self)
                except Exception:
                    pass
            self.finished.set()

    def _kill(self):
        with self._lock:
            if self.exit is not None:
                return
            self.state = "failed"
            self._lines.append(f"[serve-review] giving up after {self._timeout / 60:.0f} minutes")
        try:
            os.killpg(os.getpgid(self._proc.pid), 15)
        except Exception:
            pass

    def snapshot(self) -> dict:
        with self._lock:
            return {"run": self.id, "action": self.action, "state": self.state,
                    "exit": self.exit, "output": "\n".join(self._lines),
                    "result": dict(self.result), "reload": self.reload,
                    "started": self.started}


# What `docker compose up` says about itself when stdout is not a terminal — the plain
# progress format, one event per line: ` Image petclinic-env-backend:806e3de6 Building`,
# then ` Container petclinic-806e3de6-db-1 Started`. Not the command the page declared but
# the tool underneath it, so a host script that wraps compose in its own words still gets
# its containers watched, and nothing here has to know how that script names things.
COMPOSE_IMAGE_LINE = re.compile(r"^\s*Image\s+(\S+)\s+(Building|Built)\b")
COMPOSE_CONTAINER_LINE = re.compile(r"^\s*Container\s+([A-Za-z0-9][A-Za-z0-9_.-]*)\s+[A-Z][a-z]+\b")

# A Start pressed with Docker Desktop closed died in a second on the host script's
# `docker info` check, and the reader had to go and open Docker by hand (16 Oct 2026).
# Run from the page, the server opens it instead — in the background, without taking
# focus — and waits for its engine, saying so in two lines the page turns into a phase.
# Only on macOS, only when docker exists and does not answer, and only for the Start:
# the copied command is untouched, and a terminal is where its own error belongs.
DEMO_START_ACTION = "demo-env"
DOCKER_STARTING = "[serve-review] Docker Desktop is not running — starting it"
DOCKER_UP = "[serve-review] Docker is up"
DOCKER_PREFLIGHT = (
    'if [ "$(uname)" = Darwin ] && command -v docker >/dev/null 2>&1 '
    '&& ! docker info >/dev/null 2>&1 && open -ga Docker 2>/dev/null; then\n'
    f'  echo "{DOCKER_STARTING}"\n'
    '  i=0\n'
    '  until docker info >/dev/null 2>&1; do\n'
    '    i=$((i+1))\n'
    '    if [ "$i" -ge 180 ]; then\n'
    '      echo "[serve-review] Docker Desktop did not come up within 3 minutes"; exit 1\n'
    '    fi\n'
    '    sleep 1\n'
    '  done\n'
    f'  echo "{DOCKER_UP}"\n'
    'fi\n')


def compose_scrape(facts: dict, line: str) -> None:
    """Fold one output line into what a run knows about the stack it is bringing up:
    `images` (name -> Building|Built, in the order they appeared) and `container`, the
    first container compose named — the handle the project is read off, by label — and
    `docker`, `starting` while the Start waits for Docker Desktop and `up` once it answers."""
    if line == DOCKER_STARTING:
        facts["docker"] = "starting"
        return
    if line == DOCKER_UP:
        facts["docker"] = "up"
        return
    m = COMPOSE_IMAGE_LINE.match(line)
    if m:
        facts.setdefault("images", {})[m.group(1)] = m.group(2)
        return
    m = COMPOSE_CONTAINER_LINE.match(line)
    if m and not facts.get("container"):
        facts["container"] = m.group(1)


def _docker(*args, timeout=5.0) -> str | None:
    """`docker <args>`'s stdout, or None when docker is absent, slow or says no. A poll
    that hangs on a wedged daemon must not hang the page's poller with it."""
    try:
        r = subprocess.run(["docker", *args], capture_output=True, text=True,
                           timeout=timeout, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


# `docker ps` Status column: `Up 4 seconds (healthy)`, `Up 2s (health: starting)`,
# `Exited (3) 2 seconds ago`, `Restarting (1) 1 second ago`, `Created`.
_HEALTH = re.compile(r"\((healthy|unhealthy|health: starting)\)")
_EXIT = re.compile(r"^(?:Exited|Restarting)\s+\((-?\d+)\)")


def container_light(state: str, status: str) -> tuple[str, str, int | None]:
    """`(light, health, exit)` for one container: `light` is the chip's colour —
    `up` (running and healthy, or running with no healthcheck to wait for), `done` (a
    one-shot that exited 0), `starting` (created, or running while its healthcheck is still
    out), `down` (exited non-zero, unhealthy, restarting, dead)."""
    state = (state or "").lower()
    h = _HEALTH.search(status or "")
    health = {"health: starting": "starting"}.get(h.group(1), h.group(1)) if h else ""
    e = _EXIT.match(status or "")
    code = int(e.group(1)) if e else None
    if state == "running":
        light = {"healthy": "up", "unhealthy": "down", "starting": "starting"}.get(health, "up")
    elif state == "exited":
        light = "done" if code == 0 else "down"
    elif state in ("restarting", "dead", "removing"):
        light = "down"
    else:                                   # created, paused, anything compose adds later
        light = "starting"
    return light, health, code


# One JSON object per container, the service named by its own label rather than fished
# out of `{{json .}}`'s comma-joined label string, where a value with a comma in it (a
# multi-file `config_files`) would split in the wrong place.
PS_FORMAT = ('{"Names":{{json .Names}},"State":{{json .State}},"Status":{{json .Status}},'
             '"Service":{{json (.Label "com.docker.compose.service")}}}')


def parse_compose_ps(text: str) -> list[dict]:
    """The rows of `docker ps -a --format PS_FORMAT` for one project, one JSON object
    per line, as the chips want them: service, container, light, health, exit. Sorted by
    service so the chips stand still while their colours change."""
    rows = []
    for raw in (text or "").splitlines():
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        # `Service` is what PS_FORMAT asks for; a plain `{{json .}}` row only has the
        # labels as one comma-joined string, read as a fallback.
        labels = dict(kv.split("=", 1) for kv in str(row.get("Labels") or "").split(",")
                      if "=" in kv)
        service = row.get("Service") or labels.get("com.docker.compose.service")
        name = str(row.get("Names") or "").split(",")[0]
        light, health, code = container_light(str(row.get("State") or ""),
                                              str(row.get("Status") or ""))
        rows.append({"service": str(service or name),
                     "name": name, "light": light, "state": str(row.get("State") or ""),
                     "status": str(row.get("Status") or ""), "health": health,
                     "exit": code})
    rows.sort(key=lambda r: (r["service"], r["name"]))
    return rows


# A line that says why, as against a frame of the stack trace under it. Spring Boot dies
# on a bad datasource with eighty lines whose last is `... 28 common frames omitted`; the
# reason is the deepest `Caused by:` above it, which is the line a red chip should show.
_REASON = re.compile(r"caused by:|error|exception|fatal|failed|refused|denied|not found|"
                     r"cannot|could not|unable to|no such", re.I)
_FRAME = re.compile(r"^(?:at\s|\.\.\.\s|\d+\s+common frames|~\[|\^)")


def reason_line(text: str) -> str:
    """The line of a container's last output that best says why it died: the last
    `Caused by:` if there is one, else the last line that sounds like an error and is not a
    stack frame, else simply the last line."""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    if not lines:
        return ""
    caused = [ln for ln in lines if ln.lower().startswith("caused by:")]
    if caused:
        return caused[-1][:300]
    for ln in reversed(lines):
        if not _FRAME.match(ln) and _REASON.search(ln):
            return ln[:300]
    return lines[-1][:300]


def last_log_line(name: str) -> str:
    """Why a container died, out of what it printed last, stdout and stderr together: on a
    red chip it is the reason, the one line a reader would otherwise have gone to Docker
    Desktop to find."""
    try:
        r = subprocess.run(["docker", "logs", "--tail", "200", name], capture_output=True,
                           text=True, timeout=5, stdin=subprocess.DEVNULL, errors="replace")
    except (OSError, subprocess.SubprocessError):
        return ""
    return reason_line((r.stdout or "") + "\n" + (r.stderr or ""))


_PROJECT_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


def compose_status(run, docker=None, log_line=None) -> dict:
    """What the Demo tab's chips draw for one Start: the images being built while there are
    no containers yet, then one row per container of the compose project the run created.

    The project is never guessed from the declared command. It is read off the first
    container compose itself named in the run's output, by the label compose put on it —
    so it is right for any host script, and empty (no chips, the row as it always was)
    for a Start that found its stack already up and printed no container at all."""
    # Looked up per call rather than bound as defaults, so a test can stand in for docker.
    docker = docker or _docker
    log_line = log_line or last_log_line
    with run._lock:
        facts = {"images": dict(run.compose.get("images") or {}),
                 "container": run.compose.get("container"),
                 "project": run.compose.get("project"),
                 "docker": run.compose.get("docker") or ""}
        running = run.state == "running"
    out = {"run": run.id, "state": run.state, "project": facts["project"] or "",
           "docker": facts["docker"],
           "images": [{"image": k, "state": v} for k, v in facts["images"].items()],
           "containers": [], "up": 0, "total": 0}
    project = facts["project"]
    if not project and facts["container"]:
        got = docker("inspect", "--format",
                     '{{index .Config.Labels "com.docker.compose.project"}}',
                     facts["container"])
        project = (got or "").strip()
        if project and _PROJECT_NAME.match(project):
            with run._lock:
                run.compose["project"] = project
            out["project"] = project
        else:
            project = ""
    if not project:
        return out
    rows = parse_compose_ps(docker("ps", "-a", "--filter",
                                   f"label=com.docker.compose.project={project}",
                                   "--format", PS_FORMAT) or "")
    for row in rows:
        if row["light"] == "down":
            # Only the red ones, and only these few lines: a `docker logs` per container
            # per second while ten of them come up would be the poll costing more than the
            # thing it watches.
            row["tip"] = log_line(row["name"])
    out["containers"] = rows
    out["total"] = len(rows)
    out["up"] = sum(r["light"] in ("up", "done") for r in rows)
    out["running"] = running
    return out


# Keyed by run id, and kept after the process exits: the page polls for the final state,
# and a run that vanished the instant it finished would be indistinguishable from a run
# id the server never issued. Bounded, because this process is meant to be forgettable.
RUNS: "collections.OrderedDict[str, Run]" = collections.OrderedDict()
RUNS_LOCK = threading.Lock()
RUNS_KEEP = 40


def start_run(action_id, params, served_root):
    """`(Run, problem, status)`. The id is looked up; the command never comes from the caller."""
    # Tab-narrowed ids (`__rerun__:sequence`, `__rerun_tests__:requirements`) included: the
    # part before the colon is what says which door it has to come through.
    if action_id.split(":", 1)[0] in RERUN_ACTIONS:
        # They are in the manifest now, because that is where their command lives — but
        # they are not reachable here. `/__rerun__` and `/__rerun_ai__` carry the shared
        # lock, the watcher hold and, for the paid one, the confirmation in front of it;
        # a second door onto the same command through `/__run__` would have none of those,
        # and the one it would skip first is the $5.
        return None, f"{action_id} has an endpoint of its own; ask for it there", 400
    entry = actions(served_root).get(action_id)
    if entry is None:
        # Deliberately the same answer for "no manifest", "no such action" and "this build
        # stopped declaring it": all three mean the page is asking for something this
        # server is not offering, and distinguishing them only helps someone enumerating.
        return None, f"{action_id} is not an action this review declares", 404
    with RUNS_LOCK:
        for run in reversed(RUNS.values()):
            if run.action == action_id and run.state == "running":
                # A second click while the docker build is still going is not a second
                # build — it is a reader who could not tell the first one had started.
                # Hand back the run already in flight and let the page show its tail.
                return run, None, 200
    argv, problem = resolve_command(entry, params)
    if problem:
        return None, problem, 400
    if action_id == DEMO_START_ACTION:
        argv = argv[:2] + [DOCKER_PREFLIGHT + argv[2]]
    cwd = entry.get("cwd") or (ROOT if ROOT else Path(served_root))
    if not Path(cwd).is_dir():
        return None, f"{cwd} is not a directory on this machine", 500
    return remember(Run(action_id, entry, argv, cwd)), None, 200


def remember(run: Run) -> Run:
    with RUNS_LOCK:
        RUNS[run.id] = run
        while len(RUNS) > RUNS_KEEP:
            _, old = RUNS.popitem(last=False)
            if old.state == "running":       # never evict one still going
                RUNS[old.id] = old
                break
    return run


def rerun_plan(served_root):
    """`(argv, cwd)` for the header's Rerun, or None when this page cannot have one.

    Both conditions are about honesty rather than safety — the command is ours, not the
    page's:

    - **`refresh-report.py` has to be beside us.** A directory somebody copied out of a
      run and served by hand has no skill behind it to rebuild it with.
    - **the review directory has to sit inside the repository.** `run-steps.py` writes to
      a *relative* `.human-review/assets` and reads `human-review.json` out of the working
      directory, so the producers only land where the page is reading from when the rerun
      is launched from the repository root. Anywhere else it would rebuild the page next
      to evidence it never refreshed — the one outcome nobody can tell from success.

    `--steps static` and not `cheap`: the producers that need nothing up (see
    `refresh-report.STATIC_STEPS`). Nothing turns the model's half on — `refresh-report.py`
    builds `--no-model` unless asked for `--allow-model`, and this never asks — so a click
    cannot buy a privacy verdict, and it refuses outright to build a page whose findings,
    requirements matrix or test catalogue are missing.
    """
    if ROOT is None or not REFRESH.is_file():
        return None
    try:
        rel = Path(served_root).resolve().relative_to(ROOT.resolve())
    except ValueError:
        return None
    # The command itself comes out of the manifest the build wrote, not from here. It used
    # to be assembled in this function *and* printed, differently, by the page — the band
    # in the Review tab put `cd <repo> && refresh-report.py --dir … --steps static` on the
    # clipboard while this ran `python refresh-report.py --dir … --steps static --no-serve`.
    # Same intent, two authors, and they had already drifted by an interpreter and a flag.
    # One string now: the build declares it, the page copies it, this runs it.
    entry = actions(served_root).get(RERUN_ACTION)
    if entry:
        return (["/bin/sh", "-c", entry["command"]], ROOT)
    # A page from a build older than the declaration still reruns. Kept because the
    # alternative is a masthead button that goes away when the reader upgrades the skill
    # and has not yet rebuilt the page the upgrade is for.
    return ([sys.executable, str(REFRESH), "--dir", str(rel),
             "--steps", "static", "--no-serve"], ROOT)


def rerun_ai_command(rel) -> str:
    """The shell line behind **Rerun + AI**, as one string.

    One line and not two argv lists because it is two programs in a fixed order and the
    order is the whole claim: the model writes the matrix and the catalogue, *then* the
    build turns them into the page. Reversed, the click would rebuild the page from the
    matrix it is about to replace and the reader would be looking at the old one under a
    green tick.

    `&&` and not `;`: a model step that failed must not be followed by a build that hides
    it. `refresh-report.py` refuses to build without the pair anyway, but "refuses" and
    "was never asked" are different lines in the log a reader is about to read.

    Exposed as a function because the page prints this command beside the button (the
    parenthesised command every action on the page now carries), and a page printing a
    different line from the one the button runs is the only failure mode that control has.
    """
    return (f"{shlex.quote(sys.executable)} {shlex.quote(str(MODEL_STEP))}"
            f" --dir {shlex.quote(str(rel))}"
            f" && {shlex.quote(sys.executable)} {shlex.quote(str(REFRESH))}"
            f" --dir {shlex.quote(str(rel))} --steps static --allow-model --no-serve")


def rerun_ai_plan(served_root):
    """`(argv, cwd)` for **Rerun + AI**, or None when this page cannot have one.

    The same two honesty conditions as `rerun_plan` — the programs have to be beside us,
    and the review directory has to sit inside the repository so the producers land where
    the page is reading from — plus a third: `rerun-model.py` has to be there too. It is
    the half nothing else can fake, so a server without it offers the free button and not
    this one, rather than offering a button that quietly does less than its label."""
    if ROOT is None or not REFRESH.is_file() or not MODEL_STEP.is_file():
        return None
    try:
        rel = Path(served_root).resolve().relative_to(ROOT.resolve())
    except ValueError:
        return None
    entry = actions(served_root).get(RERUN_AI_ACTION)
    if entry:
        return (["/bin/sh", "-c", entry["command"]], ROOT)
    return (["/bin/sh", "-c", rerun_ai_command(rel)], ROOT)


TAB_ID = re.compile(r"^[a-z][a-z0-9_-]{0,40}$")


def rerun_action(ai: bool, mode: str | None) -> str:
    """Which manifest id a press on `/__rerun__` or `/__rerun_ai__` names, by its mode."""
    if mode == "mutagent":
        return MUTAGENT_ACTION if ai else MUTAGENT_RUN_ACTION
    return (RERUN_AI_ACTION if ai else
            RERUN_TESTS_ACTION if mode == "tests" else RERUN_ACTION)


def tab_rerun_plan(served_root, ai: bool, tab: str, mode: str | None = None):
    """`(argv, cwd)` for one tab's ↻ (or ↻+AI), or None when the build declared none.

    Only ever out of the manifest: a tab's rerun is `refresh-report.py --steps <that tab's
    producers>`, and which producers those are is the build's answer, not the caller's. The
    tab name is a key into the manifest and nothing else — it never reaches a shell."""
    if ROOT is None or not TAB_ID.match(tab or ""):
        return None
    entry = actions(served_root).get(f"{rerun_action(ai, mode)}:{tab}")
    if not entry:
        return None
    return (["/bin/sh", "-c", entry["command"]], ROOT)


#: How long `POST /__rerun__ {card}` holds the request open for the redraw to finish, so
#: the answer *is* the new card — about a second when it goes the fast way. Past this the
#: page is handed the running run and polls it like any other.
CARD_WAIT = 20.0

# What a draw.io card redraw leaves for the page: the card's new markup, as spliced into
# `review.html` (`refresh-card.py`).
CARD_FILE = ".card-{name}.html"


def card_rerun_plan(served_root, card: str):
    """`(argv, cwd)` for one draw.io card's own ring, or None when the build declared none.

    Out of the manifest like a tab's (`diagrams.card_rerun_html` declares it as
    `__rerun__:card:<name>`): the name is a key, never a command."""
    if ROOT is None or not TAB_ID.match(card or ""):
        return None
    entry = actions(served_root).get(f"{RERUN_ACTION}:card:{card}")
    if not entry:
        return None
    return (["/bin/sh", "-c", entry["command"]], ROOT)


def card_markup(served_root, card: str) -> str | None:
    """The card a finished redraw left beside the page, or None (it rebuilt the page)."""
    try:
        return (Path(served_root) / CARD_FILE.format(name=card)).read_text(encoding="utf-8")
    except OSError:
        return None


def rerun_tests_plan(served_root):
    """`(argv, cwd)` for the masthead's ↺⏳, or None when the build declared none.

    Only out of the manifest, like a tab's: which producers are slow is the build's answer
    (`actions.declare_rerun_tests_action`), and there is no fallback command — a page built
    before the button existed has no button to press."""
    if ROOT is None:
        return None
    entry = actions(served_root).get(RERUN_TESTS_ACTION)
    if not entry:
        return None
    return (["/bin/sh", "-c", entry["command"]], ROOT)


def start_rerun(served_root, ai=False, tab: str | None = None, mode: str | None = None,
                card: str | None = None):
    """`(Run, problem, status)` for `POST /__rerun__` and `POST /__rerun_ai__`.

    One rerun at a time — **across both endpoints** — and a second click joins the first
    rather than being refused: two `refresh-report.py` runs over one directory would have
    the second build reading assets the first is halfway through rewriting, and the AI one
    ends in a `refresh-report.py` of its own, so the free button and the paid one are two
    names for the same collision. The lock is the join — there is no second process to
    serialise — and it holds across tabs, because RUNS is per server, not per page.

    Joining across the two is deliberate rather than convenient. Pressing Rerun while
    Rerun + AI is working must not start a second build, and it must not *refuse* either:
    the reader who pressed it could not tell the first one had started, and handing them
    the run in flight is the only answer that shows them what is actually happening. The
    paid one is never started by a click that asked for the free one — a join hands back a
    running Run, it does not launch anything — so the worst case is a reader who gets more
    than they asked for and is told so by the tail they are watching.
    """
    if card and not ai and mode is None:
        plan = card_rerun_plan(served_root, card)
        if plan is None:
            return None, f"the {card} card has no redraw here", 404, False
    elif tab:
        plan = tab_rerun_plan(served_root, ai, tab, mode)
        if plan is None:
            what = ("Mutagent press" if mode == "mutagent" else "paid rerun" if ai
                    else "test run" if mode == "tests" else "rerun")
            return None, f"the {tab} tab has no {what} here", 404, False
    elif mode == "tests":
        plan = rerun_tests_plan(served_root)
        if plan is None:
            return None, "this page declares no test run", 404, False
    else:
        plan = rerun_ai_plan(served_root) if ai else rerun_plan(served_root)
    if plan is None:
        return None, ("this page has no model step behind it" if ai
                      else "this page has no refresh program behind it"), 404, False
    with RUNS_LOCK:
        for run in reversed(RUNS.values()):
            if run.action in RERUN_ACTIONS and run.state == "running":
                if ai:
                    # The paid one is never joined, and this is the change. A silent join
                    # is the right answer for the free button — the reader could not tell
                    # the first one had started and the run in flight is what they wanted.
                    # For this one it is the wrong answer twice over: they are not told
                    # what they joined, so a run somebody else started an hour ago over a
                    # working tree three commits older looks like the one they just asked
                    # for; and when it turns out not to be, the only way out is to press
                    # again and pay again. It happened, and it cost eight dollars.
                    #
                    # So: refused, with the run named, and the decision handed back. 409
                    # rather than 200, because "yours did not start" is the fact the page
                    # has to be able to tell from "yours started".
                    started = time.strftime("%H:%M", time.localtime(run.started))
                    which = ("a paid run" if run.action in PAID_ACTIONS
                             else "a rerun")
                    return (run, f"{which} started at {started} is still going; wait for "
                            "it, then decide \u2014 it may already be doing what you want, "
                            "and it may be building from a working tree that has moved "
                            "since.", 409, False)
                run.joins += 1
                return run, None, 200, True
    argv, cwd = plan
    if WATCHER:
        WATCHER.hold()
    try:
        run = Run(rerun_action(ai, mode), {"reload": True}, argv, cwd,
                  on_done=lambda _r: WATCHER and WATCHER.release())
    except Exception:
        # A hold whose run never started is a watcher that never reloads anything again.
        if WATCHER:
            WATCHER.release()
        raise
    return remember(run), None, 200, False


def runs_in_flight() -> bool:
    with RUNS_LOCK:
        return any(r.state == "running" for r in RUNS.values())


# --------------------------------------------------------------------------- #
# who is allowed to ask
# --------------------------------------------------------------------------- #

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}


def _host_of(value: str) -> str:
    """The host out of a Host header or an Origin, lowercased, brackets kept off IPv6."""
    value = (value or "").strip().lower()
    if "://" in value:
        value = value.split("://", 1)[1]
    value = value.split("/", 1)[0]
    if value.startswith("["):
        return value.partition("]")[0].lstrip("[")
    return value.rsplit(":", 1)[0] if ":" in value else value


_PR_THREADS_CACHE: dict = {"at": 0.0, "answer": None}
_PR_THREADS_LOCK = threading.Lock()


def pr_threads_target(root) -> tuple[str, int] | None:
    """`(owner/name, number)` of the PR this review pushed its comments to, from the push's
    own record; None when nothing was pushed — there are no threads to ask about."""
    try:
        rec = json.loads((Path(root) / "pr-comments.posted.json").read_text(encoding="utf-8"))
        return (str(rec["repo"]), int(rec["pr"])) if rec.get("repo") and rec.get("pr") else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def pr_threads(root) -> dict:
    """`{"resolved": [first comment id, …], "open": n}` over the PR's review threads, the
    ids the page's `#discussion_r<id>` links end in. `{"error": …}` when GitHub cannot be
    asked; the page then leaves every card as it was."""
    with _PR_THREADS_LOCK:
        if _PR_THREADS_CACHE["answer"] and time.time() - _PR_THREADS_CACHE["at"] < PR_THREADS_TTL:
            return _PR_THREADS_CACHE["answer"]
        target = pr_threads_target(root)
        forge = api_forge()
        if not target or not forge.available():
            return {"error": "no pushed PR comments, or no gh"}
        answer = forge.review_threads(*target)
        if "error" in answer:
            return answer
        _PR_THREADS_CACHE.update(at=time.time(), answer=answer)
        return answer


def refuse_reason(headers) -> str | None:
    """None when this request may act on the reader's machine; the reason otherwise.

    Any page open in the browser can `fetch('http://127.0.0.1:7654/…')`. Same-origin
    policy stops it *reading* the answer — it does not stop the request arriving, and an
    action server does not need its answer read to have already done the thing. So three
    checks, none of which is sufficient alone:

    - **Host.** A name someone else controls can be pointed at 127.0.0.1 (DNS rebinding),
      after which the attacker's page and this server are same-origin as far as the
      browser is concerned and every other check passes. The cure is to notice that the
      request arrived addressed to a name that is not loopback, and refuse it.
    - **Sec-Fetch-Site.** The browser states, unforgeably by script, where the request came
      from. `same-origin` is the page we served. `none` is a typed URL or a bookmark — no
      page involved, so nothing to be tricked. `same-site` and `cross-site` are refused.
    - **Origin**, when present, has to be this same loopback origin.

    Older browsers send no Sec-Fetch-Site, which is why POST + `Content-Type:
    application/json` matters on top of all this: it is not a CORS-simple request, so a
    cross-origin caller has to preflight, and this server answers no preflight at all."""
    host = _host_of(headers.get("Host", ""))
    if host and host not in LOOPBACK_HOSTS:
        return f"this server answers on loopback only, not to {host}"
    site = (headers.get("Sec-Fetch-Site") or "").strip().lower()
    if site and site not in ("same-origin", "none"):
        return f"a {site} request may not drive this machine"
    origin = headers.get("Origin")
    if origin and origin.strip().lower() != "null":
        if _host_of(origin) not in LOOPBACK_HOSTS:
            return f"{origin} is not this review"
        if headers.get("Host") and origin.split("//", 1)[-1] != headers["Host"].strip():
            return f"{origin} is not the origin this page was served from"
    return None


class Handler(http.server.SimpleHTTPRequestHandler):
    root = "."
    last_seen = time.time()
    hits = 0
    opens = 0
    runs = 0
    # Issued per process, never written to disk, and handed out only over /__human_review__
    # — which is same-origin-guarded and whose body a cross-origin caller cannot read. The
    # design note asked whether to inject this into the HTML as a <meta> at serve time
    # instead; it is not done, because serving the page through a rewriter means owning
    # Content-Length, Range and the no-store dance for the one file whose byte-for-byte
    # fidelity matters most, in exchange for nothing the probe response does not already
    # give. The page holds the token in memory for the life of the tab.
    token = ""

    def reply_json(self, payload, status=200):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def reply_text(self, text, status):
        body = text.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        Handler.last_seen = time.time()
        route = self.path.split("?")[0]
        if route not in (RUN, RERUN, RERUN_AI, EDITOR_OPEN, REVEAL, REVEAL_FOLDER, STOP,
                         OPEN_DB, OPEN_PR, OPEN_BRUNO):
            self.reply_text("no", 404)
            return
        problem = refuse_reason(self.headers)
        if problem:
            self.reply_text(problem, 403)
            return
        # Insisted on rather than merely accepted. A form post cannot set this header, so
        # requiring it is what forces any cross-origin caller through a preflight this
        # server does not answer — the browser then never sends the request at all.
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            self.reply_text("this endpoint takes application/json", 415)
            return
        if Handler.token and self.headers.get("X-Human-Review-Token") != Handler.token:
            self.reply_text("this page was not served by this server", 403)
            return
        # Drained either way, rerun included: an unread body on a keep-alive connection is
        # the next request as far as the parser is concerned.
        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) or b"{}"
        except Exception:
            self.reply_text("could not read the request body", 400)
            return
        if route == STOP:
            # Not under a run: `start-docker.sh up` is a child of this process, and the
            # reaper refuses to orphan it for the same reason.
            if runs_in_flight():
                self.reply_text("a run is still going — stop it after it finishes", 409)
                return
            self.reply_json({"stopping": os.getpid()})
            # From another thread: shutdown() waits for serve_forever, which is waiting
            # for this very handler to return.
            threading.Thread(target=Handler.httpd.shutdown, daemon=True).start()
            return
        if route == EDITOR_OPEN:
            if ROOT is None or not Path(ROOT).is_dir():
                self.reply_text("this page was not served from a checkout", 404)
                return
            # `how` says which it was — the page words its toast on it — and the prompt
            # the page then offers comes from the poll, which already holds those facts.
            # `ide` in the body picks the editor; the press is about the chosen one, never
            # a fallback to the other — "open IntelliJ" must not open VS Code.
            ide = wanted_ide(_field(raw, "ide"))
            if ide is None:
                self.reply_json({"opened": str(ROOT), **(open_editor(Path(ROOT)) or {})})
            else:
                self.reply_json({"opened": str(ROOT), "ide": ide,
                                 **(open_editor(Path(ROOT), ide) or {})})
            return
        if route == REVEAL:
            try:
                page = (json.loads(raw) or {}).get("page")
            except Exception:
                page = None
            target = served_file(Handler.root, page)
            if target is None:
                self.reply_text("that page is not a file this server serves", 404)
                return
            reveal_in_finder(target)
            self.reply_json({"revealed": str(target)})
            return
        if route == OPEN_DB:
            url = db_jdbc_url(last_db_facts() or {})
            if ROOT is None or url is None:
                self.reply_text("No running database known yet: start the app first", 409)
                return
            tool = _field(raw, "tool") or "idea"
            if tool == "dbeaver":
                if dbeaver_app() is None:
                    self.reply_text("DBeaver is not installed", 404)
                    return
                try:
                    done = open_db_in_dbeaver(url)
                except OSError as e:
                    self.reply_text(f"DBeaver: {e}", 502)
                    return
                if done is None:
                    self.reply_text("DBeaver has to restart once to load the PostgreSQL "
                                    "driver, and would not quit — close it, then click again",
                                    409)
                    return
                self.reply_json({"url": url, **done})
                return
            if tool == "sqldeveloper":
                if sqldeveloper_app() is None:
                    self.reply_text("SQL Developer is not installed", 404)
                    return
                try:
                    done = open_db_in_sqldeveloper(url)
                except OSError as e:
                    self.reply_text(f"SQL Developer: {e}", 502)
                    return
                if done is None:
                    self.reply_text("SQL Developer would not quit (an unsaved worksheet?) "
                                    "— close it, then click again", 409)
                    return
                self.reply_json({"url": url, **done})
                return
            done = open_db_in_idea(Path(ROOT), url) or launch_idea_for_db(Path(ROOT), url)
            self.reply_json({"url": url, **done})
            return
        if route == OPEN_PR:
            # IntelliJ only: VS Code's *in VS Code* is the extension's own URI, which the page
            # hands the OS after `EDITOR_OPEN` has raised the window. Nothing is launched here.
            # A pull request's own URL, nothing after its number (the forge's `pull_root`).
            url = _field(raw, "url")
            if not isinstance(url, str) or pull_root(url) != url:
                self.reply_text("that is not a pull request's URL", 400)
                return
            if ROOT is None or not Path(ROOT).is_dir():
                self.reply_text("this page was not served from a checkout", 404)
                return
            done, why = open_pr_in_idea(Path(ROOT), url)
            if done is None:
                self.reply_text(why or f"No IntelliJ window has {ROOT} open: press the red "
                                "IntelliJ logo in the header to connect it, then click again", 409)
                return
            self.reply_json(done)
            return
        if route == OPEN_BRUNO:
            # The page names the request; what is written is a `.bru` built from it here,
            # into a folder of the server's own, and what is launched is Bruno on that folder.
            req = bruno_request(_field(raw, "request"), _field(raw, "title") or "", ROOT)
            if req is None:
                self.reply_text("that is not an HTTP request Bruno can be handed", 400)
                return
            if bruno_app() is None:
                self.reply_text("Bruno is not installed in /Applications", 409)
                return
            folder = bruno_folder()
            target = write_bruno_request(folder, req)
            selected = open_selected_in_bruno(folder, target, bruno_name(req))
            self.reply_json({"collection": str(folder), "file": target.name,
                             "selected": selected,
                             "name": bruno_name(req), "environment": BRUNO_ENV,
                             "variable": req["var"], "value": req["default"]})
            return
        if route == REVEAL_FOLDER:
            rel = _field(raw, "path")
            found = checkout_folder(ROOT, rel)
            if found is None:
                self.reply_text("that is not a folder in this checkout", 404)
                return
            ide = wanted_ide(_field(raw, "ide"))
            if ide is None:
                done = reveal_folder(*found)
                app, fell = "vscode", False
            else:
                app, fell = pick_ide(ide, *found)
                done = reveal_folder(*found, app)
            if done is None:
                self.reply_text(f"No {IDES[app]} window has {ROOT} open: press the "
                                f"red {IDES[app]} logo in the header to connect it, "
                                "then click the box again", 409)
                return
            self.reply_json({"revealed": str(found[1]), **done,
                             **({"ide": app, "fallback": fell} if ide else {})})
            return
        if route in (RERUN, RERUN_AI):
            # No id and no parameters: there is exactly one thing each of these asks for,
            # and the command behind it is the server's own, not something the page named.
            # Which of the two is in the URL, not in the body — a paid verb must not be
            # reachable by a field a caller can flip.
            # One optional field: `tab`, which narrows the rerun to that tab's producers.
            # It names a manifest entry the build wrote, never a command, so the paid verb
            # is still only reachable through its own URL.
            # And `mode: "tests"` on the free one only: run the suites before re-deriving.
            # And `card`, on the free one only: one draw.io card's own ring, which redraws
            # that picture and splices it into the page — answered when it is done.
            try:
                req = json.loads(raw) or {}
                tab, mode, card = req.get("tab"), req.get("mode"), req.get("card")
            except Exception:
                tab = mode = card = None
            tab = tab if isinstance(tab, str) and tab else None
            # `mode: "mutagent"` on either: the 🧬 pair, paid on `/__rerun_ai__`, free here.
            mode = (mode if mode == "mutagent" or (mode == "tests" and route == RERUN)
                    else None)
            card = card if isinstance(card, str) and card and route == RERUN else None
            run, problem, status, joined = start_rerun(Handler.root, ai=route == RERUN_AI,
                                                       tab=tab, mode=mode, card=card)
            if problem:
                # The refusal carries the run it is refusing for. A sentence alone would
                # leave the page unable to show the reader *what* is going on, which is
                # the whole of what they need before deciding to spend again.
                body = dict(run.snapshot(), error=problem) if run else {"error": problem}
                self.reply_json(body, status)
                return
        else:
            joined, card = False, None
            try:
                body = json.loads(raw)
                action_id, params = body["id"], body.get("params") or {}
                if not isinstance(action_id, str) or not isinstance(params, dict):
                    raise TypeError
            except Exception:
                self.reply_text("expected {id, params}", 400)
                return
            run, problem, status = start_run(action_id, params, Handler.root)
        if problem:
            self.reply_text(problem, status)
            return
        Handler.runs += 1
        if card and not joined and run.finished.wait(CARD_WAIT):
            # The card's redraw is a second or so: answered with its outcome rather than a
            # handle to poll, which would add up to a poll interval to every press. The new
            # card rides along, and the watcher's stamp is moved now and handed over too, so
            # the page that swaps the card in is not then reloaded for the same change.
            out = dict(run.snapshot(), joined=False)
            fresh = card_markup(Handler.root, card) if run.state == "done" else None
            if fresh is not None:
                out["card"] = fresh
            if WATCHER:
                out["stamp"] = WATCHER.settle()
            self.reply_json(out)
            return
        # `joined` and not silence: a press that handed back somebody else's run looks
        # exactly like a press that started one, and the page has to be able to say which.
        self.reply_json(dict(run.snapshot(), joined=joined))

    def do_GET(self):
        # Everything but the watch poll. The reaper asks "is anyone using this server?",
        # and a tab parked on the report asks for the stamp every second whether or not
        # anybody is in front of it. Counting that as use would mean a page left open on
        # a second monitor keeps a server alive until the machine reboots, which is the
        # exact artifact `--idle-minutes` exists to prevent.
        watching = self.path.split("?")[0] in (WATCH, EDITOR)
        if not watching:
            Handler.last_seen = time.time()
        if self.path.split("?")[0] == EDITOR:
            problem = refuse_reason(self.headers)
            if problem:
                self.reply_text(problem, 403)
                return
            q = urllib.parse.parse_qs(self.path.partition("?")[2])
            # The server's own checkout over the one the page names: the press opens ROOT,
            # so the colour has to be about ROOT, or green and the press disagree again.
            # `ide` only when the page sent one: the badge of a page built before the
            # picker asks exactly what it always asked.
            ide = wanted_ide(q.get("ide", [""])[0])
            self.reply_json(editor_state(q.get("sha", [""])[0],
                                         str(ROOT) if ROOT else q.get("root", [""])[0],
                                         q.get("branch", [""])[0],
                                         **({"ide": ide} if ide else {})))
            return
        if watching:
            # Guarded like the rest: the answer is a fact about the reader's disk, and
            # a stamp that moves is a side channel onto when they are building.
            problem = refuse_reason(self.headers)
            if problem:
                self.reply_text(problem, 403)
                return
            self.reply_json(WATCHER.answer() if WATCHER else {"stamp": ""})
            return
        if self.path.split("?")[0] == MARKER:
            # `hits` is here so a caller can tell "the panel reloaded" from "the
            # panel is showing what it already had" — the two look identical from
            # outside, and an embedded browser that quietly kept the previous
            # build is the failure this whole step exists to avoid.
            #
            # The action list rides along because this is also the page's capability
            # probe, and "am I served?" was never the question worth asking: a button
            # needs to know whether *its own verb* exists here, and a build that stopped
            # declaring one has to be able to take it away again.
            problem = refuse_reason(self.headers)
            if problem:
                # Guarded like the endpoints it advertises, and for one concrete reason
                # beyond symmetry: the body carries the token, and a refusal that still
                # answers hands the key out with the lock.
                self.reply_text(problem, 403)
                return
            declared = actions(Handler.root)
            self.reply_json({MARKER_KEY: 1,
                             "served": str(Path(Handler.root).resolve()),
                             "pid": os.getpid(), "hits": Handler.hits,
                             "opens": Handler.opens, "runs": Handler.runs,
                             "token": Handler.token,
                             "stop": True,
                             # The footer's path turns into a Finder link only where this
                             # is said: a server started before /__reveal__ existed would
                             # answer the press with a bare 404.
                             "reveal": True,
                             # And a Structure box into its folder in VS Code: absent from
                             # an older server, so its boxes keep their github.com links.
                             "revealFolder": ROOT is not None,
                             # And the Running DB link into IntelliJ's Database view.
                             "openDb": ROOT is not None,
                             # And the PR line's *in IntelliJ* into its Pull Requests view.
                             "openPr": ROOT is not None,
                             # And a request arrow's Bruno button into Bruno itself; without
                             # it the button copies the request as cURL.
                             "openBruno": bruno_app() is not None,
                             # And the Running DB row's DBeaver / SQL Developer buttons.
                             "openDbeaver": ROOT is not None and dbeaver_app() is not None,
                             "openSqlDeveloper": ROOT is not None
                                                 and sqldeveloper_app() is not None,
                             # The baseline the page was served against. Empty when
                             # nothing is watching, which is how the page knows not to
                             # poll — a build that stopped watching takes the reload
                             # away from a tab that is still open, same as the actions.
                             "watch": WATCHER.stamp if WATCHER else "",
                             # Whether the header's Rerun has anything behind it here.
                             # Answered rather than assumed, for the reason every other
                             # control on this page is: a button drawn live that turns
                             # out not to apply has already been clicked by then.
                             "rerun": bool(rerun_plan(Handler.root)),
                             # Whether the Review tab can ask which PR threads are resolved.
                             "prThreads": pr_threads_target(Handler.root) is not None,
                             # And whether the paid one has anything behind it. A separate
                             # answer because it needs a program the free one does not,
                             # and a page that inferred the second from the first would
                             # draw a $5 button over a server that cannot honour it.
                             "rerunAi": bool(rerun_ai_plan(Handler.root)),
                             # Whether any tab declared a run-the-suites press.
                             "rerunTests": ROOT is not None and any(
                                 k.startswith(RERUN_TESTS_ACTION + ":") for k in declared),
                             # And whether the masthead's ↺⏳ (every slow step) has one.
                             "rerunTestsAll": bool(rerun_tests_plan(Handler.root)),
                             # And the Tests tab's 🧬 Mutagent pair, each declared or not.
                             "mutagent": ROOT is not None and any(
                                 k.startswith(MUTAGENT_ACTION + ":") for k in declared),
                             "mutagentRun": ROOT is not None and any(
                                 k.startswith(MUTAGENT_RUN_ACTION + ":") for k in declared),
                             # What the paid button should say it costs, out of what this
                             # page's own paid runs have cost. Answered here rather than
                             # written into the markup, because the markup is built once
                             # and the price is a fact that moves every time somebody
                             # presses the button.
                             "price": price_estimate(Handler.root,
                                                     will=rerun_model("model", ROOT)),
                             # And every priced paid press's own, by the kind the
                             # button names in `data-price` — the Demo tab's film script
                             # is not the matrix and must not quote the matrix's figure.
                             "prices": {kind: price_estimate(Handler.root, *how,
                                                             will=rerun_model(kind, ROOT))
                                        for kind, how in PRICED_RUNS.items()},
                             "actions": {name: {"params": e.get("params") or {},
                                                "reload": bool(e.get("reload")),
                                                "label": e.get("label") or ""}
                                         for name, e in declared.items()}})
            return
        if self.path.split("?")[0] == PR_THREADS:
            problem = refuse_reason(self.headers)
            if problem:
                self.reply_text(problem, 403)
                return
            self.reply_json(pr_threads(Handler.root))
            return
        if self.path.split("?")[0] == COMPOSE:
            problem = refuse_reason(self.headers)
            if problem:
                self.reply_text(problem, 403)
                return
            q = urllib.parse.parse_qs(self.path.partition("?")[2])
            with RUNS_LOCK:
                run = RUNS.get(q.get("run", [""])[0])
            if run is None:
                self.reply_text("no such run", 404)
                return
            self.reply_json(compose_status(run))
            return
        if self.path.split("?")[0] == RUN_STATUS:
            problem = refuse_reason(self.headers)
            if problem:
                self.reply_text(problem, 403)
                return
            q = urllib.parse.parse_qs(self.path.partition("?")[2])
            asked = q.get("run", [""])[0]
            if not asked:
                # No id: *is anything running here at all*. There was no way to ask that,
                # and the gap cost real money — a reader pressed Rerun + AI, was silently
                # joined to a paid run somebody else had started an hour earlier over an
                # older working tree, and had to pay for a second one when it turned out
                # not to be theirs. A page cannot warn about a run it cannot see.
                with RUNS_LOCK:
                    live = [r for r in RUNS.values() if r.state == "running"]
                    run = live[-1] if live else None
                if run is None:
                    self.reply_json({"active": None, "kind": None, "started": None,
                                     "joined": 0})
                    return
                kind = ("rerun_ai" if run.action in PAID_ACTIONS
                        else "rerun" if run.action in RERUN_ACTIONS
                        else "action")
                self.reply_json({"active": run.snapshot(), "kind": kind,
                                 "started": run.started, "joined": run.joins})
                return
            with RUNS_LOCK:
                run = RUNS.get(asked)
            if run is None:
                self.reply_text("no such run", 404)
                return
            self.reply_json(run.snapshot())
            return
        if self.path.split("?")[0] in (OPEN, OPEN_DIFF):
            # These two shipped as bare GETs with no check on who was asking — they only
            # open an editor, which reads as harmless until you notice that "open this
            # path in the reader's VS Code" is a thing any tab in the browser could make
            # happen. The guard goes on without touching the contract: same URL, same
            # query string, same 204/404, so every page already built keeps working.
            problem = refuse_reason(self.headers)
            if problem:
                self.reply_text(problem, 403)
                return
        if self.path.split("?")[0] == OPEN_DIFF:
            q = urllib.parse.parse_qs(self.path.partition("?")[2])
            # `isdigit` rather than a try/except int(): the query string is whatever a
            # page asked for, and a line number is the one thing here with no reason ever
            # to be negative, empty or a word.
            aim = q.get("line", [""])[0]
            rel = q.get("path", [""])[0]
            ide = wanted_ide(q.get("ide", [""])[0])
            # The editor is chosen here, on the file the diff is of, so the answer can say
            # which one took it; `open_diff` itself only follows the choice.
            app, fell = pick_ide(ide, ROOT / rel) if ide and ROOT is not None else ("vscode", False)
            problem = open_diff(rel, q.get("base", [""])[0], Handler.root,
                                int(aim) if aim.isdigit() and aim != "0" else None,
                                **({"app": app} if ide else {}),
                                **({"head": q["head"][0]} if q.get("head", [""])[0] else {}))
            if problem is None:
                Handler.opens += 1
                if ide:
                    self.reply_json({"ide": app, "fallback": fell})
                    return
                self.send_response(204)
                self.end_headers()
                return
            # The reason travels back as the body, so the page can say *why* nothing
            # opened instead of the generic shrug it would otherwise have to invent.
            body = problem.encode()
            self.send_response(404)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.split("?")[0] == OPEN:
            q = urllib.parse.parse_qs(self.path.partition("?")[2])
            target = Path(q.get("path", [""])[0])
            line, end = line_span(q)
            # Only a range travels with an end; a single line goes out exactly as before. A
            # card posted to the PR adds its comment thread, the same way: only when asked.
            span = {**({"end_line": end} if end else {}), **comment_aim(q, line)}
            ok = ROOT is not None and target.is_file()
            if ok:
                try:
                    target.resolve().relative_to(ROOT.resolve())
                except ValueError:
                    ok = False
            # The reader's IDE (`ide`), when the page sent one: decided once, here, on the
            # windows that own the file — the other editor when only it does — and then every
            # step below speaks to that editor alone. Not sent: VS Code, as it always was.
            ide = wanted_ide(q.get("ide", [""])[0])
            app, fell = pick_ide(ide, target, target.resolve()) if ok and ide else ("vscode", False)
            via = {"app": app} if ide else {}
            # A guide that carries its commit asks for the reviewed version of the file, not
            # for whatever is at this path now; the bridge's answer goes back as it is.
            sha = q.get("sha", [""])[0]
            # …unless git does not know the file: a diagram generated into .human-review/
            # (gitignored) has no version at any commit, so every bridge refused it with "No
            # open IntelliJ window is on this commit" while that window sat on that commit.
            # Such a file is the one on disk; it opens as it always did.
            if sha and ok and untracked(q.get("root", [""])[0], target):
                sha = ""
            answer = ok and sha and review_open(target, line, sha, q.get("root", [""])[0],
                                                q.get("branch", [""])[0], **span, **via)
            if answer and refused_blind(answer, target, sha, q.get("root", [""])[0], app):
                open_in_editor(target, line, **span, **via)
                root = q.get("root", [""])[0]
                answer = 200, json.dumps({"ok": True, "path": str(target), "edited": bool(
                    _git(root, "status", "--porcelain", "--", str(target)))}).encode()
            if answer:
                status, body = answer
                if status == 200:
                    Handler.opens += 1
                if ide:
                    # Which editor took it rides along, so the page can say when it was not
                    # the one asked; the bridge's own fields stay as they were.
                    try:
                        said = json.loads(body or b"{}")
                    except ValueError:
                        said = None
                    if isinstance(said, dict):
                        body = json.dumps({**said, "ide": app, "fallback": fell}).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if ok:
                # Counted separately from `hits`: a click that reaches the editor is the
                # one thing about this page that cannot be seen from outside — and on the
                # night this was written, it could not be seen from *inside* either,
                # because a 3am screenshot of a sleeping display is a black rectangle.
                Handler.opens += 1
                open_in_editor(target, line, **span, **via)
                if ide:
                    self.reply_json({"ide": app, "fallback": fell})
                    return
            # 204 either way: the click must never navigate the panel away from the
            # guide, and a reader who clicked a stale reference wants the page they
            # were reading, not an error document in place of it.
            self.send_response(204 if ok else 404)
            self.end_headers()
            return
        Handler.hits += 1
        if self.headers.get("Range") and self.serve_range():
            return
        super().do_GET()

    def serve_range(self) -> bool:
        """Answer a byte-range request, so the <video> is seekable.

        SimpleHTTPRequestHandler ignores Range and always answers 200 with the whole file.
        Chromium reads that as "this stream cannot be sought": `video.seekable` comes back
        empty, the scrub bar does nothing, and every timestamp in the transcript beside the
        player silently restarts the film instead of jumping to the moment a finding is
        about. The transcript is the reason the video is worth having, so this is not a
        nicety — without it the page ships a control that lies."""
        path = self.translate_path(self.path)
        if not os.path.isfile(path):
            return False
        m = re.match(r"bytes=(\d*)-(\d*)$", self.headers["Range"].strip())
        if not m:
            return False
        size = os.path.getsize(path)
        first, last = m.group(1), m.group(2)
        if first:
            start = int(first)
            end = int(last) if last else size - 1
        elif last:                      # a suffix range: the LAST n bytes
            start, end = max(0, size - int(last)), size - 1
        else:
            return False
        if start >= size or start > end:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.end_headers()
            return True
        end = min(end, size - 1)
        self.send_response(206)
        self.send_header("Content-Type", self.guess_type(path))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        with open(path, "rb") as f:
            f.seek(start)
            remaining = end - start + 1
            while remaining > 0:
                chunk = f.read(min(64 * 1024, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)
        return True

    # The report is rebuilt in place and reloaded in a browser that was already
    # showing it. A 304 from the previous build is the one answer that makes the
    # reader think nothing changed.
    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        # Advertise it up front: Chromium decides whether a media element is seekable from
        # the first response, before it ever sends a Range request.
        self.send_header("Accept-Ranges", "bytes")
        super().end_headers()

    def log_message(self, *_):
        pass


def serve(directory, port, idle_minutes, watch=True):
    global ROOT, WATCHER
    ROOT = git_root(directory) or Path(directory).parent
    Handler.root = directory
    Handler.token = secrets.token_urlsafe(16)
    handler = functools.partial(Handler, directory=directory)
    socketserver.TCPServer.allow_reuse_address = True
    httpd = socketserver.ThreadingTCPServer(("127.0.0.1", port), handler)
    Handler.httpd = httpd
    # Recorded once the port is ours, and before the watcher takes its baseline — so the
    # write is part of the tree it starts from rather than a "change" that reloads the page.
    write_identity(Path(directory), port)
    if watch:
        WATCHER = Watcher(directory)
        threading.Thread(target=WATCHER.run, daemon=True).start()
        if ROOT is not None:
            threading.Thread(target=DrawioWarmer(directory, ROOT).run, daemon=True).start()

    def reaper():
        # Idle *and* quiet. The idle clock is fed by requests, and a reader who clicked
        # "Start the environment" and went to make coffee is making no requests — but
        # `start-docker.sh up` is a child of this process, and shutting down under it
        # would orphan a docker build halfway through the thing the click asked for.
        while time.time() - Handler.last_seen < idle_minutes * 60 or runs_in_flight():
            time.sleep(30)
        httpd.shutdown()

    threading.Thread(target=reaper, daemon=True).start()
    # `--stop` sends SIGTERM; turned into an exit so the `finally` below still runs.
    import signal
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        httpd.serve_forever()
    finally:
        drop_identity(Path(directory))


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("directory", nargs="?", default=".human-review")
    ap.add_argument("--port", type=int, default=7654,
                    help="fixed by default so the URL is the same one every run, and so a "
                         "workbench.externalUriOpeners entry can name it (default: 7654)")
    ap.add_argument("--page", default="review.html")
    ap.add_argument("--idle-minutes", type=float, default=240)
    ap.add_argument("--no-watch", dest="watch", action="store_false",
                    help="do not watch the directory for changes; the page then keeps "
                         "whatever it was served until somebody reloads it by hand")
    ap.add_argument("--no-open", dest="open", action="store_false",
                    help="do not open the page when this call starts the server")
    ap.add_argument("--stop", action="store_true")
    ap.add_argument("--_child", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args()

    directory = Path(args.directory).resolve()

    # Detach by re-exec, not by fork: the caller is a skill mid-run with more
    # steps after this one, and forking a process that has already touched
    # threaded machinery (urllib did, in `probe`) is what Python 3.12 warns about.
    if args._child:
        # Already detached by the parent's `start_new_session`; calling setsid()
        # again here fails with EPERM, which is how this exited silently once.
        # The parent chose the port; the child only takes it.
        serve(str(directory), args.port, args.idle_minutes, args.watch)
        return 0

    # Whatever already serves *this* report, wherever it landed — not just on --port.
    found = find_server(directory, args.port)

    if args.stop:
        # Only this report's server. Whatever else is on --port is another checkout's.
        if found:
            port, info = found
            print(f"stopping the server on :{port} (pid {info['pid']})", file=sys.stderr)
            os.kill(info["pid"], 15)
        else:
            print(f"[serve-review] no server is serving {directory}", file=sys.stderr)
        return 0

    if not directory.is_dir():
        sys.exit(f"[serve-review] not a directory: {directory}")

    if found:
        # The same URL as last time, no second server, no second tab: the page already
        # open reloads itself when the build stops writing.
        port = found[0]
        if port != args.port:
            print(f"[serve-review] :{port} already serves {directory} — reusing it",
                  file=sys.stderr)
        print(f"http://127.0.0.1:{port}/{args.page}")
        return 0

    port = args.port
    if not free(port):
        # Another review is already on the default port — a second checkout, a
        # second branch. Take the next free port and say so; silently serving a
        # different tree at the URL the reader has bookmarked is the worse bug.
        # That server is left exactly as it is.
        running = probe(port) or {}
        while not free(port):
            port += 1
        print(f"[serve-review] :{args.port} already serves "
              f"{running.get('served') or 'something else'} — using :{port}", file=sys.stderr)

    url = f"http://127.0.0.1:{port}/{args.page}"

    subprocess.Popen(
        [sys.executable, os.path.abspath(__file__), str(directory), "--port", str(port),
         "--idle-minutes", str(args.idle_minutes), "--_child"]
        + ([] if args.watch else ["--no-watch"]),
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    # The child has to hold the port before the caller uses the URL.
    for _ in range(50):
        if probe(port):
            break
        time.sleep(0.1)
    else:
        sys.exit(f"[serve-review] the server did not come up on :{port}")
    if args.open:
        open_page(url, directory)
    print(url)
    return 0


#: victor-vsc's script for the same thing `open_in_vscode` does, for a machine where only
#: victor-vsc carries the bridge and its windows predate the registry this server reads first.
VSC_OPENER = Path(os.environ.get("HUMAN_REVIEW_VSC_OPENER",
                                 "~/workspace/victor-vsc/open-in-browser.py")).expanduser()


def open_in_ide(url: str, root, app: str = "vscode") -> bool:
    """Show `url` inside the editor window that has `root` open — beside the code, not on
    another desktop — through that window's bridge (`/open-url`): VS Code's Simple Browser,
    or IntelliJ's Human Review tool window. `root` is any path inside the checkout (the
    served `.human-review` will do): windows are ranked by the folder that contains it, and
    IntelliJ — one bridge for every project window — is told it too, to pick the project.
    False when no window owning it takes it; an IntelliJ without an embedded browser answers
    501, which is a no like any other, and the caller opens the OS browser."""
    if not root:
        return False
    for entry, _info in windows_of(app, Path(root)):
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{entry['port']}/open-url", method="POST",
                data=json.dumps({"url": url, **({"root": str(root)} if app == "idea" else {})}).encode(),
                headers={"x-relay-token": entry["token"], "Content-Type": "application/json"})
            if json.loads(urllib.request.urlopen(req, timeout=5).read() or b"{}").get("ok"):
                return True
        except Exception:
            continue
    return False


def open_in_vscode(url: str, root) -> bool:
    """`open_in_ide` in VS Code — the name the rest of the skill has always called."""
    return open_in_ide(url, root, "vscode")


def terminal_ide(env=None) -> str | None:
    """The editor whose integrated terminal this server was started from, if any: VS Code
    says so in `TERM_PROGRAM`/`VSCODE_IPC_HOOK_CLI`, IntelliJ in `TERMINAL_EMULATOR`
    (`JetBrains-JediTerm`, set by its terminal plugin's LocalOptionsConfigurer)."""
    env = os.environ if env is None else env
    if env.get("TERM_PROGRAM") == "vscode" or "VSCODE_IPC_HOOK_CLI" in env:
        return "vscode"
    if env.get("TERMINAL_EMULATOR") == "JetBrains-JediTerm":
        return "idea"
    return None


def open_page(url: str, root=None) -> None:
    """Show the page the first time it is served, and only then.

    Only on a *new* server: a rebuild reaches a tab that is already open by itself (the
    page reloads when the build stops writing), so opening again on every refresh would
    pile up one tab per iteration. Inside VS Code the page goes into the window's own
    browser, beside the code; inside IntelliJ, into its Human Review tool window; anywhere
    else — or an IntelliJ with no embedded browser — into the default browser. It is an http
    URL either way — never `open review.html`, which hands a file to whatever owns `.html`."""
    ide = terminal_ide()
    if ide and open_in_ide(url, root, ide):
        return
    if ide == "vscode" and VSC_OPENER.is_file():
        r = subprocess.run([sys.executable, str(VSC_OPENER), url], capture_output=True)
        if r.returncode == 0:
            return
    import webbrowser
    webbrowser.open(url)


if __name__ == "__main__":
    sys.exit(main())

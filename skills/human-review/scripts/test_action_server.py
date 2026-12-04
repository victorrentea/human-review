#!/usr/bin/env python3
"""What the action server promises, and what the page promises without one.

Three buttons on the review guide used to do nothing but fill the clipboard. Served by
`serve-review.py` they now run the command instead — which means this file is testing a
loopback endpoint that executes shell commands on the reader's machine, and the things
worth pinning are mostly the refusals.

The shape of the defence, in the order the tests walk it:

  1. the command is never in the request. The page sends an id; the command behind it was
     written into `.human-review/.actions.json` by the build. An id the manifest does not
     declare is not runnable, and a page built somewhere else declares nothing at all.
  2. the parameters are the ones the manifest declared, in the shapes it declared them.
  3. the request has to come from the page this server served — Sec-Fetch-Site, Origin,
     Host, a per-process token, and a Content-Type that forces a preflight nobody answers.
  4. and with no server at all, the page does exactly what it did before: clipboard.

The server is exercised for real, on a socket, because half of what is being tested is
header handling and a hand-rolled fake would be testing the fake. The commands it is
asked to run are `printf` and `false` — the real ones are a docker build and a PlantUML
render, neither of which belongs in a unit test.

Run with:  python3 -m pytest test_action_server.py
"""
from __future__ import annotations

import functools
import hashlib
import html
import http.client
import importlib.util
import json
import os
import re
import shlex
import socketserver
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


srv = _load("serve_review", "serve-review.py")
build = _load("build_review_actions", "build-review-html.py")


MANIFEST = {
    "version": 1,
    "actions": {
        "demo-env": {"command": "printf 'listening\\nhttp://localhost:49521\\n'",
                     "params": {}, "scrape": "url", "reload": False, "label": "start"},
        "cue-drive": {"command": "printf 'cue %s at %s\\n' {n} {base}",
                      "params": {"n": "int", "base": "url"}, "scrape": "", "reload": False},
        "drawio:conceptual": {"command": "false", "params": {}, "reload": True},
        "demo-env-db": {"command": "printf 'db is up\\nJDBC_URL=jdbc:postgresql://localhost:50207/"
                                   "petclinic\\nDB_HOST_PORT=50207\\nDB_PASSWORD=\\n'",
                        "params": {}, "scrape": "kv", "reload": False},
    },
}


# --------------------------------------------------------------------------- #
# reading the manifest
# --------------------------------------------------------------------------- #

def _fresh(tmp_path, doc=MANIFEST):
    """A served directory with a manifest in it, and the module's caches wiped.

    The manifest cache is keyed on mtime, and two tests writing two manifests inside one
    filesystem tick would otherwise have the second read the first."""
    if doc is not None:
        (tmp_path / srv.ACTIONS_FILE).write_text(json.dumps(doc), encoding="utf-8")
    srv._manifest.update(mtime=None, actions={})
    srv.RUNS.clear()
    srv.ROOT = tmp_path
    return tmp_path


def test_the_declared_actions_are_read_back(tmp_path):
    got = srv.actions(_fresh(tmp_path))
    assert set(got) == {"demo-env", "cue-drive", "drawio:conceptual", "demo-env-db"}
    assert got["cue-drive"]["params"] == {"n": "int", "base": "url"}


def test_no_manifest_means_no_actions(tmp_path):
    """The copy in the zip and the copy on GitHub Pages sit beside no manifest, and this is
    the same answer a reader gets for a directory that was never built."""
    assert srv.actions(_fresh(tmp_path, doc=None)) == {}


def test_an_unparseable_manifest_is_no_actions_rather_than_a_crash(tmp_path):
    _fresh(tmp_path)
    (tmp_path / srv.ACTIONS_FILE).write_text("{not json", encoding="utf-8")
    srv._manifest.update(mtime=None, actions={})
    assert srv.actions(tmp_path) == {}


def test_an_entry_with_a_parameter_shape_nobody_defined_is_dropped(tmp_path):
    """`params: {n: "anything"}` is how a hole gets into a command with no rule about what
    may go in it. The entry is refused whole — the alternative is running a template whose
    one unguarded parameter is filled by the page."""
    got = srv.actions(_fresh(tmp_path, {"version": 1, "actions": {
        "ok": {"command": "true", "params": {}},
        "loose": {"command": "echo {n}", "params": {"n": "anything"}},
        "wordless": {"command": 42},
    }}))
    assert set(got) == {"ok"}


def test_the_manifest_is_re_read_when_the_build_rewrites_it(tmp_path):
    """One of the actions *is* the rebuild: it re-runs the generator, which rewrites the
    page and this file beside it. A registry read once at startup would keep offering the
    previous build's verbs to a reader looking at the new page."""
    _fresh(tmp_path)
    assert "demo-env" in srv.actions(tmp_path)
    time.sleep(0.01)
    (tmp_path / srv.ACTIONS_FILE).write_text(
        json.dumps({"version": 1, "actions": {"other": {"command": "true"}}}), encoding="utf-8")
    assert set(srv.actions(tmp_path)) == {"other"}


# --------------------------------------------------------------------------- #
# filling the holes
# --------------------------------------------------------------------------- #

def test_a_declared_parameter_lands_in_the_command():
    argv, problem = srv.resolve_command(MANIFEST["actions"]["cue-drive"],
                                        {"n": "3", "base": "http://localhost:8080"})
    assert problem is None
    assert argv[:2] == ["/bin/sh", "-c"]
    assert argv[2] == "printf 'cue %s at %s\\n' 3 http://localhost:8080"


def test_a_value_goes_in_shell_quoted_even_after_its_shape_let_it_through(monkeypatch):
    """Nothing that survives one of the three shapes needs quoting — which is exactly why
    the quoting is there. It is the lock that still holds the day somebody widens a shape
    without thinking about the shell, so the failure is a command that does not work
    rather than a command that works too well. Simulated by widening one."""
    monkeypatch.setitem(srv.PARAM_SHAPES, "word", re.compile(r"^.*$"))
    argv, _ = srv.resolve_command({"command": "run {name}", "params": {"name": "word"}},
                                  {"name": "x; touch /tmp/pwned"})
    assert argv[2] == "run 'x; touch /tmp/pwned'"


@pytest.mark.parametrize("params, expected", [
    ({"n": "3; rm -rf ~", "base": "http://localhost:1"}, "n is not a valid int"),
    ({"n": "3", "base": "http://evil.example/x"}, "base is not a valid url"),
    ({"n": "3", "base": "http://localhost:1", "extra": "1"}, "extra is not a parameter"),
    ({"n": "3"}, "this action needs base"),
])
def test_a_parameter_that_is_not_what_it_was_declared_to_be_is_refused(params, expected):
    argv, problem = srv.resolve_command(MANIFEST["actions"]["cue-drive"], params)
    assert argv is None and expected in problem


def test_a_hole_the_manifest_never_declared_is_refused_rather_than_shipped_literally():
    """`{base}` with no `base` in `params` would otherwise reach the shell as four
    characters of nonsense and the command would fail somewhere confusing."""
    argv, problem = srv.resolve_command({"command": "run --app {base}", "params": {}}, {})
    assert argv is None and "{base}" in problem


# --------------------------------------------------------------------------- #
# who is allowed to ask
# --------------------------------------------------------------------------- #

class _Headers(dict):
    def get(self, key, default=None):          # http.client.HTTPMessage is case-insensitive
        for k, v in self.items():
            if k.lower() == key.lower():
                return v
        return default

    def __getitem__(self, key):
        return self.get(key)


@pytest.mark.parametrize("headers", [
    {"Host": "127.0.0.1:7654"},
    {"Host": "localhost:7654", "Sec-Fetch-Site": "same-origin"},
    # A typed URL or a bookmark: no page was involved, so there is no page to have been
    # tricked into sending it.
    {"Host": "127.0.0.1:7654", "Sec-Fetch-Site": "none"},
    {"Host": "127.0.0.1:7654", "Sec-Fetch-Site": "same-origin",
     "Origin": "http://127.0.0.1:7654"},
])
def test_the_page_this_server_served_may_ask(headers):
    assert srv.refuse_reason(_Headers(headers)) is None


@pytest.mark.parametrize("headers, why", [
    ({"Host": "127.0.0.1:7654", "Sec-Fetch-Site": "cross-site"}, "cross-site"),
    ({"Host": "127.0.0.1:7654", "Sec-Fetch-Site": "same-site"}, "same-site"),
    # DNS rebinding: a name the attacker owns, resolved to 127.0.0.1. Every other check
    # passes, because as far as the browser is concerned the two really are same-origin.
    ({"Host": "rebind.example.com:7654"}, "loopback only"),
    ({"Host": "127.0.0.1:7654", "Origin": "https://evil.example"}, "not this review"),
    # Same host, different port — a *different* review server, or anything else on
    # loopback that a reader happens to have open.
    ({"Host": "127.0.0.1:7654", "Origin": "http://127.0.0.1:5500"}, "not the origin"),
])
def test_anything_else_is_refused(headers, why):
    assert why in (srv.refuse_reason(_Headers(headers)) or "")


# --------------------------------------------------------------------------- #
# the endpoints, on a real socket
# --------------------------------------------------------------------------- #

@pytest.fixture
def server(tmp_path):
    _fresh(tmp_path)
    srv.Handler.root = str(tmp_path)
    srv.Handler.token = "test-token"
    httpd = socketserver.ThreadingTCPServer(
        ("127.0.0.1", 0), functools.partial(srv.Handler, directory=str(tmp_path)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield httpd.server_address
    finally:
        httpd.shutdown()
        httpd.server_close()


def _call(address, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection(*address, timeout=10)
    sent = {"Host": f"127.0.0.1:{address[1]}", "Sec-Fetch-Site": "same-origin",
            "X-Human-Review-Token": "test-token"}
    if body is not None:
        sent["Content-Type"] = "application/json"
    sent.update(headers or {})
    conn.request(method, path, json.dumps(body) if body is not None else None, sent)
    response = conn.getresponse()
    payload = response.read().decode()
    conn.close()
    return response.status, payload


def _finish(address, run_id, deadline=10.0):
    """Poll to completion, the way the page does."""
    until = time.time() + deadline
    while time.time() < until:
        status, payload = _call(address, "GET", f"{srv.RUN_STATUS}?run={run_id}")
        assert status == 200, payload
        snap = json.loads(payload)
        if snap["state"] != "running":
            return snap
        time.sleep(0.05)
    raise AssertionError("the run never finished")


def test_the_probe_identifies_itself_and_lists_its_verbs(server):
    status, payload = _call(server, "GET", srv.MARKER)
    body = json.loads(payload)
    assert status == 200
    # The marker is the whole point: GitHub Pages answers this path with an HTML 404 that
    # does not parse, which is how a published page knows it is not being served by us.
    assert body[srv.MARKER_KEY] == 1
    assert set(body["actions"]) == {"demo-env", "cue-drive", "drawio:conceptual", "demo-env-db"}
    assert body["actions"]["cue-drive"]["params"] == {"n": "int", "base": "url"}


def test_an_id_the_manifest_does_not_declare_runs_nothing(server):
    status, payload = _call(server, "POST", srv.RUN, {"id": "rm -rf /", "params": {}})
    assert status == 404 and "does not" not in payload
    assert "is not an action this review declares" in payload
    assert not srv.RUNS


def test_a_command_cannot_be_smuggled_in_beside_the_id(server):
    """The one thing this design exists to make impossible. `command` in the body is not a
    field anything reads — there is no code path from a request to a shell line."""
    status, _ = _call(server, "POST", srv.RUN,
                      {"id": "demo-env", "command": "touch /tmp/pwned", "params": {}})
    assert status == 200
    snap = _finish(server, json.loads(_call(server, "POST", srv.RUN,
                                            {"id": "demo-env"})[1])["run"])
    assert "pwned" not in snap["output"]


def test_a_cross_site_request_is_refused(server):
    status, payload = _call(server, "POST", srv.RUN, {"id": "demo-env"},
                            {"Sec-Fetch-Site": "cross-site"})
    assert status == 403 and "cross-site" in payload
    assert not srv.RUNS


def test_a_request_addressed_to_a_rebound_name_is_refused(server):
    status, payload = _call(server, "POST", srv.RUN, {"id": "demo-env"},
                            {"Host": "totally.legit.example"})
    assert status == 403 and "loopback only" in payload


def test_a_form_content_type_is_refused(server):
    """A cross-origin `fetch` may send `application/json` only after a preflight this
    server does not answer — so insisting on it is what makes the browser refuse on our
    behalf. A form post, which needs no preflight, cannot set it."""
    status, payload = _call(server, "POST", srv.RUN, {"id": "demo-env"},
                            {"Content-Type": "application/x-www-form-urlencoded"})
    assert status == 415 and "application/json" in payload


def test_a_caller_that_never_read_the_probe_has_no_token(server):
    status, payload = _call(server, "POST", srv.RUN, {"id": "demo-env"},
                            {"X-Human-Review-Token": "guessed"})
    assert status == 403 and "not served by this server" in payload


def test_open_is_guarded_too_without_changing_its_contract(server):
    """It has always been a bare GET that opens a path in the reader's editor. Same URL,
    same query string, same 404 for a path it will not open — but not from another site."""
    status, payload = _call(server, "GET", f"{srv.OPEN}?path=/nope/x.java&line=1",
                            headers={"Sec-Fetch-Site": "cross-site"})
    assert status == 403 and "may not drive this machine" in payload
    status, _ = _call(server, "GET", f"{srv.OPEN}?path=/nope/x.java&line=1")
    assert status == 404


def test_the_url_the_command_printed_comes_back_as_the_base(server):
    """The prize. `start-docker.sh` ends by printing the port the host gave it, and that
    port is the one thing the page could not know when it was built — the whole reason
    there is a box asking the reader to paste it in."""
    status, payload = _call(server, "POST", srv.RUN, {"id": "demo-env"})
    assert status == 200
    snap = _finish(server, json.loads(payload)["run"])
    assert snap["state"] == "done" and snap["exit"] == 0
    assert snap["result"]["base"] == "http://localhost:49521"
    assert "listening" in snap["output"]


def test_a_kv_command_reports_its_key_value_lines_as_the_result(server):
    """The Running Database row: the host's `db` command prints KEY=value lines, and they
    come back as the run's result, the JDBC URL among them. Prose lines are not facts."""
    status, payload = _call(server, "POST", srv.RUN, {"id": "demo-env-db"})
    assert status == 200
    snap = _finish(server, json.loads(payload)["run"])
    assert snap["state"] == "done"
    assert snap["result"] == {"JDBC_URL": "jdbc:postgresql://localhost:50207/petclinic",
                              "DB_HOST_PORT": "50207", "DB_PASSWORD": ""}


@pytest.mark.parametrize("line, expected", [
    ("   http://localhost:49521", "http://localhost:49521"),
    ("✅ ready at http://127.0.0.1:8080/petclinic.", "http://127.0.0.1:8080/petclinic"),
    ("pulling from https://registry.example.com/image", None),
])
def test_only_a_loopback_url_is_scraped(line, expected):
    found = srv.URL_IN_OUTPUT.findall(line)
    assert (found[-1].rstrip(".,)") if found else None) == expected


def test_a_command_that_failed_is_an_answer_not_an_error(server):
    """`state: failed` with the exit code and the tail, so the page can say what happened.
    A rejected promise here would be indistinguishable from the server having gone away,
    which is the case where the button has to fall back to the clipboard."""
    status, payload = _call(server, "POST", srv.RUN, {"id": "drawio:conceptual"})
    assert status == 200
    snap = _finish(server, json.loads(payload)["run"])
    assert snap["state"] == "failed" and snap["exit"] != 0
    # …and the page is told to reload on success, because that command rewrites the very
    # file the browser is displaying.
    assert snap["reload"] is True


def test_a_bad_parameter_is_a_bad_request_not_a_missing_action(server):
    status, payload = _call(server, "POST", srv.RUN,
                            {"id": "cue-drive", "params": {"n": "$(id)", "base": "http://localhost:1"}})
    assert status == 400 and "not a valid int" in payload


def test_a_run_id_nobody_issued_is_not_a_run(server):
    status, _ = _call(server, "GET", f"{srv.RUN_STATUS}?run=made-up")
    assert status == 404


def test_a_second_click_joins_the_run_already_in_flight(server, tmp_path):
    """A docker build takes minutes and prints nothing a reader recognises for the first
    of them. The second click is not a second build; it is someone who could not tell the
    first one had started."""
    _fresh(tmp_path, {"version": 1, "actions": {"slow": {"command": "sleep 3"}}})
    first = json.loads(_call(server, "POST", srv.RUN, {"id": "slow"})[1])
    second = json.loads(_call(server, "POST", srv.RUN, {"id": "slow"})[1])
    assert first["run"] == second["run"]
    assert len(srv.RUNS) == 1


def test_the_reaper_waits_for_a_command_that_is_still_running(server, tmp_path):
    """Shutting down under `start-docker.sh up` would orphan a docker build halfway
    through the thing the click asked for."""
    _fresh(tmp_path, {"version": 1, "actions": {"slow": {"command": "sleep 3"}}})
    assert srv.runs_in_flight() is False
    _call(server, "POST", srv.RUN, {"id": "slow"})
    assert srv.runs_in_flight() is True


# --------------------------------------------------------------------------- #
# what the build declares
# --------------------------------------------------------------------------- #

RUNTIME = {"command": "cd ~/repo && ./start-docker.sh up --ref abc",
           "base": "", "reset": "/__reset",
           "drive": "node drive-to-cue.js --app {base} --cue {n}"}


def test_the_runtime_block_declares_its_own_commands(tmp_path):
    build.ACTIONS.clear()
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "f.cues.json").write_text(
        json.dumps([{"t": 0.0, "text": "a caption"}]), encoding="utf-8")
    out = build.video_html({"video": "assets/f.webm", "runtime": RUNTIME}, tmp_path)
    assert build.ACTIONS["demo-env"]["command"] == RUNTIME["command"]
    assert build.ACTIONS["demo-env"]["scrape"] == "url"
    assert build.ACTIONS["cue-drive"]["params"] == {"n": "int", "base": "url"}
    # The template stays in the page too: it is what the clipboard path hands over where
    # nothing is serving this guide, and the two must be the same line.
    assert RUNTIME["drive"] in out


def test_the_url_command_is_declared_only_when_the_content_file_says_so(tmp_path):
    """Turning `… up --ref abc` into `… url --ref abc` by string surgery would work for
    the one host this was written against and fail silently on the next — at probe time,
    where nobody would see it fail."""
    build.ACTIONS.clear()
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "f.cues.json").write_text("[]", encoding="utf-8")
    build.video_html({"video": "assets/f.webm", "runtime": RUNTIME}, tmp_path)
    assert "demo-env-url" not in build.ACTIONS
    build.ACTIONS.clear()
    rt = dict(RUNTIME, urlCommand="cd ~/repo && ./start-docker.sh url --ref abc")
    build.video_html({"video": "assets/f.webm", "runtime": rt}, tmp_path)
    assert build.ACTIONS["demo-env-url"]["command"].endswith("url --ref abc")


def test_the_db_command_is_declared_only_when_the_content_file_says_so(tmp_path):
    """No `dbCommand`, no Running Database row and nothing for the server to run."""
    build.ACTIONS.clear()
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "f.cues.json").write_text("[]", encoding="utf-8")
    page = build.video_html({"video": "assets/f.webm", "runtime": RUNTIME}, tmp_path)
    assert "demo-env-db" not in build.ACTIONS and "appenv-db" not in page
    build.ACTIONS.clear()
    rt = dict(RUNTIME, dbCommand="cd ~/repo && ./start-docker.sh db petclinic-abc",
              stop="cd ~/repo && ./start-docker.sh down petclinic-abc")
    page = build.video_html({"video": "assets/f.webm", "runtime": rt}, tmp_path)
    assert build.ACTIONS["demo-env-db"]["scrape"] == "kv"
    assert build.ACTIONS["demo-env-db"]["command"].endswith("db petclinic-abc")
    # On the Running app line, after Stop, and hidden until the host has answered.
    run = page.index('<div class="appenv-run">')
    db = page.index('<span class="appenv-db" hidden>')
    assert page.index('class="appenv-act appenv-stop"') < db < page.index("</div>", db)
    assert run < db


def test_the_jdbc_url_carries_the_login_as_pgjdbc_parameters():
    facts = {"JDBC_URL": "jdbc:postgresql://localhost:50207/petclinic",
             "DB_USER": "petclinic", "DB_PASSWORD": "pet clinic&1"}
    assert srv.db_jdbc_url(facts) == ("jdbc:postgresql://localhost:50207/petclinic"
                                      "?user=petclinic&password=pet+clinic%261")
    # Only a loopback database, and nothing that could smuggle XML or a shell into it.
    assert srv.db_jdbc_url({"JDBC_URL": "jdbc:postgresql://db.example.com:5432/x"}) is None
    assert srv.db_jdbc_url({"JDBC_URL": "jdbc:postgresql://localhost:1/x\"><a"}) is None


def test_the_data_source_is_upserted_and_the_others_are_kept(tmp_path):
    (tmp_path / ".idea").mkdir()
    (tmp_path / ".idea" / "dataSources.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<project version="4">\n'
        '  <component name="DataSourceManagerImpl" format="xml" multifile-model="true">\n'
        '    <data-source source="LOCAL" name="mine" uuid="1"><jdbc-url>jdbc:x</jdbc-url>'
        '</data-source>\n  </component>\n</project>\n', encoding="utf-8")
    srv.write_data_source(tmp_path, "jdbc:postgresql://localhost:1/p?user=u&password=p")
    srv.write_data_source(tmp_path, "jdbc:postgresql://localhost:2/p?user=u&password=p")
    import xml.etree.ElementTree as ET
    root = ET.parse(tmp_path / ".idea" / "dataSources.xml").getroot()
    sources = root.findall("component/data-source")
    assert [d.get("name") for d in sources] == ["mine", srv.DB_SOURCE_NAME]
    assert sources[1].findtext("jdbc-url") == "jdbc:postgresql://localhost:2/p?user=u&password=p"
    assert sources[1].findtext("driver-ref") == "postgresql"
    # URL only, No auth: the login in the URL is used, and IntelliJ does not prompt.
    assert sources[1].findtext("configured-by-url") == "true"
    local = ET.parse(tmp_path / ".idea" / "dataSources.local.xml").getroot()
    [mine] = local.findall("component[@name='dataSourceStorageLocal']/data-source")
    assert mine.get("uuid") == sources[1].get("uuid")
    assert mine.findtext("auth-provider") == "no-auth"


RUNNING = "jdbc:postgresql://localhost:55433/petclinic?user=petclinic&password=pet|clinic"


def test_dbeaver_finds_the_data_source_by_name_and_carries_the_port_as_a_property():
    spec = srv.dbeaver_con(RUNNING)
    pairs = dict(re.split(r"(?<!\\)=", p, maxsplit=1) for p in re.split(r"(?<!\\)\|", spec))
    # By name, never `id=`: an id only matches one DBeaver generated, so every press made
    # another "Running DB (human-review)".
    assert pairs["name"] == srv.DB_SOURCE_NAME and "id" not in pairs
    # `-con` never updates the URL of a data source it found, but does update its driver
    # properties: so the URL names only the database, and pgjdbc reads host and port there.
    assert pairs["url"] == "jdbc:postgresql:petclinic"
    assert (pairs["prop.PGHOST"], pairs["prop.PGPORT"]) == ("localhost", "55433")
    assert pairs["password"] == "pet\\|clinic"          # `|` escaped the way DBeaver splits
    assert pairs["connect"] == pairs["openConsole"] == pairs["save"] == "true"


def test_dbeaver_resolves_its_postgres_driver_to_the_local_jar_and_keeps_the_rest():
    import xml.etree.ElementTree as ET
    jar = Path("/x/postgresql-42.7.10.jar")
    mine = ('<?xml version="1.0" encoding="UTF-8"?>\n<drivers>\n\t<provider id="mysql">'
            '<driver id="mysql8"><library type="jar" path="/my.jar" custom="true"/></driver>'
            '</provider>\n</drivers>\n')
    out = srv.dbeaver_drivers_xml(mine, jar)
    root = ET.fromstring(out)
    assert root.find("provider[@id='mysql']/driver[@id='mysql8']/library").get("path") == "/my.jar"
    drv = root.find("provider[@id='postgresql']/driver[@id='postgres-jdbc']")
    [main] = [lib for lib in drv.findall("library") if lib.get("path") == srv.DBEAVER_PG_LIB]
    # What DBeaver records after its own download: the Maven library, with its file. No
    # `version` on it — a lower one than the plugin's makes DBeaver drop the file again.
    assert main.get("version") is None and main.find("file").get("path") == str(jar)
    assert sorted(lib.get("path") for lib in drv.findall("library[@disabled='true']")) == \
        sorted(srv.DBEAVER_PG_EXTRAS)
    assert srv.dbeaver_drivers_xml(out, jar) == out and srv._same_driver(mine, out) is False
    assert srv.dbeaver_drivers_xml("<drivers/>", jar).count("<library") == 4


def test_dbeaver_writes_its_driver_once(tmp_path):
    jar = Path("/x/pg.jar")
    assert srv.dbeaver_use_driver(tmp_path, jar) is True
    assert srv.dbeaver_use_driver(tmp_path, jar) is False
    assert srv.dbeaver_use_driver(tmp_path, Path("/y/pg.jar")) is True


def test_dbeaver_keeps_one_running_db_and_moves_it_to_the_new_port(tmp_path):
    store = tmp_path / "General" / ".dbeaver" / "data-sources.json"
    store.parent.mkdir(parents=True)
    old = {"url": "jdbc:postgresql://localhost:1/petclinic", "configurationType": "MANUAL"}
    store.write_text(json.dumps({"folders": {}, "connections": {
        "a": {"name": srv.DB_SOURCE_NAME, "configuration": old},
        "sample": {"name": "DBeaver Sample Database (SQLite)", "configuration": {"url": "s"}},
        "b": {"name": srv.DB_SOURCE_NAME, "configuration": old}}}))
    assert srv.dbeaver_write_sources(tmp_path, RUNNING) is True
    conns = json.loads(store.read_text())["connections"]
    assert list(conns) == ["a", "sample"]
    assert conns["a"]["configuration"] == {
        "url": "jdbc:postgresql:petclinic", "configurationType": "MANUAL",
        "properties": {"PGHOST": "localhost", "PGPORT": "55433"}}
    assert srv.dbeaver_write_sources(tmp_path, RUNNING) is False   # nothing left to fix


def test_sql_developer_stores_the_password_the_way_it_decrypts_it():
    pytest.importorskip("cryptography")
    import base64
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    sid = "04a4ff5e-d32b-4723-a6da-09757f2cd9ee"
    # Checked against SQL Developer 26.2's own ReferenceWorker.decrypt, which reads it back
    # as "petclinic" (11 Nov 2026).
    assert srv.sqldev_encrypt("petclinic", sid, bytes(12)) == "AAAAAAAAAAAAAAAAOvyHOEvWx+AcmAyjeYLPY67+l5DGWO2kjg=="
    raw = base64.b64decode(srv.sqldev_encrypt("petclinic", sid))
    key = hashlib.pbkdf2_hmac("sha256", sid.encode(),
                              bytes([6, 182, 97, 35, 61, 104, 50, 184]), 5000, 32)
    assert AESGCM(key).decrypt(raw[:12], raw[12:], b"password") == b"petclinic"


def test_sql_developer_connection_is_upserted_by_name(tmp_path):
    system = tmp_path / "system26.2.0.1"
    (system / "o.sqldeveloper").mkdir(parents=True)
    (system / "o.sqldeveloper" / "product-preferences.xml").write_text(
        '<ide:preferences><value n="db.system.id" v="abc-123"/></ide:preferences>')
    assert srv.sqldev_system_id(system) == "abc-123"
    store = system / "o.jdeveloper.db.connection" / "connections.json"
    store.parent.mkdir()
    store.write_text(json.dumps({"connections": [
        {"name": "mine", "type": "jdbc", "info": {}},
        {"name": srv.DB_SOURCE_NAME, "type": "jdbc", "info": {"port": "1"}}]}))
    srv.sqldev_write_connection(tmp_path, RUNNING)
    srv.sqldev_write_connection(tmp_path, RUNNING.replace("55433", "55434"))
    conns = json.loads(store.read_text())["connections"]
    assert [c["name"] for c in conns] == ["mine", srv.DB_SOURCE_NAME]
    info = conns[1]["info"]
    assert conns[1]["type"] == "jdbc"
    assert {k: info[k] for k in ("RaptorConnectionType", "hostname", "port", "customUrl",
                                 "user")} == {
        "RaptorConnectionType": "SDPostgreSQL", "hostname": "localhost", "port": "55434",
        "customUrl": "jdbc:postgresql://localhost:55434/petclinic", "user": "petclinic"}
    if srv.sqldev_encrypt("x", "y") is not None:
        assert info["password"] and info["SavePassword"] == "true"


def test_sql_developer_gets_the_driver_line_once(tmp_path):
    conf = tmp_path / "26.2.0" / "product.conf"
    conf.parent.mkdir()
    conf.write_text("# AddVMOption -Xmx2g\n")
    jar = Path("/x/postgresql-42.7.10.jar")
    assert srv.sqldev_add_driver(tmp_path, jar) == [conf]
    assert srv.sqldev_add_driver(tmp_path, jar) == []
    assert conf.read_text().splitlines().count("AddJavaLibFile /x/postgresql-42.7.10.jar") == 1


def test_no_intellij_window_on_the_checkout_opens_it_there_then_shows_the_db(tmp_path, monkeypatch):
    launched, tries = [], []
    monkeypatch.setattr(srv, "_launch_in", lambda app, folder: launched.append((app, folder)))
    # The window comes up on the second poll.
    monkeypatch.setattr(srv, "open_db_in_idea", lambda root, url: (
        tries.append(root), {"how": "opened"} if len(tries) > 1 else None)[1])
    url = "jdbc:postgresql://localhost:1/p?user=u&password=p"
    done = srv.launch_idea_for_db(tmp_path, url, wait=5, poll=0.01)
    assert done == {"how": "launching", "window": tmp_path.name}
    assert launched == [("idea", tmp_path)]
    # The project IntelliJ opens already holds the data source.
    import xml.etree.ElementTree as ET
    root = ET.parse(tmp_path / ".idea" / "dataSources.xml").getroot()
    assert root.findtext("component/data-source/jdbc-url") == url
    deadline = time.monotonic() + 3
    while len(tries) < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(tries) == 2


def test_a_section_with_no_runtime_declares_nothing(tmp_path):
    build.ACTIONS.clear()
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "f.cues.json").write_text("[]", encoding="utf-8")
    build.video_html({"video": "assets/f.webm"}, tmp_path)
    assert build.ACTIONS == {}


def test_each_diagram_declares_its_own_rerun():
    """Its own way back, since *Load changes* went (7 Oct 2026): the green ring on the card
    re-renders, and the one command the card still declares is Revert, per diagram."""
    build.ACTIONS.clear()
    out, _ = build.rerun_html({"cwd": "/repo", "command": "drawio-diff.py --name conceptual"},
                              "build-review-html.py content.json --out review.html", "conceptual",
                              redraw={"cwd": "/repo", "command": "docs/patch.py"})
    assert 'data-action="drawio-redraw:conceptual"' in out
    assert "drawio:conceptual" not in build.ACTIONS, "Load changes is not declared any more"
    entry = build.ACTIONS["drawio-redraw:conceptual"]
    assert entry["reload"] is True
    # The copied line and the run line are the same line — two renderings of one command
    # is how the one that gets run quietly stops matching the one that gets read.
    # Every copy target on the block, not just the first: the sentence's own offer copies
    # the command off disk now, and the fold's copy glyph copies it too. They must all be
    # the one line the server was told to run — two renderings of one command is how the
    # one that gets run quietly stops matching the one that gets read.
    copied = {html.unescape(c) for c in re.findall(r'data-copy="(.*?)"', out, re.S)}
    assert copied == {entry["command"]}


def test_the_manifest_is_written_even_when_it_is_empty(tmp_path):
    """Leaving the previous build's manifest in place would mean a page without the button
    beside a server still offering to run the command behind it."""
    build.ACTIONS.clear()
    path = build.write_actions(tmp_path)
    assert json.loads(path.read_text(encoding="utf-8")) == {"version": 1, "actions": {}}


# --------------------------------------------------------------------------- #
# and with no server at all
# --------------------------------------------------------------------------- #

def test_the_page_asks_the_server_instead_of_reading_the_url_scheme():
    """The bug this replaced: the demo published on GitHub Pages is https, so the old
    `location.protocol` test said "served", and every editor handle on it fetched
    `/__open__` against github.io and toasted a failure at the reader."""
    assert "SERVED = location.protocol" not in build.EDITOR_JS
    assert "fetch('/__human_review__'" in build.SERVER_JS
    # A body that parses is not enough; it has to be ours.
    assert "j.humanReview" in build.SERVER_JS


def test_every_control_starts_degraded_and_rises():
    """Never the other way round. A button drawn as live that falls back to the clipboard
    30ms later has already been clicked by then, and has already lied."""
    assert "var SERVED = false;" in build.EDITOR_JS
    assert "window.HR.onready" in build.EDITOR_JS
    assert "window.HR.onready" in build.APP_ENV_JS


def test_the_clipboard_path_is_still_there_behind_every_button():
    """The requirement at the centre of this: with no server, or with a server that does
    not declare the action, the page does exactly what it did before."""
    # One clipboard for the page, on HR, with the `execCommand` fallback a `file://` page
    # needs — there were two of these and the one *without* the fallback was on the control
    # that only exists off disk, which is where `navigator.clipboard` may not be there.
    assert build.SERVER_JS.count("function copy(") == 1
    assert "document.execCommand('copy')" in build.SERVER_JS
    assert "window.HR.copy(cmd)" in build.APP_ENV_JS
    assert "navigator.clipboard" not in build.APP_ENV_JS
    assert "copy(cmd.getAttribute('data-copy')" in build.EDITOR_JS
    # And off disk a click on the words of an offer copies its command rather than
    # explaining why nothing happened.
    assert "if (runhere && !cmd.getAttribute('data-copy'))" in build.EDITOR_JS
    # Each of the three is guarded by its own verb, not by "am I served".
    assert "window.HR.can('cue-drive')" in build.APP_ENV_JS
    assert "window.HR.can('demo-env')" in build.APP_ENV_JS
    assert "window.HR.can(action)" in build.EDITOR_JS


def test_a_page_with_no_server_behind_it_resolves_the_probe_to_nothing():
    """`fetch` on a file:// page throws, and that throw is the normal path for a guide read
    off disk or out of the zip — not a failure to report."""
    assert ".catch(function () { return null; })" in build.SERVER_JS


# --------------------------------------------------------------------------- #
# and the page that follows the build
# --------------------------------------------------------------------------- #
#
# The report is rebuilt under a tab that is already showing it. Every other part of this
# file is about refusing things; this part is about the one thing the server volunteers —
# a stamp that moves when the directory it serves has finished being rewritten, which is
# the page's cue to reload itself.
#
# What is worth pinning is the *debounce*, not the detection. A build writes the html,
# then eleven diagrams, then the manifest. Reloading on the first write drops the reader
# into a half-built report and leaves them there, because the writes that follow are
# changes the page is no longer around to see.


def test_the_first_stamp_is_published_immediately(tmp_path):
    """It is the baseline the page is served against. A stamp that arrived empty and
    filled in half a second later would spend that half-second looking like a change,
    and the first thing the reader would see is a reload they did not ask for."""
    (tmp_path / "review.html").write_text("built", encoding="utf-8")
    assert srv.Watcher(tmp_path).stamp


def test_the_stamp_holds_still_while_the_build_is_still_writing(tmp_path):
    (tmp_path / "review.html").write_text("built", encoding="utf-8")
    watcher = srv.Watcher(tmp_path, quiet=5)
    baseline = watcher.stamp

    (tmp_path / "review.html").write_text("rebuilt, one", encoding="utf-8")
    assert watcher.tick(now=100) == baseline
    (tmp_path / "diagram.svg").write_text("<svg/>", encoding="utf-8")
    assert watcher.tick(now=101) == baseline
    # Quiet since 101, so at 103 the tree has only held still for two of the five
    # seconds it owes. The reader is still reading the old page, correctly.
    assert watcher.tick(now=103) == baseline

    settled = watcher.tick(now=107)
    assert settled != baseline
    # And then it stays put: a stamp that keeps moving is a page that keeps reloading.
    assert watcher.tick(now=108) == settled == watcher.stamp


def test_a_file_the_build_rewrote_in_place_still_counts_as_a_change(tmp_path):
    """Same name, same length — `build-review-html.py` overwriting review.html with a
    report of the same size is not an exotic case, it is the common one."""
    page = tmp_path / "review.html"
    page.write_text("aaaa", encoding="utf-8")
    watcher = srv.Watcher(tmp_path, quiet=0)
    baseline = watcher.stamp
    page.write_text("bbbb", encoding="utf-8")
    os.utime(page, ns=(0, 1234567891))
    watcher.tick(now=200)
    assert watcher.tick(now=201) != baseline


def test_the_git_directory_is_not_watched(tmp_path):
    """A review is often served out of the working tree it describes. Every `git status`
    the reader runs in the terminal beside the page writes the index — and a page that
    reloaded itself on that would be reloading all afternoon, for nothing."""
    (tmp_path / "review.html").write_text("built", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    watcher = srv.Watcher(tmp_path, quiet=0)
    baseline = watcher.stamp
    (tmp_path / ".git" / "index").write_bytes(b"\x01\x02")
    watcher.tick(now=300)
    assert watcher.tick(now=301) == baseline


@pytest.fixture
def watched(tmp_path):
    """The module-level watcher the handler answers out of."""
    (tmp_path / "review.html").write_text("built", encoding="utf-8")
    srv.WATCHER = srv.Watcher(tmp_path, quiet=0)
    try:
        yield srv.WATCHER
    finally:
        srv.WATCHER = None


def test_the_probe_hands_the_page_the_baseline_it_was_served_against(server, watched):
    status, payload = _call(server, "GET", srv.MARKER)
    assert status == 200
    assert json.loads(payload)["watch"] == watched.stamp


def test_a_build_that_stopped_watching_takes_the_reload_away(server):
    """Empty and not absent: the page reads it as "do not poll", the same way an action
    it no longer declares stops being offered by a tab that is still open."""
    srv.WATCHER = None
    status, payload = _call(server, "GET", srv.MARKER)
    assert status == 200 and json.loads(payload)["watch"] == ""


def test_the_watch_endpoint_answers_with_the_stamp_that_moved(server, watched, tmp_path):
    status, payload = _call(server, "GET", srv.WATCH)
    assert status == 200
    first = json.loads(payload)["stamp"]
    assert first == watched.stamp

    (tmp_path / "review.html").write_text("rebuilt", encoding="utf-8")
    watched.tick(now=400)
    watched.tick(now=401)
    status, payload = _call(server, "GET", srv.WATCH)
    assert status == 200
    assert json.loads(payload)["stamp"] != first


def test_a_cross_site_watch_is_refused(server, watched):
    """Guarded like everything else here. The stamp is a fact about the reader's disk —
    it moves when they build — and any tab in the browser could otherwise watch it."""
    status, _ = _call(server, "GET", srv.WATCH, headers={"Sec-Fetch-Site": "cross-site"})
    assert status == 403


def test_a_tab_parked_on_the_report_does_not_keep_the_server_alive(server, watched):
    """The idle clock measures use, and a poller is not a user. Without this, a report
    left open on a second monitor pins a server until the machine reboots — which is the
    artifact `--idle-minutes` exists to prevent."""
    srv.Handler.last_seen = 0.0
    _call(server, "GET", srv.WATCH)
    assert srv.Handler.last_seen == 0.0
    # While anything a person actually did still feeds it.
    _call(server, "GET", "/review.html")
    assert srv.Handler.last_seen > 0.0


def test_the_page_only_polls_when_the_server_said_it_is_watching():
    """A page off disk, out of the zip, or on GitHub Pages must not poll an endpoint
    that is not there — that is the same bug as the editor handles on github.io."""
    assert "if (!j || !j.watch) return;" in build.SERVER_JS
    assert "fetch('/__watch__'" in build.SERVER_JS
    assert "location.reload();" in build.SERVER_JS


def test_the_poll_gives_up_when_the_server_has_been_reaped():
    """The server is mortal by design, and it dies under tabs that are still open. That
    is the end of the poll, not an error to report at somebody."""
    assert "if (++misses < 3) next();" in build.SERVER_JS


# --------------------------------------------------------------------------- #
# the header's Rerun
# --------------------------------------------------------------------------- #
#
# The one command this server runs that the build did not declare, and the exception that
# proves the rule: it takes no id, because there is nothing for the page to name. "Rebuild
# yourself from the repository as it is now" is a property of being served at all, so the
# capability is answered by the probe rather than written into a manifest a build could
# forget — and a page out of the zip has no button, because there is nobody there to ask.


def _slow_refresh(tmp_path, seconds=5):
    """Stand in for `refresh-report.py` with something that takes its time.

    The real program exits in a tenth of a second on a directory with no judgement in it,
    which is the right answer and the wrong stopwatch for testing a lock."""
    script = tmp_path / "slow-refresh.py"
    script.write_text(f"import time\ntime.sleep({seconds})\n", encoding="utf-8")
    return script


def test_the_rerun_runs_the_static_refresh_from_the_repository_root(tmp_path):
    """Two things the plan must get right, and both are about the page ending up next to
    evidence it really refreshed: the producers write to a *relative* `.human-review/`, so
    the cwd is the repository and `--dir` is the review directory inside it."""
    _fresh(tmp_path)
    (tmp_path / ".human-review").mkdir()
    srv.ROOT = tmp_path
    argv, cwd = srv.rerun_plan(tmp_path / ".human-review")
    assert cwd == tmp_path
    assert Path(argv[1]).name == "refresh-report.py"
    assert argv[2:] == ["--dir", ".human-review", "--steps", "static", "--no-serve"]
    # Never the model's half: not the film, not a privacy verdict, not the findings.
    assert "--allow-model" not in argv and "video" not in argv and "all" not in argv


def test_a_review_directory_outside_the_repository_gets_no_rerun(tmp_path):
    """`run-steps.py` writes to `.human-review/assets` relative to where it was launched.
    A rerun from anywhere else would rebuild the page beside evidence it never touched —
    the one outcome nobody can tell from success — so there is no button at all."""
    _fresh(tmp_path)
    srv.ROOT = tmp_path / "repo"
    (srv.ROOT).mkdir()
    assert srv.rerun_plan(tmp_path) is None
    # And with no repository under the served directory, nothing to run it in either.
    srv.ROOT = None
    assert srv.rerun_plan(tmp_path) is None


def test_a_file_added_since_the_base_opens_as_an_all_additions_diff(tmp_path, monkeypatch):
    """Eval run 12: the page dropped every added file's diff link, and the server would
    have refused it too ('does not exist at <sha>'). A file the branch added has a recorded
    before-state — empty — so the diff opens with an empty left side, through `code
    --diff`: the extension bridge reads the base side out of git, where there is none."""
    def git(*a):
        subprocess.run(["git", "-C", str(tmp_path), *a], check=True, capture_output=True)
    git("init", "-q")
    git("config", "user.email", "t@t")
    git("config", "user.name", "t")
    (tmp_path / "old.py").write_text("x = 1\n")
    git("add", ".")
    git("commit", "-qm", "base")
    (tmp_path / "New.java").write_text("class New {}\n")
    git("add", ".")
    git("commit", "-qm", "add")
    srv.ROOT = tmp_path
    ran, bridged = [], []
    monkeypatch.setattr(srv, "code_cli", lambda: "code")
    monkeypatch.setattr(srv, "bridge_diff", lambda *a: bridged.append(a) or True)
    real = subprocess.run

    def fake(argv, **kw):
        ran.append(argv)
        return real(argv, **kw) if argv[0] == "git" else None
    monkeypatch.setattr(srv.subprocess, "run", fake)
    served = tmp_path / ".human-review"
    assert srv.open_diff("New.java", "HEAD^", served, line=1) is None
    diff = next(a for a in ran if a[:2] == ["code", "--diff"])
    before = Path(diff[2])
    assert before.read_bytes() == b"" and before.name.startswith("New@")
    assert bridged == [], "never through the bridge for a file git has no base side of"
    assert srv.open_diff("New.java", "no-such-ref", served) is not None
    srv.ROOT = None


def test_a_fix_commit_opens_as_the_commits_own_diff_never_against_the_tree(tmp_path, monkeypatch):
    """A Fixed card's IDE button (Victor, 30 Oct 2026): `head` is the fix commit and `base`
    its parent. The bridge is asked for that commit; without one, `code --diff` gets the
    file at the parent and at the commit — not the working tree, which has moved on."""
    def git(*a):
        return subprocess.run(["git", "-C", str(tmp_path), *a], check=True,
                              capture_output=True, text=True).stdout.strip()
    git("init", "-q")
    git("config", "user.email", "t@t")
    git("config", "user.name", "t")
    (tmp_path / "A.java").write_text("class A {}\n")
    git("add", ".")
    git("commit", "-qm", "impl")
    (tmp_path / "A.java").write_text("class A { int fixed; }\n")
    git("commit", "-qam", "[auto-fix] fix")
    fix = git("rev-parse", "HEAD")
    (tmp_path / "A.java").write_text("class A { int later; }\n")
    srv.ROOT = tmp_path
    ran, bridged = [], []
    monkeypatch.setattr(srv, "code_cli", lambda: "code")
    monkeypatch.setattr(srv, "bridge_diff", lambda *a: bridged.append(a) or True)
    served = tmp_path / ".human-review"
    assert srv.open_diff("A.java", f"{fix}^", served, line=1, head=fix) is None
    assert bridged[0][1] == git("rev-parse", f"{fix}^") and bridged[0][4] == fix
    monkeypatch.setattr(srv, "bridge_diff", lambda *a: False)
    real = subprocess.run

    def fake(argv, **kw):
        ran.append(argv)
        return real(argv, **kw) if argv[0] == "git" else None
    monkeypatch.setattr(srv.subprocess, "run", fake)
    assert srv.open_diff("A.java", f"{fix}^", served, line=1, head=fix) is None
    diff = next(a for a in ran if a[:2] == ["code", "--diff"])
    assert Path(diff[2]).read_text() == "class A {}\n"
    assert Path(diff[3]).read_text() == "class A { int fixed; }\n"
    assert Path(diff[3]).name == f"A@{fix[:8]}.java"
    assert srv.open_diff("A.java", f"{fix}^", served, head="no-such-ref") is not None
    srv.ROOT = None


def test_the_probe_says_whether_this_page_can_rebuild_itself(server, tmp_path):
    srv.ROOT = tmp_path
    assert json.loads(_call(server, "GET", srv.MARKER)[1])["rerun"] is True
    srv.ROOT = None
    assert json.loads(_call(server, "GET", srv.MARKER)[1])["rerun"] is False


def test_the_rerun_endpoint_really_launches_the_refresh_program(server, tmp_path):
    """Run for real, against the real program, in a directory whose judgement is missing —
    so what comes back is `refresh-report.py`'s own exit 3 and its own sentence about it.
    That is the proof the endpoint reaches the program and not a lookalike."""
    srv.ROOT = tmp_path
    status, payload = _call(server, "POST", srv.RERUN, body={})
    assert status == 200, payload
    snap = _finish(server, json.loads(payload)["run"], deadline=30.0)
    assert snap["exit"] == 3 and snap["state"] == "failed"
    assert "only a model writes" in snap["output"]
    # And a failed rerun is an answer the page can show, not an exception it has to guess
    # the meaning of.
    assert "content.json" in snap["output"]


def test_a_second_click_joins_the_rerun_already_in_flight(server, tmp_path, monkeypatch):
    """One rerun at a time, and the lock is the join. Two `refresh-report.py` runs over one
    directory would have the second build reading assets the first is halfway through
    rewriting; refusing the click instead would leave a reader who could not tell the
    first one had started with nothing on screen either way."""
    srv.ROOT = tmp_path
    monkeypatch.setattr(srv, "REFRESH", _slow_refresh(tmp_path))
    first = json.loads(_call(server, "POST", srv.RERUN, body={})[1])
    second = json.loads(_call(server, "POST", srv.RERUN, body={})[1])
    assert second["run"] == first["run"] and second["state"] == "running"
    assert len([r for r in srv.RUNS.values() if r.action == srv.RERUN_ACTION]) == 1
    srv.RUNS[first["run"]]._kill()


def test_the_rerun_holds_the_reload_until_it_is_finished(server, watched, tmp_path,
                                                         monkeypatch):
    """`refresh-report.py` runs eight producers and a build, and between two of them the
    tree holds still for seconds while a program computes. Six tenths of a second of
    stillness is all the watcher asks for — so without the hold, one rerun reloads the
    reader's tab several times on the way through, each time into a directory one step
    into being rewritten and each time out from under the button they pressed."""
    srv.ROOT = tmp_path
    monkeypatch.setattr(srv, "REFRESH", _slow_refresh(tmp_path))
    baseline = watched.stamp
    run_id = json.loads(_call(server, "POST", srv.RERUN, body={})[1])["run"]

    (tmp_path / ".human-review").mkdir()
    (tmp_path / "review.html").write_text("half a page", encoding="utf-8")
    watched.tick(now=500)
    assert watched.tick(now=501) == baseline, "reloaded mid-rebuild"
    assert json.loads(_call(server, "GET", srv.WATCH)[1])["stamp"] == baseline

    srv.RUNS[run_id]._kill()
    _finish(server, run_id)
    # The run reads as finished a moment before its `on_done` lets go of the hold.
    until = time.time() + 5
    while watched._holds and time.time() < until:
        time.sleep(0.01)
    # Released on every path out, including the one where the command died — and then it
    # is one reload, at the end, which is the one the reader wanted.
    watched.tick(now=600)
    assert watched.tick(now=601) != baseline


def test_a_hold_that_is_released_twice_does_not_silence_the_watcher(tmp_path):
    """A counter that could go negative would leave the page unable to reload for the rest
    of the server's life, with nothing on screen to say so."""
    (tmp_path / "review.html").write_text("built", encoding="utf-8")
    watcher = srv.Watcher(tmp_path, quiet=0)
    baseline = watcher.stamp
    watcher.release()
    watcher.release()
    (tmp_path / "review.html").write_text("rebuilt", encoding="utf-8")
    watcher.tick(now=700)
    assert watcher.tick(now=701) != baseline


@pytest.mark.parametrize("headers, why", [
    ({"Sec-Fetch-Site": "cross-site"}, "a page on the internet may not rebuild this"),
    ({"Host": "review.example.com"}, "a rebound name may not either"),
    ({"X-Human-Review-Token": "not-the-token"}, "nor a caller that never read the probe"),
])
def test_the_rerun_is_guarded_exactly_like_the_rest(server, tmp_path, headers, why):
    srv.ROOT = tmp_path
    status, _ = _call(server, "POST", srv.RERUN, body={}, headers=headers)
    assert status == 403, why


def test_a_form_post_cannot_rebuild_the_page(server, tmp_path):
    """The Content-Type is insisted on, not merely accepted: a form post cannot set it, so
    requiring it is what forces a cross-origin caller through a preflight this server does
    not answer — the browser then never sends the request at all."""
    srv.ROOT = tmp_path
    status, _ = _call(server, "POST", srv.RERUN, body={},
                      headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert status == 415


def test_a_page_that_is_not_served_has_no_rerun_button():
    """Hidden in the markup and raised by the probe, like every other control here. A
    static copy has no process behind it, and a button that copied a shell line instead
    would be handing back the terminal round trip this exists to remove."""
    assert 'id="hr-rerun" hidden' in build.RERUN_CHIP
    assert 'aria-disabled="true"' in build.RERUN_CHIP
    # Per button, from the probe's own answer for that verb — not from "is there a server".
    assert ("if (!window.HR.can(btn.getAttribute('data-rerun'), btn.getAttribute('data-tab'),\n"
            "                       btn.getAttribute('data-card'))) return;") in build.RERUN_JS
    assert "btn.hidden = false;" in build.RERUN_JS
    assert "fetch(route, {" in build.SERVER_JS and "'/__rerun__'" in build.SERVER_JS
    # No clipboard consolation prize: there is nothing to paste that would be this button.
    assert "clipboard" not in build.RERUN_JS


def test_the_masthead_gear_and_a_tab_gear_say_the_same_thing():
    """UX review, 7 Oct 2026: the masthead ⚙️ read "Rebuild the page. Free. Not the
    findings, not the film." and every tab's ⚙️ "Regenerate (scripted, free)" — one glyph,
    two sentences, and the reader left wondering whether they were two presses. One
    sentence now, differing only in its object (4 Dec 2026): what the press does, then
    that a script does it and it is free."""
    tip = re.search(r'data-tip="([^"]*)"', build.RERUN_CHIP).group(1)
    assert tip == "Regenerates the report without rerunning the tests (scripted, free)"
    assert build.TAB_RERUN_TIP == "Regenerates this tab (scripted, free)"


def test_the_served_badge_replaces_static_and_the_rerun_chip_keeps_a_brief_hover():
    """Victor: a `Served` badge replaces `Static` and carries what serving means; the ↺
    beside it says only what the press does."""
    assert build.rerun_face(build.RERUN_MARK_SCRIPT) in build.RERUN_CHIP
    assert "chip-served" in build.RERUN_CHIP
    tip = re.search(r'data-tip="([^"]*)"', build.RERUN_CHIP).group(1)
    assert tip.startswith("Regenerate")
    assert "Served by the review server" not in tip
    assert "mode.hidden = true" not in build.RERUN_JS, "the badge stays beside the ↺"
    assert "chip.textContent = 'Served';" in build.SERVER_JS
    assert "Served by the review server" in build.SERVER_JS


def test_a_running_chip_turns_its_glyph_rather_than_growing_a_word():
    """These chips are one and three characters wide; `Running…` in one reflowed the whole
    masthead the instant it was pressed. The mark that spins is the mark the run glyphs
    down the page spin, so a reader who has seen one knows this one is working."""
    assert "btn.textContent" not in build.RERUN_JS
    assert "data-face" not in build.RERUN_JS
    assert "button.chip-rerun.running .rr-ring { animation:hrspin" in build.CSS
    # The emoji stays still inside the ring: only `.rr-ring` turns.
    # The mark in the face, not the 🤖 the bubble's own words now end on (4 Dec 2026).
    assert build.RERUN_AI_CHIP.index("rr-ring") < build.RERUN_AI_CHIP.index('rr-mark">\U0001F916')


def test_where_the_reader_was_survives_the_rebuild():
    """The reload at the end of a rerun is not always ours — the server watches the
    directory it serves, so the build finishing can reload the tab first. Both routes have
    to land on the same saved place, which is why it is written when the button is pressed
    and not just before a reload we might never reach."""
    # On `HR` now, because three controls end in a reload — the masthead's two Reruns and
    # every command declared with `reload` — and "the same scroll position, saved under the
    # same key, restored on the same event" is not a thing to keep two copies of.
    assert "var remember = window.HR.keepPlace;" in build.RERUN_JS
    assert "sessionStorage.setItem(PLACE" in build.SERVER_JS
    assert "sessionStorage.removeItem(PLACE)" in build.SERVER_JS
    assert "window.scrollTo(0, saved.y)" in build.SERVER_JS


def test_a_failed_rerun_shows_the_last_lines_rather_than_a_shrug():
    assert "rerunfail-log" in build.RERUN_JS
    assert "log.slice(-14)" in build.RERUN_JS
    assert "snap.exit" in build.RERUN_JS


def test_a_finished_rerun_says_how_much_of_it_was_skipped():
    """The README promises a band saying "how many steps re-ran and how many did not, so a
    fast rerun reads as a fast rerun instead of as a button that did nothing" — and there
    was only the failure band. The sentence existed, in `run-steps.py`'s stdout, where a
    reader who pressed a button in a browser never sees it.

    It survives the reload the run ends in, because the run ends in one: stashed on the
    way out, read and cleared on the way in."""
    js = build.RERUN_JS
    assert '<div class="rerundone"' in build.RERUN_DONE
    assert 'id="hr-rerun-done"' in build.RERUN_DONE
    # Status, not alert: nothing here needs interrupting what a screen reader is saying.
    assert 'role="status"' in build.RERUN_DONE and 'role="alert"' not in build.RERUN_DONE
    assert "document.getElementById('hr-rerun-done')" in js
    # Read out of the run's own log, through the same status endpoint the progress line
    # already polls — not recomputed in the page from a second source.
    assert "/^\\[run-steps\\] (.+)$/m" in js
    assert "stash(snap)" in js and "location.reload()" in js
    assert "sessionStorage.setItem(SAID" in js
    assert "sessionStorage.removeItem(SAID)" in js
    # It takes itself away: it is news about a press, and the press is over.
    assert "done.classList.add('going')" in js and "done.hidden = true" in js
    # And the terminal's own `--force` advice is not carried into the page's prose: every
    # command this page offers lives on a clipboard, in a hover.
    assert "split('`--force`')[0]" in js


def test_the_bands_summary_is_the_sentence_run_steps_actually_prints():
    """Two halves of one string, a program apart. `run-steps.py` writes it for this band
    by name; if its wording moves, the regex above stops matching and the band silently
    never appears again — which is the failure this test exists to make loud."""
    import re
    steps = (HERE / "run-steps.py").read_text(encoding="utf-8")
    assert '[run-steps] {ran_n} step(s) re-run, {len(cached_rows)} unchanged and ' in steps
    line = ("\n[run-steps] 0 step(s) re-run, 10 unchanged and skipped \u2014 about 45 s "
            "saved. `--force` re-runs everything.\n[review] wrote review.html\n")
    m = re.search(r"^\[run-steps\] (.+)$", line, re.M)
    assert m and m[1].split("`--force`")[0].strip() == (
        "0 step(s) re-run, 10 unchanged and skipped \u2014 about 45 s saved.")


# --------------------------------------------------------------------------- #
# Rerun + AI
# --------------------------------------------------------------------------- #
#
# The same verb with the model's half in front of it, and the only control on the page that
# spends money. Everything below is about the three things that keeps honest: it is a
# *second* endpoint rather than a flag, it shares the first one's lock, and nothing in the
# test suite may ever actually call a model.


def test_the_ai_rerun_runs_the_model_step_before_the_refresh(tmp_path):
    """The order is the whole claim. The model writes the matrix and the catalogue, then
    the build turns them into the page; reversed, the click would rebuild the page from the
    matrix it is about to replace and leave the reader looking at the old one under a green
    tick. `&&` and not `;`, so a model step that failed is not followed by a build that
    hides it."""
    _fresh(tmp_path)
    (tmp_path / ".human-review").mkdir()
    srv.ROOT = tmp_path
    argv, cwd = srv.rerun_ai_plan(tmp_path / ".human-review")
    assert cwd == tmp_path
    assert argv[:2] == ["/bin/sh", "-c"]
    line = argv[2]
    assert line.index("rerun-model.py") < line.index("refresh-report.py"), \
        "the build must not run before the model it is building from"
    assert " && " in line and "; " not in line
    assert "--allow-model" in line and "--no-serve" in line
    assert "--steps static" in line
    # Never the film, and never the model's *other* half: `content.json` is the layout and
    # the ledes, which is a human's answer and no button's.
    assert "all" not in line.split() and "content.json" not in line


def test_the_printed_command_is_the_command_that_runs(tmp_path):
    """The page prints this line beside the button. A page printing a different line from
    the one the button runs is the only failure mode that control has."""
    _fresh(tmp_path)
    srv.ROOT = tmp_path
    argv, _ = srv.rerun_ai_plan(tmp_path)
    assert argv[2] == srv.rerun_ai_command(".")


def test_the_rerun_runs_the_string_the_manifest_holds_and_not_one_of_its_own(tmp_path):
    """One string, two surfaces — and this is the surface that runs it.

    The command behind the masthead's Rerun used to be written twice: assembled here, as an
    argv, and printed separately by the page for the clipboard. Two authors, one command,
    and by the time anybody looked they had drifted — the line a reader copied was missing
    the interpreter and `--no-serve`, so pasting it did something other than pressing it.
    The build declares it now and this reads it back, literally: `sh -c` over the exact
    bytes the page put on the clipboard, with nothing reconstructed in between."""
    line = "cd /somewhere && /usr/bin/python3 /skill/refresh-report.py --dir . --steps static --no-serve"
    _fresh(tmp_path, {"version": 1, "actions": {
        srv.RERUN_ACTION: {"command": line, "params": {}, "reload": True}}})
    srv.ROOT = tmp_path
    argv, cwd = srv.rerun_plan(tmp_path)
    assert argv == ["/bin/sh", "-c", line]
    assert cwd == tmp_path


def test_the_paid_rerun_runs_the_string_the_manifest_holds_too(tmp_path):
    """Same rule, and the one where drift would be expensive: a copied line that left
    `--allow-model` off would quietly buy nothing, and one that left it on where the button
    did not would buy it twice."""
    line = "cd /somewhere && /usr/bin/python3 /skill/rerun-model.py --dir . && true"
    _fresh(tmp_path, {"version": 1, "actions": {
        srv.RERUN_AI_ACTION: {"command": line, "params": {}, "reload": True}}})
    srv.ROOT = tmp_path
    argv, _ = srv.rerun_ai_plan(tmp_path)
    assert argv == ["/bin/sh", "-c", line]


def test_a_page_older_than_the_declaration_still_reruns(tmp_path):
    """The manifest beside a page built before the rerun was declared in it does not name
    the verb. The fallback is why upgrading the skill does not take the masthead's button
    away from the page the upgrade is for — it comes back the moment that page rebuilds."""
    _fresh(tmp_path)
    (tmp_path / ".human-review").mkdir()
    srv.ROOT = tmp_path
    argv, _ = srv.rerun_plan(tmp_path / ".human-review")
    assert Path(argv[1]).name == "refresh-report.py"


def test_the_two_reruns_are_not_reachable_through_the_plain_run_endpoint(tmp_path):
    """They live in the manifest because that is where their command lives, not because
    they gained a second door. `/__rerun__` and `/__rerun_ai__` carry the shared lock, the
    watcher hold and — for the paid one — the confirmation in front of it; `/__run__` has
    none of those, and the first thing it would skip is the $5."""
    _fresh(tmp_path, {"version": 1, "actions": {
        srv.RERUN_ACTION: {"command": "true", "params": {}},
        srv.RERUN_AI_ACTION: {"command": "true", "params": {}}}})
    srv.ROOT = tmp_path
    for verb in (srv.RERUN_ACTION, srv.RERUN_AI_ACTION):
        run, problem, status = srv.start_run(verb, {}, tmp_path)
        assert run is None and status == 400
        assert "endpoint of its own" in problem


# --------------------------------------------------------------------------- #
# what is already running, and what it has cost
# --------------------------------------------------------------------------- #

def test_the_run_status_endpoint_answers_without_a_run_id(server, tmp_path):
    """"Is anything running here" had no answer, and the gap cost real money.

    A reader pressed Rerun + AI, was joined in silence to a paid run somebody else had
    started an hour earlier over a working tree that had moved since, and had to pay for a
    second one when it turned out not to be theirs. A page cannot warn about a run it
    cannot see, and with no id this endpoint only ever said `no such run`."""
    _fresh(tmp_path)
    srv.ROOT = tmp_path
    status, payload = _call(server, "GET", srv.RUN_STATUS)
    assert status == 200
    idle = json.loads(payload)
    assert idle == {"active": None, "kind": None, "started": None, "joined": 0}


def test_the_global_status_names_the_run_and_when_it_started(server, tmp_path, monkeypatch):
    _fresh(tmp_path, {"version": 1, "actions": {
        "slow": {"command": f"{shlex.quote(sys.executable)} -c 'import time; time.sleep(20)'",
                 "params": {}}}})
    srv.ROOT = tmp_path
    run, problem, _ = srv.start_run("slow", {}, tmp_path)
    assert problem is None
    try:
        state = json.loads(_call(server, "GET", srv.RUN_STATUS)[1])
        assert state["kind"] == "action"
        assert state["active"]["run"] == run.id
        assert state["started"] == pytest.approx(run.started, abs=5)
    finally:
        run._kill()


def _slow_rerun(tmp_path, monkeypatch):
    """A rerun really in flight, so the lock and the refusal are tested against a process
    rather than against a fake state.

    Through `monkeypatch` and never by assigning on the module: `REFRESH` and `MODEL_STEP`
    are process-wide, and a test that leaves a twenty-second sleep behind in one of them
    hands the next test a rerun that never finishes.
    """
    monkeypatch.setattr(srv, "REFRESH", _slow_refresh(tmp_path, 20))
    monkeypatch.setattr(srv, "MODEL_STEP", _slow_refresh(tmp_path, 20))
    run, problem, status, _ = srv.start_rerun(tmp_path / ".human-review")
    assert problem is None and status == 200
    return run


def test_a_paid_rerun_is_refused_while_anything_is_running_rather_than_joined(
        tmp_path, monkeypatch):
    """The free button joins; this one must not.

    A join is the right answer for `Rerun`: the reader could not tell the first one had
    started and the run in flight is what they were asking for. For the paid one it is
    wrong twice over — they are not told what they joined, so somebody else's hour-old run
    over an older tree looks like theirs; and when it turns out not to be, the only way out
    is to press again and pay again. 409, with the run named, and the decision handed back.
    """
    _fresh(tmp_path)
    (tmp_path / ".human-review").mkdir()
    srv.ROOT = tmp_path
    live = _slow_rerun(tmp_path, monkeypatch)
    try:
        run, problem, status, joined = srv.start_rerun(tmp_path / ".human-review", ai=True)
        assert status == 409 and joined is False
        assert run is live, "the refusal has to name what is already going"
        assert "still going" in problem and "wait for it" in problem.lower()
        # …and the free one still joins, and says so.
        run, problem, status, joined = srv.start_rerun(tmp_path / ".human-review")
        assert (problem, status, joined) == (None, 200, True)
        assert run is live
    finally:
        live._kill()


def test_the_page_is_told_it_joined_rather_than_started(server, tmp_path, monkeypatch):
    """A press handed somebody else's run looks exactly like a press that started one."""
    _fresh(tmp_path)
    (tmp_path / ".human-review").mkdir()
    srv.ROOT = tmp_path
    live = _slow_rerun(tmp_path, monkeypatch)
    try:
        status, payload = _call(server, "POST", srv.RERUN, body={})
        assert status == 200
        assert json.loads(payload)["joined"] is True
        status, payload = _call(server, "POST", srv.RERUN_AI, body={})
        assert status == 409
        refused = json.loads(payload)
        assert "still going" in refused["error"]
        assert refused["run"] == live.id, "the page needs the run to show it"
    finally:
        live._kill()


def test_the_price_is_derived_from_what_this_pages_runs_really_cost(tmp_path):
    """`~$5 on Sonnet` was a constant somebody typed once. Three real runs on the demo page
    came in at $4.00, $8.09 and $10.63, so a reader who budgeted for the label was out by a
    factor of two, in the direction that matters."""
    (tmp_path / srv.MODEL_RUNS_FILE).write_text(json.dumps({"version": 1, "runs": [
        {"when": "2026-09-18T09:00:00+00:00", "cost": 4.00},
        {"when": "2026-09-18T12:00:00+00:00", "cost": 8.09},
        {"when": "2026-09-18T18:00:00+00:00", "cost": 10.63}]}), encoding="utf-8")
    price = srv.price_estimate(tmp_path)
    assert price["text"] == "~$7.57"
    assert price["last"] == 10.63, "the last real invoice goes in the dialog"
    assert price["n"] == 3


def test_the_price_counts_only_this_branchs_runs_on_the_model_they_used(tmp_path):
    """Eval run 8's chip: "~$0.16 on Sonnet", out of a row written two hours before the
    branch forked, over a run that was Haiku. A reused `.human-review/` carries other
    branches' runs; the quote is this branch's, and names its model."""
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
           "GIT_AUTHOR_DATE": "2026-10-03T01:33:00Z", "GIT_COMMITTER_DATE": "2026-10-03T01:33:00Z"}
    run = lambda *a: subprocess.run(["git", "-C", str(tmp_path), *a], check=True,
                                    capture_output=True, text=True, env=env).stdout.strip()
    run("init", "-q", "-b", "feat")
    (tmp_path / "x").write_text("x")
    run("add", "-A")
    run("commit", "-qm", "base")
    review = tmp_path / ".human-review"
    review.mkdir()
    (review / "review-commits.json").write_text(json.dumps({"base": run("rev-parse", "HEAD")}))
    (review / srv.MODEL_RUNS_FILE).write_text(json.dumps({"runs": [
        {"when": "2026-10-03T00:03:32+00:00", "model": "sonnet", "cost": 4.0},
        {"when": "2026-10-03T02:00:00+00:00", "model": "sonnet", "cost": 6.0,
         "branch": "another"},
        {"when": "2026-10-03T03:12:02+00:00", "model": "haiku", "cost": 0.165,
         "models": {"claude-haiku-4-5-20251001": 61136}}]}))
    price = srv.price_estimate(review)
    assert price == {"text": "~$0.17", "last": 0.17, "n": 1, "model": "Haiku 4.5"}


def test_a_page_nobody_has_paid_for_says_a_range_and_not_a_number(tmp_path):
    """A number with nothing behind it is a promise. A ledger that is missing, unreadable,
    or holds only runs whose cost could not be read all mean the same thing here."""
    assert srv.price_estimate(tmp_path) == {"text": "~$5\u2013$10", "last": None, "n": 0}
    (tmp_path / srv.MODEL_RUNS_FILE).write_text("{not json", encoding="utf-8")
    assert srv.price_estimate(tmp_path)["n"] == 0
    (tmp_path / srv.MODEL_RUNS_FILE).write_text(
        json.dumps({"runs": [{"when": "x", "cost": None}]}), encoding="utf-8")
    assert srv.price_estimate(tmp_path)["text"] == "~$5\u2013$10"


def test_the_probe_carries_the_price_so_the_button_can_stop_guessing(server, tmp_path):
    _fresh(tmp_path)
    srv.ROOT = tmp_path
    (tmp_path / srv.MODEL_RUNS_FILE).write_text(json.dumps({"runs": [{"cost": 9.5}]}),
                                                encoding="utf-8")
    caps = json.loads(_call(server, "GET", srv.MARKER)[1])
    assert caps["price"]["text"] == "~$9.50" and caps["price"]["last"] == 9.5


def test_no_model_step_beside_us_means_no_paid_button(tmp_path, monkeypatch):
    """The free button survives a skill directory without `rerun-model.py`; the paid one
    does not. A button that quietly did less than its label is worse than no button."""
    _fresh(tmp_path)
    srv.ROOT = tmp_path
    monkeypatch.setattr(srv, "MODEL_STEP", tmp_path / "nowhere.py")
    assert srv.rerun_ai_plan(tmp_path) is None
    assert srv.rerun_plan(tmp_path) is not None


def test_a_review_directory_outside_the_repository_gets_no_paid_rerun(tmp_path):
    """Same honesty condition as the free one: the producers write to a relative
    `.human-review/`, so a rerun from anywhere else would rebuild the page beside evidence
    it never touched — and this one would have paid for the privilege."""
    _fresh(tmp_path)
    srv.ROOT = tmp_path / "repo"
    srv.ROOT.mkdir()
    assert srv.rerun_ai_plan(tmp_path) is None


def test_the_probe_answers_for_each_verb_separately(server, tmp_path, monkeypatch):
    """Two capabilities, not one. A page that inferred the paid one from the free one would
    draw a $5 button over a server with no model step beside it."""
    srv.ROOT = tmp_path
    both = json.loads(_call(server, "GET", srv.MARKER)[1])
    assert both["rerun"] is True and both["rerunAi"] is True
    monkeypatch.setattr(srv, "MODEL_STEP", tmp_path / "nowhere.py")
    one = json.loads(_call(server, "GET", srv.MARKER)[1])
    assert one["rerun"] is True and one["rerunAi"] is False


def test_the_paid_endpoint_launches_the_model_step(server, tmp_path):
    """Run for real, against the real program, in a directory with no report in it — so
    what comes back is `rerun-model.py`'s own refusal and its own sentence about it. That
    is the proof the endpoint reaches the program and not a lookalike, and it is safe to
    run because the program checks the directory before it checks the model."""
    srv.ROOT = tmp_path
    status, payload = _call(server, "POST", srv.RERUN_AI, body={})
    assert status == 200, payload
    snap = _finish(server, json.loads(payload)["run"], deadline=30.0)
    assert snap["state"] == "failed"
    assert "is not a review directory" in snap["output"]
    # And nothing was asked of a model on the way to that refusal. This is the test that
    # would have spent real money: `--dir` is computed *relative to the repository root*,
    # so it is `.` whenever the report is served from the root — and `.` is a directory
    # that exists. Only the content-file check stops a model being handed the repository.
    assert "claude -p" not in snap["output"]


def _ticketed_review(tmp_path, body="1. **Booking a visit lets you choose the vet.**\n"):
    """A review directory whose ticket is already cached, so nothing asks GitHub."""
    review = tmp_path / ".human-review"
    (review / "assets").mkdir(parents=True)
    (review / "content.json").write_text(json.dumps(
        {"pr": {"ticket": {"number": 37, "title": "Link Visit with Vet", "url": "u"}}}),
        encoding="utf-8")
    (review / "ticket-body.json").write_text(json.dumps(
        {"number": 37, "title": "Link Visit with Vet", "url": "u", "author": "v",
         "avatar": "", "createdAt": "2026-06-13T09:31:55Z", "body": body}), encoding="utf-8")
    return review


def test_the_model_step_spends_nothing_on_a_dry_run(tmp_path):
    """Every test of the paid half, and every check that the button is wired to the right
    program, goes through `--dry-run`. So it has to print the whole invocation — the model
    included, because "which model did that page cost" is a question the command answers
    rather than one the invoice does — and call nothing."""
    review = _ticketed_review(tmp_path)
    out = subprocess.run(
        [sys.executable, str(HERE / "rerun-model.py"), "--dir", str(review), "--dry-run"],
        capture_output=True, text=True, cwd=str(tmp_path),
        env={**os.environ, "HUMAN_REVIEW_MAPPING_MODEL": ""})
    assert out.returncode == 0, out.stderr
    # The model, named (Sonnet by default), and no tools: everything it needs is in the prompt.
    assert "claude -p --model sonnet" in out.stdout
    assert '--tools ""' in out.stdout
    assert "dry run" in out.stdout
    # The prompt goes in on stdin and is named, not quoted, with what is asked beside it.
    assert "< matrix-prompt.md + 1 sentences" in out.stdout
    # And it wrote nothing: a dry run that had already copied files away would be a dry
    # run with a side effect.
    assert not (review / ".model-prev").exists()
    assert not (review / "test-mapping.json").exists()


def test_the_mapping_model_is_a_setting_with_a_cheap_default(tmp_path, monkeypatch):
    model = _load("rerun_model", "rerun-model.py")
    monkeypatch.delenv("HUMAN_REVIEW_MAPPING_MODEL", raising=False)
    cfg = tmp_path / "human-review.json"
    assert model.mapping_model(None, cfg) == "sonnet"
    cfg.write_text('{"mappingModel": "haiku"}', encoding="utf-8")
    assert model.mapping_model(None, cfg) == "haiku"
    monkeypatch.setenv("HUMAN_REVIEW_MAPPING_MODEL", "opus")
    assert model.mapping_model(None, cfg) == "opus"
    assert model.mapping_model("haiku", cfg) == "haiku"


def test_the_model_step_refuses_rather_than_half_writing(tmp_path):
    """An answer that fails the schema, or names a sentence it was not asked about or a
    test it was not shown, is not written: the file on disk stays what it was."""
    model = _load("rerun_model", "rerun-model.py")
    asked = {"sentences": [{"id": "s000001", "text": "x", "candidates": ["a.java:1"]}],
             "tests": [{"id": "a.java:1"}]}
    good = {"schema": "test-mapping/1", "sentences": [
        {"id": "s000001", "coverage": "covered",
         "tests": [{"id": "a.java:1", "strength": "asserted", "why": "asserts it"}]}]}
    assert model.check_answer(good, asked) == []
    assert model.check_answer(None, asked) == ["the reply holds no JSON object"]
    invented = json.loads(json.dumps(good))
    invented["sentences"][0]["tests"][0]["id"] = "b.java:9"
    assert any("not one of the tests" in p for p in model.check_answer(invented, asked))
    unasked = json.loads(json.dumps(good))
    unasked["sentences"][0]["id"] = "s000002"
    assert any("not a sentence it was asked" in p for p in model.check_answer(unasked, asked))
    # A reply wrapped in a fence, or in a sentence of prose, still yields its JSON.
    assert model.parse_answer("Here:\n```json\n" + json.dumps(good) + "\n```") == good
    review = tmp_path / ".human-review"
    review.mkdir()
    assert model.missing(review) == ["test-mapping.json"]
    (review / "test-mapping.json").write_text("", encoding="utf-8")
    assert model.missing(review) == ["test-mapping.json"]
    model.install(review, good)
    assert model.missing(review) == []


def test_a_paid_assertion_with_its_line_quoted_survives_the_word_filter():
    """Eval run 12: Sonnet paired the two tests that reverse the whole sort chain with "The
    selected direction SHALL apply to every field in the chain", the script's word filter
    threw both out, and the page showed a false red `missing`. The answer now quotes the
    assertion line of each `asserted` link; one found in the body is not the filter's to
    take — and without a quote the filter may lower, never paint red on its own."""
    model = _load("rerun_model", "rerun-model.py")
    sc = model._semcov()
    body = ("@Test void traversingAllPages() {\n"
            "  assertThat(visited(sort)).isEqualTo(expectedIds(sort));\n}")
    g = {"sentences": [{"id": "s000001",
                        "text": "The selected direction SHALL apply to every field in the chain."}],
         "docs": {"Q.java:127": {"title": sc.terms("traversingAllPages"), "body": sc.terms(body),
                                 "asserts": set(), "lits": set(), "body_text": body}}}
    link = {"id": "Q.java:127", "strength": "asserted", "why": "the whole chain reverses",
            "line": "assertThat(visited(sort)).isEqualTo(expectedIds(sort));"}
    doc = {"schema": "test-mapping/1",
           "sentences": [{"id": "s000001", "coverage": "covered", "tests": [link]}]}
    asked = {"sentences": [{"id": "s000001", "text": "x", "candidates": ["Q.java:127"]}],
             "tests": [{"id": "Q.java:127"}]}
    assert model.check_answer(doc, asked) == [], "`line` is part of a link"
    kept, said = model.downgrade(sc, doc, g)
    assert kept == doc and said == ""
    bare = json.loads(json.dumps(doc))
    del bare["sentences"][0]["tests"][0]["line"]
    lowered, said = model.downgrade(sc, bare, g)
    assert lowered["sentences"][0]["coverage"] == "exercised" and said


def test_an_answer_made_elsewhere_is_checked_and_installed(tmp_path):
    """The Copilot path: `--prompt-only` prints the prompt, the harness's own cheap model
    answers it, `--answer` checks the reply and writes it. A refused reply writes nothing."""
    review = _ticketed_review(tmp_path, body="We had this before: it kept coming back.\n")
    run = lambda *a: subprocess.run(
        [sys.executable, str(HERE / "rerun-model.py"), "--dir", str(review), *a],
        capture_output=True, text=True, cwd=str(tmp_path))
    prompt = run("--prompt-only")
    assert prompt.returncode == 0, prompt.stderr
    asked = json.loads(prompt.stdout.split("```json\n")[-1].split("\n```")[0])
    sid = asked["sentences"][0]["id"]
    reply = tmp_path / "reply.json"
    reply.write_text(json.dumps({"schema": "test-mapping/1", "sentences": [
        {"id": sid, "coverage": "covered", "tests": []}]}), encoding="utf-8")
    bad = run("--answer", str(reply))
    assert bad.returncode == 5 and "needs at least one asserted test" in bad.stderr
    assert not (review / "test-mapping.json").exists()
    reply.write_text(json.dumps({"schema": "test-mapping/1", "sentences": [
        {"id": sid, "coverage": "n/a", "tests": []}]}), encoding="utf-8")
    ok = run("--answer", str(reply))
    assert ok.returncode == 0, ok.stderr
    assert json.loads((review / "test-mapping.json").read_text())["sentences"][0]["id"] == sid


def test_the_answer_being_replaced_is_kept_out_of_the_published_copy(tmp_path):
    """This replaces a judgement rather than refreshing it, so the copy the reader was
    looking at has to survive the click. Dot-prefixed, because `publish-demo.sh` publishes
    what does not start with a dot."""
    model = _load("rerun_model", "rerun-model.py")
    review = tmp_path / ".human-review"
    review.mkdir()
    (review / "test-mapping.json").write_text("old", encoding="utf-8")
    kept = model.keep_previous(review)
    assert kept.name.startswith(".")
    assert (kept / "test-mapping.json").read_text() == "old"
    # Copied, not moved: until the new answer passes, the old one is what the page uses.
    assert (review / "test-mapping.json").is_file()


def test_one_rerun_at_a_time_across_both_endpoints(server, tmp_path, monkeypatch):
    """The lock is shared, and that is not tidiness: the paid rerun ends in a
    `refresh-report.py` of its own, so the free button and the paid one are two names for
    the same collision over one directory. A click on either while the other is working
    joins the run in flight — which is also the only answer that shows a reader who could
    not tell the first one had started what is actually happening."""
    srv.ROOT = tmp_path
    monkeypatch.setattr(srv, "REFRESH", _slow_refresh(tmp_path))
    monkeypatch.setattr(srv, "MODEL_STEP", _slow_refresh(tmp_path))
    paid = json.loads(_call(server, "POST", srv.RERUN_AI, body={})[1])
    free = json.loads(_call(server, "POST", srv.RERUN, body={})[1])
    assert free["run"] == paid["run"], "the free click started a second build"
    assert free["action"] == srv.RERUN_AI_ACTION
    assert len([r for r in srv.RUNS.values()
                if r.action in srv.RERUN_ACTIONS]) == 1
    srv.RUNS[paid["run"]]._kill()


def test_the_free_click_never_starts_the_paid_run(server, tmp_path, monkeypatch):
    """A join hands back a running Run; it does not launch anything. So the worst a shared
    lock can do is give a reader more than they asked for and tell them so in the tail they
    are watching — never spend money on a click that asked for the free half."""
    srv.ROOT = tmp_path
    monkeypatch.setattr(srv, "REFRESH", _slow_refresh(tmp_path))
    first = json.loads(_call(server, "POST", srv.RERUN, body={})[1])
    second = json.loads(_call(server, "POST", srv.RERUN_AI, body={})[1])
    assert second["run"] == first["run"]
    assert second["action"] == srv.RERUN_ACTION, "a free run was relabelled as the paid one"
    srv.RUNS[first["run"]]._kill()


@pytest.mark.parametrize("headers, why", [
    ({"Sec-Fetch-Site": "cross-site"}, "a page on the internet may not spend this money"),
    ({"Host": "review.example.com"}, "a rebound name may not either"),
    ({"X-Human-Review-Token": "not-the-token"}, "nor a caller that never read the probe"),
])
def test_the_paid_rerun_is_guarded_exactly_like_the_rest(server, tmp_path, headers, why):
    srv.ROOT = tmp_path
    status, _ = _call(server, "POST", srv.RERUN_AI, body={}, headers=headers)
    assert status == 403, why


def test_a_form_post_cannot_spend_money(server, tmp_path):
    srv.ROOT = tmp_path
    status, _ = _call(server, "POST", srv.RERUN_AI, body={},
                      headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert status == 415


def test_the_paid_button_says_the_price_before_it_is_pressed(tmp_path):
    """The price is beside the button, always visible, out of the ledger
    (`test_rerun_tips.py`); the hover says only what a click does (Victor, 4 Dec 2026).
    With no run in the ledger the figure is the estimate."""
    tip = re.search(r'data-tip="([^"]*)"', build.RERUN_AI_CHIP).group(1)
    assert tip == "Remaps semantic coverage 🤖"
    from hrbuild.shared import actions, commands
    actions.load_prices(tmp_path, tmp_path, HERE)
    try:
        assert '<span class="rr-cost rr-est" data-price="model"' in commands.rerun_ai_chip()
        assert "~$5–$10</span>" in commands.rerun_ai_chip()
    finally:
        actions.PRICES.clear()
    assert 'id="hr-rerun-ai" hidden' in build.RERUN_AI_CHIP
    # The free one's arrow and the model it adds, and nothing else: the `+` and the flying
    # banknote made a four-glyph rebus nobody could read at chip size. The money is in the
    # hover and the dialog, in words. No words on the face either: `Rerun + AI` said
    # neither the price nor anything the free chip beside it had not already said.
    assert build.RERUN_AI_CHIP.endswith(build.rerun_face("\U0001F916") + "</button>")
    assert "\U0001F4B8" not in build.RERUN_AI_CHIP and "rr-plus" not in build.RERUN_AI_CHIP
    assert build.CMD_RUN not in build.RERUN_AI_CHIP
    assert "Rerun" not in build.RERUN_AI_CHIP[build.RERUN_AI_CHIP.index('data-tip'):]
    # The words are in the accessibility tree, where a glyph-only control has to put them.
    assert 'aria-label="Remaps semantic coverage' in build.RERUN_AI_CHIP


def test_the_confirmation_is_the_pages_own_and_defaults_to_not_spending():
    """`window.confirm` cannot say the price in this page's voice, cannot make the safe
    answer the default one, and is the dialog every reader has been trained to dismiss
    unread — a reflex that on a native confirm costs five dollars and here lands on
    Cancel."""
    # Not called anywhere — the phrase survives in a comment saying why.
    assert "window.confirm(" not in build.RERUN_JS
    assert "confirm(" not in build.RERUN_JS.replace("confirmSpend(", "")
    assert "$5" in build.RERUN_AI_CONFIRM or "$5" in build.RERUN_AI_CHIP
    assert 'role="dialog"' in build.RERUN_AI_CONFIRM
    assert "hrconfirm" in build.RERUN_AI_CONFIRM and "hidden" in build.RERUN_AI_CONFIRM
    # Cancel takes focus when the panel opens, and Escape and the backdrop both mean no.
    assert "if (no && no.focus) no.focus();" in build.RERUN_JS
    assert "ev.key === 'Escape'" in build.RERUN_JS
    assert "if (t === panel) return done(false);" in build.RERUN_JS
    # The free button never reaches it.
    assert "if (!paid) { go(btn); return; }" in build.RERUN_JS


def test_pressing_one_rerun_disables_the_other():
    """The server runs one at a time and a second press on the other would join this run
    rather than start its own — correct, and unreadable: a reader who pressed the free
    button and watched the paid one's log scroll past has been told the wrong thing."""
    assert "buttons.forEach(function (other) { other.disabled = true; });" in build.RERUN_JS
    assert "buttons.forEach(function (other) { other.disabled = false; });" in build.RERUN_JS


# --------------------------------------------------------------------------- #
# opening the report is not a click
# --------------------------------------------------------------------------- #

def test_opening_the_served_page_only_asks_where_and_only_once(server, tmp_path):
    """Opening the page may *ask* the host where the app is — `demo-env-url`, a read — and
    nothing else. It went back and forth: the row once asked on every settle, then only on
    a Where button, which nobody could guess the meaning of; since 29 Sep 2026 it asks by
    itself again, once per page, when nothing answers at the remembered address. What must
    never happen on open is a Start or a Stop, which change what is running.

    Exercised for real: the actual asset file, served by the actual action server, opened
    in an actual browser, with a manifest that declares all three commands and would
    happily run any of them. After the row has settled and had three seconds to think
    about it, `RUNS` holds exactly one run, `demo-env-url`, and nothing is still going."""
    pw = pytest.importorskip("playwright.sync_api")
    _fresh(tmp_path, {"version": 1, "actions": {
        "demo-env": {"command": "printf 'listening\\nhttp://localhost:49521\\n'",
                     "params": {}, "scrape": "url", "reload": False},
        "demo-env-stop": {"command": "true", "params": {}, "scrape": "", "reload": False},
        "demo-env-url": {"command": "printf 'http://localhost:49521\\n'",
                          "params": {}, "scrape": "url", "reload": False},
    }})
    srv.ROOT = tmp_path

    runtime = {"command": "./start-docker.sh up --ref abc123",
               "stop": "./start-docker.sh down --ref abc123",
               "urlCommand": "./start-docker.sh url petclinic-abc123"}
    build.ACTIONS.clear()
    page_html = ("<!doctype html><meta charset=utf-8><style>" + build.CSS + "</style>"
                 + build.runtime_html(runtime) + build.SERVER_JS + build.APP_ENV_JS)
    (tmp_path / "index.html").write_text(page_html, encoding="utf-8")

    with pw.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as e:                       # no chromium installed on this box
            pytest.skip(f"chromium unavailable: {e}")
        try:
            page = browser.new_page()
            page.goto(f"http://{server[0]}:{server[1]}/index.html")
            # `appenv-served` is added inside `window.HR.onready`, after the probe to
            # `/__human_review__` has answered — the same tick the old code used to fire
            # `demo-env-url` from. Settled past that point is the fairest test of whether
            # it still does.
            page.wait_for_function(
                "() => document.querySelector('.appenv').classList"
                ".contains('appenv-served')")
            page.wait_for_timeout(3000)
        finally:
            browser.close()

    ran = sorted(r.action for r in srv.RUNS.values())
    assert ran == ["demo-env-url"], f"opening the page ran {ran}"
    status, payload = _call(server, "GET", srv.RUN_STATUS)
    assert status == 200
    assert json.loads(payload)["active"] is None


# --------------------------------------------------------------------------- #
# one tab's rerun: the ↻ at the end of that tab's own title
# --------------------------------------------------------------------------- #

def test_each_tab_reruns_its_own_producers_and_no_others(tmp_path):
    """The strip's ↻ is the masthead's command narrowed with `--steps`, and the steps are
    the ones `run-steps.STEPS` says feed that tab — static ones first, the tab's own heavy
    ones only when it has nothing else (Sequence has nothing but the traced suite)."""
    build.ACTIONS.clear()
    review = tmp_path / ".human-review"
    review.mkdir()
    got = build.declare_tab_reruns(tmp_path, review, HERE,
                                   ["review", "requirements", "sequence", "logging", "nope"])
    assert got["requirements"]["steps"] == ["tests"]          # never `traces`: that is e2e
    assert got["sequence"]["steps"] == ["sequence"]
    assert "nope" not in got
    free = build.ACTIONS["__rerun__:review"]
    assert "--steps reviewpoints,aftermath --no-serve" in free["command"]
    assert "--allow-model" not in free["command"]
    # Paid only where a tab has a model half, and the Tests one writes the matrix first.
    # The Review tab's paid press is the re-review (`test_rerun_review.py` pins it).
    assert got["requirements"]["ai"] and not got["logging"]["ai"] and got["review"]["ai"]
    paid = build.ACTIONS["__rerun_ai__:requirements"]["command"]
    assert paid.index("rerun-model.py") < paid.index("refresh-report.py")
    assert paid.endswith("--steps tests --no-serve --allow-model")
    # Logging's scan is deterministic now: no paid press to declare.
    assert "__rerun_ai__:logging" not in build.ACTIONS


def test_the_tab_rerun_markup_is_hidden_and_names_its_tab():
    free_only = build.tab_rerun_html("data", "Data", {"steps": ["diagrams"], "ai": False})
    assert 'data-tab="data"' in free_only and "hidden" in free_only
    assert "chip-rerun-ai" not in free_only
    both = build.tab_rerun_html("requirements", "Tests",
                                {"steps": ["tests"], "ai": True, "aiTip": "x", "priced": True})
    assert both.count("<button") == 2 and 'data-rerun="__rerun_ai__"' in both
    assert build.tab_rerun_html("cost", "Cost", None) == ""
    assert 'data-tip="Regenerates this tab (scripted, free)"' in free_only


def test_the_review_tab_rerun_says_it_rebuilds_the_commit_list_not_the_review(tmp_path):
    (tmp_path / "out").mkdir()
    got = build.declare_tab_reruns(tmp_path, tmp_path / "out", HERE, ["review"])
    face = build.tab_rerun_html("review", "Review", got["review"])
    # Copy pass (3 Oct 2026): the price, the verb and what it leaves alone, in one line.
    assert ('data-tip="Refreshes the commit list; findings unchanged (scripted, free)"'
            in face)


def test_the_rerun_endpoint_takes_a_tab_and_only_a_declared_one(tmp_path):
    _fresh(tmp_path, {"version": 1, "actions": {
        "__rerun__:data": {"command": "echo data", "params": {}},
        "__rerun_ai__:requirements": {"command": "echo paid", "params": {}}}})
    assert srv.tab_rerun_plan(tmp_path, False, "data") == (["/bin/sh", "-c", "echo data"],
                                                           tmp_path)
    assert srv.tab_rerun_plan(tmp_path, True, "requirements")[0][-1] == "echo paid"
    # The free verb cannot reach the paid entry, and a name is a key, never a command.
    assert srv.tab_rerun_plan(tmp_path, False, "requirements") is None
    assert srv.tab_rerun_plan(tmp_path, False, "data; rm -rf /") is None
    run, problem, status, _ = srv.start_rerun(tmp_path, tab="city")
    assert run is None and status == 404


def test_the_tests_tab_run_the_suites_press_has_its_own_door(tmp_path):
    """`__rerun_tests__:requirements` rides `/__rerun__` with `mode: "tests"` — never
    `/__run__`. Without a tab it is the masthead's ↺⏳, which this build did not declare."""
    _fresh(tmp_path, {"version": 1, "actions": {
        "__rerun__:requirements": {"command": "echo free", "params": {}},
        "__rerun_tests__:requirements": {"command": "echo suites", "params": {}}}})
    assert srv.tab_rerun_plan(tmp_path, False, "requirements", "tests")[0][-1] == "echo suites"
    assert srv.tab_rerun_plan(tmp_path, False, "requirements")[0][-1] == "echo free"
    _, problem, status = srv.start_run("__rerun_tests__:requirements", {}, tmp_path)
    assert status == 400 and "endpoint of its own" in problem
    _, problem, status, _ = srv.start_rerun(tmp_path, mode="tests")
    assert status == 404 and "no test run" in problem
    assert srv.rerun_tests_plan(tmp_path) is None


def test_the_masthead_run_the_tests_press_is_declared_served_and_refused_on_run(tmp_path):
    """The masthead ↺⏳: `__rerun_tests__` un-narrowed, out of the manifest only, through
    `/__rerun__` with `mode: "tests"` and never through `/__run__`."""
    _fresh(tmp_path, {"version": 1, "actions": {
        "__rerun_tests__": {"command": "echo everything", "params": {}}}})
    assert srv.rerun_tests_plan(tmp_path)[0][-1] == "echo everything"
    _, problem, status = srv.start_run("__rerun_tests__", {}, tmp_path)
    assert status == 400 and "endpoint of its own" in problem
    # The page asks the probe for the un-narrowed one separately, and sends the mode
    # even without a tab.
    assert "caps.rerunTestsAll" in build.SERVER_JS
    assert "mode ? {mode: mode} : {}" in build.SERVER_JS


def test_the_masthead_run_the_tests_chip_names_the_slow_steps(tmp_path):
    skill = Path(build.__file__).resolve().parent
    build.ACTIONS.clear()
    info = build.declare_rerun_tests_action(tmp_path, tmp_path / ".human-review", skill)
    assert info and info["id"] == "__rerun_tests__"
    cmd = build.ACTIONS["__rerun_tests__"]["command"]
    assert "--steps all --force --no-serve" in cmd and build.ACTIONS["__rerun_tests__"]["reload"]
    # Everything `static` leaves out: the run bar lists the steps while they run; the
    # bubble is one line — what a click does, then that it is free and slow (4 Dec 2026).
    for slow in ("traces", "sequence", "city", "dsaudit"):
        assert slow in info["steps"]
    assert info["tip"] == ("Reruns the tests and every other slow step, then regenerates "
                           "the report (scripted, free; takes minutes, needs the app running)")
    chip = build.rerun_tests_chip(info)
    assert 'id="hr-rerun-tests" hidden' in chip and 'data-rerun="__rerun_tests__"' in chip
    assert "data-tab" not in chip
    assert build.RUN_TESTS_FACE in chip and "rr-ring" in chip and "\u23F3" in chip
    assert build.rerun_tests_chip(None) == ""
    build.ACTIONS.clear()


def test_run_the_tests_sits_right_after_the_free_one_in_one_button():
    out = build.tab_rerun_html("requirements", "Tests",
                               {"steps": ["tests"], "ai": True, "aiTip": "x",
                                "extra": '<button data-rerun="__rerun_tests__">t</button>'})
    order = [out.index(f'data-rerun="{i}"') for i in ("__rerun__", "__rerun_tests__",
                                                      "__rerun_ai__")]
    assert order == sorted(order)
    assert build.RUN_TESTS_FACE in build.run_tests_button(
        {"steps": ["tests", "traces"], "tip": "t"})


def test_the_tests_tab_carries_its_third_button_inside_the_pair():
    """Inside the `.tabre` span, so the group moves into the tab's title as one."""
    out = build.tab_rerun_html("requirements", "Tests",
                               {"steps": ["tests"], "ai": True, "aiTip": "x",
                                "extra": '<button data-rerun="__rerun_tests__">t</button>'})
    assert out.index('data-rerun="__rerun_tests__"') < out.rindex("</span>")
    assert out.count("<button") == 3


# Victor, 7 Oct 2026: "Tests ⚙️⏳🤖" read as part of the tab's name. The strip carries the
# labels alone; each tab's presses go where that tab says what it is.
PRESSES = '<span class="tabre"><button data-rerun="__rerun__">r</button></span>'


def test_a_titled_tab_gets_its_presses_at_the_end_of_its_title():
    body = ('<div class="adopthead"><h2 class="tabtitle rm-head"><a href="#">Issue '
            '#37: Link</a></h2><p class="rm-cats">f</p></div><h2>later</h2>')
    out = build.place_tab_reruns("requirements", "Tests", body, PRESSES)
    assert f"Link</a>{PRESSES}</h2>" in out and out.count(PRESSES) == 1


def test_the_review_tab_gets_them_at_the_end_of_its_pile_line_not_on_a_later_h2():
    body = ('<p class="sub counts pilelede"><a>6 assumptions</a> <button>Publish'
            '</button></p><h2 id="assumed">Implementation assumptions</h2>')
    out = build.place_tab_reruns("review", "Review", body, PRESSES)
    assert f"Publish</button>{PRESSES}</p>" in out


def test_the_api_tab_gets_them_after_the_last_word_of_its_verdict_band():
    body = '<div class="adopthead"><div class="apiverdict green"><span class="v">ok</span></div></div>'
    out = build.place_tab_reruns("api", "API", body, PRESSES)
    assert f'<span class="v">ok</span>{PRESSES}</div></div>' in out


def test_the_data_tab_gets_one_set_per_card_after_each_title():
    card = ('<div class="diagram dgm-toggles"><div class="head"><b>{}</b>'
            '<a class="dgm-src">x.puml</a></div></div>')
    body = card.format("Domain Model") + card.format("Database") + card.format("Conceptual")
    out = build.place_tab_reruns("data", "Data", body, PRESSES)
    assert out.count(PRESSES) == 3
    assert f"<b>Database</b>{PRESSES}<a" in out


def test_structure_is_given_a_title_and_its_presses_end_it():
    body = '<div class="diagram"><div class="head"><b>Java packages</b></div></div>'
    out = build.place_tab_reruns("packages", "Structure", body, PRESSES)
    assert out.startswith(f'<div class="adopthead"><h2 class="tabtitle">Structure diagrams'
                          f'{PRESSES}</h2></div>')
    # The title is there on a static copy too, where there is nothing to press.
    assert build.place_tab_reruns("packages", "Structure", body, "").startswith(
        '<div class="adopthead"><h2 class="tabtitle">Structure diagrams</h2></div>')


def test_an_untitled_tab_with_presses_is_given_its_label_and_one_without_is_left_alone():
    assert build.place_tab_reruns("x", "Odd", "<p>a</p>", PRESSES) == (
        f'<div class="adopthead"><h2 class="tabtitle">Odd{PRESSES}</h2></div><p>a</p>')
    assert build.place_tab_reruns("x", "Odd", "<p>a</p>", "") == "<p>a</p>"


def test_the_db_diagram_is_titled_database():
    assert build._pretty("DB") == "Database" and build._pretty("DomainModel") == "Domain Model"


def test_the_strip_styles_and_the_progress_bar_no_longer_look_for_presses_on_the_strip():
    assert '.tab[aria-selected="true"] + .tabre' not in build.CSS
    assert ".tabstrip .tabre" not in build.RERUN_JS
    assert "getElementById('tabbtn-' + id)" in build.RERUN_JS
    assert "strip.append(tab_rerun_html" not in (HERE / "build-review-html.py").read_text()


# --------------------------------------------------------------------------- #
# one report, one server — on real sockets, in real detached processes
# --------------------------------------------------------------------------- #
# Successive refreshes of one report once produced 7655 → 7656 → 7657: past an occupied
# preferred port, only *free* ports were looked for, never the one already serving this
# report. Run on high ports so nothing a reader has open (:7654 and friends) is touched.

def _free_run(n: int) -> int:
    """A base port with `n` free ports from it, well away from the 7654 neighbourhood."""
    import random
    for _ in range(200):
        base = random.randint(41000, 59000)
        if all(srv.free(p) for p in range(base, base + n + srv.PORT_SPAN)):
            return base
    pytest.skip("no run of free ports on loopback")


def _serve_cli(directory, port, *extra):
    p = subprocess.run([sys.executable, str(HERE / "serve-review.py"), str(directory),
                        "--port", str(port), "--no-open", "--no-watch", "--idle-minutes", "2",
                        *extra], capture_output=True, text=True, timeout=30)
    assert p.returncode == 0, p.stderr
    return p.stdout.strip(), p.stderr


def test_refreshes_of_one_report_reuse_its_server_past_another_checkouts(tmp_path):
    a, b = tmp_path / "a" / ".human-review", tmp_path / "b" / ".human-review"
    a.mkdir(parents=True)
    b.mkdir(parents=True)
    base = _free_run(3)
    pids = []
    try:
        url_a, _ = _serve_cli(a, base)
        assert url_a == f"http://127.0.0.1:{base}/review.html"
        pid_a = srv.probe(base)["pid"]
        pids.append(pid_a)

        url_b, err = _serve_cli(b, base)                 # a second checkout: next free port
        assert url_b == f"http://127.0.0.1:{base + 1}/review.html"
        assert "already serves" in err
        pid_b = srv.probe(base + 1)["pid"]
        pids.append(pid_b)
        assert json.loads((b / srv.IDENTITY_FILE).read_text())["port"] == base + 1

        for _ in range(3):                               # the refreshes that used to walk
            again, _ = _serve_cli(b, base)
            assert again == url_b
        assert srv.probe(base + 1)["pid"] == pid_b, "a refresh replaced the server"
        assert srv.free(base + 2), "a refresh started one more server"
        assert srv.probe(base)["pid"] == pid_a, "the other checkout's server was touched"

        _serve_cli(b, base, "--stop")                    # stops b's server, never a's
        for _ in range(50):
            if srv.probe(base + 1) is None:
                break
            time.sleep(0.1)
        assert srv.probe(base + 1) is None
        assert srv.probe(base)["pid"] == pid_a
        for _ in range(20):                              # its own record goes with it
            if not (b / srv.IDENTITY_FILE).exists():
                break
            time.sleep(0.1)
        assert not (b / srv.IDENTITY_FILE).exists()
        assert (a / srv.IDENTITY_FILE).exists()
    finally:
        for pid in pids:
            try:
                os.kill(pid, 15)
            except OSError:
                pass


# --------------------------------------------------------------------------- #
# +1 LLM script: the Demo film's script, owned like the matrix
# --------------------------------------------------------------------------- #

film = _load("rerun_film", "rerun-film.py")


def _film_review(tmp_path, script: str | None = "module.exports = async () => ({ok: true});\n"):
    review = tmp_path / ".human-review"
    review.mkdir(parents=True, exist_ok=True)
    (review / "content.json").write_text("{}", encoding="utf-8")
    if script is not None:
        (review / "feature-script.js").write_text(script, encoding="utf-8")
    return review


def _stub_claude(tmp_path, writes: str | None, cost=1.25, exit_code=0):
    """A `claude` on PATH that spends nothing: it reads the prompt, writes `writes` as the
    film script (or nothing), prints what `-p --output-format json` prints, and exits."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    body = tmp_path / "stub-script.js"
    if writes is not None:
        body.write_text(writes, encoding="utf-8")
    stub = bin_dir / "claude"
    stub.write_text(
        "#!/bin/sh\ncat > /dev/null\n"
        + (f"cp {shlex.quote(str(body))} .human-review/feature-script.js\n"
           if writes is not None else "")
        + f"echo '{{\"total_cost_usd\": {cost}, \"result\": \"stub wrote it\"}}'\n"
        + f"exit {exit_code}\n", encoding="utf-8")
    stub.chmod(0o755)
    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ.get('PATH', '')}")
    env.pop("HUMAN_REVIEW_FEATURE_SCRIPT", None)
    return env


def _run_film(tmp_path, env, *extra):
    return subprocess.run([sys.executable, str(HERE / "rerun-film.py"),
                           "--dir", ".human-review", *extra],
                          capture_output=True, text=True, cwd=str(tmp_path), env=env,
                          timeout=120)


needs_node = pytest.mark.skipif(not __import__("shutil").which("node"),
                                reason="the script is checked with node")


def test_the_film_step_spends_nothing_on_a_dry_run(tmp_path):
    """The whole invocation, the model named, the prompt going in on stdin — and nothing
    called, nothing copied away. Every check that the button is wired goes through this."""
    review = _film_review(tmp_path)
    env = _stub_claude(tmp_path, writes="SHOULD NOT BE WRITTEN")
    out = _run_film(tmp_path, env, "--dry-run")
    assert out.returncode == 0, out.stderr
    assert "claude -p --model sonnet" in out.stdout
    assert re.search(r"--add-dir \S+\s+< film-prompt\.md", out.stdout)
    assert "dry run" in out.stdout
    assert not (review / ".model-prev").exists()
    assert not (review / film.RUNS_LEDGER).exists()
    assert "SHOULD NOT" not in (review / "feature-script.js").read_text()


def test_the_film_prompt_carries_the_contract_it_is_paid_for():
    prompt = film.PROMPT.read_text(encoding="utf-8")
    assert film.PROMPT.name == "film-prompt.md"
    for words in (".human-review/feature-script.js", "module.exports", "derive",
                  "every", "say(", "waitFor", "FAILED to reach:", "not filmable:",
                  "{ok", ".model-prev/", "refresh-report.py --steps video",
                  "do **not** commit"):
        assert words in prompt, words


def test_the_film_step_refuses_a_directory_that_is_not_a_review(tmp_path):
    env = _stub_claude(tmp_path, writes="x")
    out = _run_film(tmp_path, env)
    assert out.returncode == 2 and "is not a review directory" in out.stderr
    assert "claude -p" not in out.stdout


def test_the_script_being_replaced_is_kept_with_its_helpers(tmp_path):
    """Copied, not moved, into the dot-prefixed folder `publish-demo.sh` never publishes —
    and the helper it `require`s goes with it, or the kept film cannot be put back."""
    review = _film_review(tmp_path, "module.exports = require('./helper.js');\n")
    (review / "helper.js").write_text("module.exports = async () => ({});\n")
    kept = film.keep_previous(review)
    assert kept.name.startswith(".") and kept == review / ".model-prev"
    assert (kept / "feature-script.js").read_text() == "module.exports = require('./helper.js');\n"
    assert (kept / "helper.js").is_file()
    assert (review / "feature-script.js").is_file()
    # No script, nothing to keep — and no folder made for it.
    assert film.keep_previous(_film_review(tmp_path / "bare", script=None)) is None
    assert not (tmp_path / "bare" / ".human-review" / ".model-prev").exists()


@needs_node
def test_the_film_step_checks_what_the_recorder_would_refuse(tmp_path):
    d = tmp_path
    cases = {"ok.js": ("module.exports = async ({page, say}) => ({ok: true});", None),
             "missing-dep.js": ("const pw = require('no-such-module-here');\n"
                                "module.exports = async () => pw;", None),
             "empty.js": ("  \n", "empty"),
             "syntax.js": ("module.exports = async ( => {", "does not parse"),
             "object.js": ("module.exports = {run: 1};", "does not export a function"),
             "throws.js": ("throw new Error('boom');", "throws when loaded")}
    for name, (body, why) in cases.items():
        (d / name).write_text(body, encoding="utf-8")
        got = film.broken(d / name)
        assert (got is None) if why is None else (why in got), (name, got)
    assert film.broken(d / "absent.js") == "it was not written"


@needs_node
def test_the_film_step_refuses_a_broken_script_and_keeps_the_old_one(tmp_path):
    """A stubbed model writes a script that does not parse: the run exits non-zero before
    the film step is reached, says why, and the script the reader had is in `.model-prev/`.
    The money was spent either way, so the ledger records it."""
    old = "module.exports = async () => ({ok: true, note: 'old'});\n"
    review = _film_review(tmp_path, old)
    env = _stub_claude(tmp_path, writes="module.exports = async ( => {\n", cost=1.25)
    out = _run_film(tmp_path, env)
    assert out.returncode == 4, (out.stdout, out.stderr)
    assert "does not parse" in out.stderr and ".model-prev" in out.stderr
    assert (review / ".model-prev" / "feature-script.js").read_text() == old
    runs = json.loads((review / film.RUNS_LEDGER).read_text())["runs"]
    assert runs[-1]["cost"] == 1.25
    # And the matrix's ledger is not where it went: the two buttons quote separate prices.
    assert not (review / ".model-runs.json").exists()


@needs_node
def test_the_film_step_accepts_a_script_that_exports_a_function(tmp_path):
    review = _film_review(tmp_path)
    env = _stub_claude(tmp_path, writes="module.exports = async ({page, say}) => "
                                        "({ok: true, note: 'new'});\n")
    out = _run_film(tmp_path, env)
    assert out.returncode == 0, out.stderr
    assert "film script rewritten" in out.stdout
    assert "note: 'new'" in (review / "feature-script.js").read_text()


@needs_node
def test_the_film_step_refuses_a_run_that_wrote_nothing(tmp_path):
    review = _film_review(tmp_path, script=None)
    env = _stub_claude(tmp_path, writes=None)
    out = _run_film(tmp_path, env)
    assert out.returncode == 4 and "was not written" in out.stderr
    assert not (review / ".model-prev").exists()


def test_the_demo_tab_has_a_paid_press_that_writes_the_script_then_films_it(tmp_path):
    """Declared in the same register as every other press, so the button and the line the
    server runs are one string: the film's program first, then the tab's own refresh —
    `--steps video` — with no `--allow-model`, since the recorder buys nothing."""
    build.ACTIONS.clear()
    (tmp_path / "out").mkdir()
    got = build.declare_tab_reruns(tmp_path, tmp_path / "out", HERE, ["behaviour"])
    info = got["behaviour"]
    assert info["steps"] == ["video"]
    assert info["ai"] and info["priced"] and info["price"] == "film"
    entry = build.ACTIONS["__rerun_ai__:behaviour"]
    cmd = entry["command"]
    assert cmd.index("rerun-film.py") < cmd.index("refresh-report.py")
    assert "rerun-model.py" not in cmd and "--allow-model" not in cmd
    assert cmd.endswith("--steps video --no-serve")
    assert entry["reload"], "the tab reloads when the film is done"
    assert build.TAB_AI["behaviour"][0] == "film"
    assert build.AI_STEPS["film"][0] == "rerun-film.py"
    # The server runs exactly the registered line.
    (tmp_path / "out" / srv.ACTIONS_FILE).write_text(
        json.dumps({"version": 1, "actions": build.ACTIONS}), encoding="utf-8")
    srv._manifest.update(mtime=None, actions={})
    srv.ROOT = tmp_path
    assert srv.tab_rerun_plan(tmp_path / "out", True, "behaviour") == \
        (["/bin/sh", "-c", cmd], tmp_path)


def test_the_demo_tab_paid_press_is_served_only_and_quotes_its_own_price(tmp_path):
    """Hidden in the markup of every copy, raised only by the probe (`rerun.js`), like the
    Tests tab's — so off disk and out of the zip it never appears. Its hover is filled out
    of the film's own ledger, named by `data-price`, never the matrix's figure."""
    (tmp_path / "out").mkdir()
    got = build.declare_tab_reruns(tmp_path, tmp_path / "out", HERE, ["behaviour"])
    face = build.tab_rerun_html("behaviour", "Demo", got["behaviour"])
    assert face.count("<button") == 2
    paid = face[face.index("chip-rerun-ai"):]
    assert 'data-rerun="__rerun_ai__"' in paid and 'data-tab="behaviour"' in paid
    assert " hidden " in paid and 'aria-disabled="true"' in paid
    assert 'data-price="film"' in paid
    assert ('data-tip="Rewrites the film script with AI, then re-records the film '
            '(takes minutes)."') in paid
    assert "\U0001F916" in paid
    confirm = html.unescape(paid.split('data-confirm="', 1)[1].split('"', 1)[0])
    for words in ("feature-script.js", "diff", ".model-prev"):
        assert words in confirm, words
    # The Tests tab's keeps the matrix's figure and names no other.
    tests = build.declare_tab_reruns(tmp_path, tmp_path / "out", HERE, ["requirements"])
    assert 'data-price="model"' in build.tab_rerun_html("requirements", "Tests",
                                                        tests["requirements"])
    js = build.RERUN_JS
    assert "getAttribute('data-price')" in js and "caps.prices" in js
    assert ("if (!window.HR.can(btn.getAttribute('data-rerun'), btn.getAttribute('data-tab'),\n"
            "                       btn.getAttribute('data-card'))) return;") in js


def test_the_probe_prices_the_film_out_of_its_own_ledger(server, tmp_path):
    _fresh(tmp_path)
    srv.ROOT = tmp_path
    (tmp_path / srv.MODEL_RUNS_FILE).write_text(json.dumps({"runs": [{"cost": 9.5}]}),
                                                encoding="utf-8")
    caps = json.loads(_call(server, "GET", srv.MARKER)[1])
    assert caps["prices"]["model"]["text"] == "~$9.50"
    # Never run: the estimate, and the model the film's program says it would run on.
    assert caps["prices"]["film"] == {"text": srv.FILM_PRICE_UNKNOWN, "last": None, "n": 0,
                                      "model": srv._alias_name(srv.rerun_model("film"))}
    (tmp_path / srv.FILM_RUNS_FILE).write_text(
        json.dumps({"runs": [{"cost": 1.0}, {"cost": 2.0}]}), encoding="utf-8")
    caps = json.loads(_call(server, "GET", srv.MARKER)[1])
    assert caps["prices"]["film"]["text"] == "~$1.50" and caps["prices"]["film"]["last"] == 2.0
    assert caps["price"]["text"] == "~$9.50", "the matrix's figure is untouched"
    assert srv.FILM_RUNS_FILE == film.RUNS_LEDGER and srv.FILM_RUNS_FILE.startswith(".")


def test_every_rerun_press_wears_one_face_the_ring_around_one_emoji():
    """Victor, 5 Oct 2026: masthead, tab strip and the Tests tab's own press are one round
    button — a ↻ ring around a single emoji naming the kind of rerun: ⚙️ scripts, ⏳ the
    slow steps, 🤖 a model. One helper draws all of them."""
    out = build.tab_rerun_html("requirements", "Tests", {"steps": ["tests"], "ai": True,
                                                         "aiTip": "x"})
    faces = [build.RERUN_CHIP, build.RUN_TESTS_FACE, build.RERUN_AI_CHIP, out]
    for face in faces:
        assert "rr-ring" in face and build.CMD_RUN not in face
    assert build.rerun_face(build.RERUN_MARK_SCRIPT) in build.RERUN_CHIP
    assert build.RUN_TESTS_FACE == build.rerun_face(build.RERUN_MARK_SLOW)
    assert out.count('class="rr-ring"') == 2 and build.RERUN_MARK_AI in out

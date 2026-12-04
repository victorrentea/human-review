#!/usr/bin/env python3
"""Several snapshots go out in one commit and one push.

Every push to main deploys Pages and rebuilds the zip, so publishing `demo2` and then `demo`
did all of it twice, for two pages that were rebuilt together. Run against a real clone and a
real bare remote, because what is pinned is what reaches the remote.

Run with:  python3 -m pytest test_publish_demo.py
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
PUBLISH = HERE / "publish-demo.sh"


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout


def _repo(tmp_path: Path) -> tuple[Path, Path]:
    """A checkout of the skill's repo, as much of it as publishing touches, and its remote."""
    remote, repo = tmp_path / "remote.git", tmp_path / "repo"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    subprocess.run(["git", "clone", "-q", str(remote), str(repo)], check=True,
                   capture_output=True)
    _git(repo, "checkout", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    (repo / "demo").mkdir()
    (repo / "demo" / "index.html").write_text("  <h2>One caveat</h2>\n", encoding="utf-8")
    (repo / "README.md").write_text("no featured demo here\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "start")
    _git(repo, "push", "-q", "-u", "origin", "main")
    return repo, remote


def _snapshot(tmp_path: Path, name: str) -> Path:
    d = tmp_path / name / ".human-review"
    d.mkdir(parents=True)
    (d / "review.html").write_text(f"<p>{name}</p>", encoding="utf-8")
    (d / "content.json").write_text(json.dumps({"title": name}), encoding="utf-8")
    return d


def _publish(repo: Path, *args) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", str(PUBLISH), *map(str, args)], capture_output=True, text=True,
                          env={**os.environ, "HUMAN_REVIEW_REPO": str(repo)})


def test_two_snapshots_are_one_commit_and_one_push(tmp_path):
    repo, remote = _repo(tmp_path)
    before = _git(remote, "rev-parse", "main").strip()
    p = _publish(repo, "--push", f"one={_snapshot(tmp_path, 'a')}", f"two={_snapshot(tmp_path, 'b')}")
    assert p.returncode == 0, p.stdout + p.stderr
    assert _git(remote, "rev-list", "--count", f"{before}..main").strip() == "1"
    assert _git(remote, "log", "-1", "--format=%s", "main").strip() == \
        "demo: publish one two snapshots"
    files = _git(remote, "show", "--name-only", "--format=", "main").split()
    assert {"demo/one/review.html", "demo/two/review.html", "demo/index.html"} <= set(files)


def test_several_snapshots_must_be_pushed(tmp_path):
    """Staged and left there, the next commit anybody makes in this checkout would carry them."""
    repo, _ = _repo(tmp_path)
    p = _publish(repo, f"one={_snapshot(tmp_path, 'a')}")
    assert p.returncode == 2 and "--push" in p.stderr
    assert not (repo / "demo" / "one").exists()


def test_one_snapshot_still_publishes_the_way_it_did(tmp_path):
    repo, remote = _repo(tmp_path)
    p = _publish(repo, "one", _snapshot(tmp_path, "a"), "--push")
    assert p.returncode == 0, p.stdout + p.stderr
    assert _git(remote, "log", "-1", "--format=%s", "main").strip() == "demo: publish one snapshot"


# ── a demo does not ship with its own film failed ─────────────────────────────────

def _failed_film(snapshot: Path) -> Path:
    (snapshot / "assets").mkdir()
    (snapshot / "assets" / "feature.verdict.json").write_text(json.dumps(
        {"exit": 3, "missed": ["/pets, 8 cues (7 with a box) -> /Users/x/feature.raw.webm"]}),
        encoding="utf-8")
    return snapshot


def test_a_snapshot_whose_film_failed_is_refused_in_one_line(tmp_path):
    """Demo 1 was online for two days under "The feature did not hold on film" (2-4 Dec
    2026): the recorder said exit 3 and the publish copied it out all the same."""
    repo, remote = _repo(tmp_path)
    before = _git(remote, "rev-parse", "main").strip()
    p = _publish(repo, "one", _failed_film(_snapshot(tmp_path, "a")), "--push")
    assert p.returncode == 1
    assert p.stderr.strip() == ("publish-demo: refusing one — its Demo film failed (recorder "
                                "exit 3, never reached /pets); re-film it, or pass "
                                "--allow-failed-film")
    assert not (repo / "demo" / "one").exists()
    assert _git(remote, "rev-parse", "main").strip() == before


def test_one_failed_film_among_several_stages_none_of_them(tmp_path):
    repo, _ = _repo(tmp_path)
    p = _publish(repo, "--push", f"one={_snapshot(tmp_path, 'a')}",
                 f"two={_failed_film(_snapshot(tmp_path, 'b'))}")
    assert p.returncode == 1 and "refusing two" in p.stderr
    assert not (repo / "demo" / "one").exists(), "the good one was not staged on its own"


def test_a_page_built_from_a_failed_film_is_refused_after_the_film_was_fixed(tmp_path):
    """The verdict is gone (the re-film held) and the page was not rebuilt: it still says
    the feature did not hold."""
    repo, _ = _repo(tmp_path)
    snap = _snapshot(tmp_path, "a")
    (snap / "review.html").write_text('<div class="vidverdict" role="alert">x</div>',
                                      encoding="utf-8")
    p = _publish(repo, "one", snap, "--push")
    assert p.returncode == 1 and "rebuild it" in p.stderr


def test_the_flag_publishes_a_failed_film_on_purpose(tmp_path):
    repo, remote = _repo(tmp_path)
    for args in (("one", _failed_film(_snapshot(tmp_path, "a")), "--push", "--allow-failed-film"),
                 ("--push", "--allow-failed-film",
                  f"two={_failed_film(_snapshot(tmp_path, 'b'))}")):
        p = _publish(repo, *args)
        assert p.returncode == 0, p.stdout + p.stderr
    assert "demo/two/review.html" in _git(remote, "ls-tree", "-r", "--name-only", "main")


# ── what a demo should show and does not: said, never refused ─────────────────────

NO_E2E = "publish-demo: warning, not a refusal: one: the PR adds no end-to-end test"
NO_MUTAGENT = ("publish-demo: warning, not a refusal: one: Mutagent did not run "
               "(no mutagent/results.json)")


def _tests(snapshot: Path, added: list[str], browser: list[str]) -> Path:
    """The run's own test ledger: what the PR added, and which files a browser ran."""
    (snapshot / "assets").mkdir(exist_ok=True)
    (snapshot / "assets" / "test-changes.json").write_text(json.dumps({"tests": [
        {"path": f, "name": "t", "status": "added"} for f in added] + [
        {"path": f, "name": "old", "status": "unchanged"} for f in browser]}), encoding="utf-8")
    (snapshot / "assets" / "test-coverage.json").write_text(json.dumps({"tests": [
        {"file": f, "source": "jacoco+v8"} for f in browser] + [
        {"file": "be/src/test/java/VisitTest.java", "source": "jacoco"}]}), encoding="utf-8")
    return snapshot


def test_a_pr_with_no_added_e2e_test_and_no_mutagent_is_published_with_two_warnings(tmp_path):
    """Demo 1, 4 Dec 2026: API tests and Angular specs only, and Mutagent never ran. An
    existing browser test the PR did not add does not count."""
    repo, remote = _repo(tmp_path)
    snap = _tests(_snapshot(tmp_path, "a"),
                  added=["be/src/test/java/VisitTest.java", "fe/src/app/x.component.spec.ts",
                         "be/src/test/resources/features/visits.feature"],
                  browser=["e2e/src/add-visit.spec.ts"])
    p = _publish(repo, "one", snap, "--push")
    assert p.returncode == 0, p.stdout + p.stderr
    assert [l for l in p.stderr.splitlines() if "warning" in l] == [NO_E2E, NO_MUTAGENT]
    assert "demo/one/review.html" in _git(remote, "ls-tree", "-r", "--name-only", "main")


def test_an_added_browser_test_and_a_mutagent_run_leave_no_warning(tmp_path):
    repo, _ = _repo(tmp_path)
    for i, added in enumerate((["e2e/src/visits.spec.ts"], ["e2e/src/visits-sort.feature"])):
        snap = _tests(_snapshot(tmp_path, f"s{i}"), added=added,
                      browser=["e2e/src/visits.spec.ts"])
        (snap / "mutagent").mkdir()
        (snap / "mutagent" / "results.json").write_text("{}", encoding="utf-8")
        p = _publish(repo, "one", snap)
        assert p.returncode == 0, p.stdout + p.stderr
        assert "warning" not in p.stderr, p.stderr


def test_the_warnings_come_once_per_snapshot_when_several_are_published(tmp_path):
    repo, _ = _repo(tmp_path)
    p = _publish(repo, "--push", f"one={_snapshot(tmp_path, 'a')}", f"two={_snapshot(tmp_path, 'b')}")
    assert p.returncode == 0, p.stdout + p.stderr
    assert p.stderr.count("one: the PR adds no end-to-end test") == 1
    assert p.stderr.count("two: Mutagent did not run") == 1


def test_a_published_snapshot_carries_no_path_of_the_machine_that_built_it(tmp_path):
    """Victor, 5 Dec 2026: each published page had ~1,500 `/Users/<name>/…` paths. The
    checkout's root becomes `/checkout` (encoded spellings too), so the page's own root and
    the paths under it still agree; the source beside the checkout is left as it was."""
    import urllib.parse
    repo, _ = _repo(tmp_path)
    checkout = tmp_path / "petclinic-x"
    snap = checkout / ".human-review"
    snap.mkdir(parents=True)
    (snap / "content.json").write_text("{}", encoding="utf-8")
    root = str(checkout.resolve())
    page = (f'<html data-hr-root="{root}"><a href="vscode://file/{root}/src/A.java:3:1">A</a>'
            f'<a href="x?file={urllib.parse.quote(root + "/src/A.java", safe="")}">B</a>'
            f'<p>{os.path.expanduser("~")}/.m2/repository/x.jar</p></html>')
    (snap / "review.html").write_text(page, encoding="utf-8")
    (snap / "film.webm").write_bytes(b"\x1a\x45\xdf\xa3\xff\xfe" + root.encode())
    done = _publish(repo, "--push", f"demo9={snap}")
    assert done.returncode == 0, done.stderr
    out = (repo / "demo" / "demo9" / "review.html").read_text(encoding="utf-8")
    assert root not in out and os.path.expanduser("~") not in out and "%2FUsers" not in out
    assert 'data-hr-root="/checkout"' in out and "vscode://file//checkout/src/A.java:3:1" in out
    assert "file=%2Fcheckout%2Fsrc%2FA.java" in out and "~/.m2/repository/x.jar" in out
    assert root in (snap / "review.html").read_text(encoding="utf-8"), "the source keeps its paths"
    assert (repo / "demo" / "demo9" / "film.webm").read_bytes().endswith(root.encode()), "binaries untouched"

"""The `drawio://` opener that `install-drawio-url-handler.sh` installs.

Any web page can open a `drawio://` URL, not only the review page, so the decoded path is
attacker text. Until Dec 2026 it was spliced into AppleScript source for the "No file at"
notification, and `%22` closed the string: `drawio://x%22%20%26%20(do%20shell%20script…`
ran a shell command as the user. Here the opener runs with `osascript` and `open` stubbed,
recording their arguments.
"""
from __future__ import annotations

import os
import re
import stat
import subprocess
import urllib.parse
from pathlib import Path

import pytest

INSTALLER = Path(__file__).with_name("install-drawio-url-handler.sh")


@pytest.fixture
def opener(tmp_path):
    body = re.search(r"<<'OPENER'\n(.*?)\nOPENER\n", INSTALLER.read_text(), re.S).group(1)
    script = tmp_path / "open-drawio.sh"
    script.write_text(body + "\n")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    log = tmp_path / "calls"
    for tool in ("osascript", "open"):
        stub = bin_ / tool
        stub.write_text(f'#!/bin/bash\nprintf "%s\\n" "{tool}" "$@" "--end--" >> "{log}"\n')
        stub.chmod(0o755)

    def run(url: str):
        env = {**os.environ, "PATH": f"{bin_}:/usr/bin:/bin"}
        done = subprocess.run(["/bin/bash", str(script), url], env=env, capture_output=True, text=True)
        calls = log.read_text().split("--end--\n")[:-1] if log.exists() else []
        log.unlink(missing_ok=True)
        return done.returncode, [c.splitlines() for c in calls]

    return run


def scripts_of(call: list[str]) -> list[str]:
    """The AppleScript source lines of an osascript call: every value after a `-e`."""
    return [call[i + 1] for i, a in enumerate(call) if a == "-e"]


def test_a_quote_in_the_url_never_reaches_applescript_source(opener):
    payload = 'x" & (do shell script "touch /tmp/pwned") & "'
    code, calls = opener("drawio://" + urllib.parse.quote(payload))
    assert code == 1
    assert [c[0] for c in calls] == ["osascript"]
    assert not any("do shell script" in line for line in scripts_of(calls[0]))
    assert calls[0][-1].endswith(payload)       # shown, as data, through argv


def test_a_missing_diagram_is_reported_through_argv(opener, tmp_path):
    missing = tmp_path / 'say "hi".drawio.png'
    code, calls = opener("drawio://" + urllib.parse.quote(str(missing)))
    assert code == 1
    assert [c[0] for c in calls] == ["osascript"]
    assert calls[0][-1] == f"No file at {missing}"
    assert not any(str(missing) in line for line in scripts_of(calls[0]))


@pytest.mark.parametrize("path", ["relative.drawio.png", "/etc/passwd", "-a Terminal"])
def test_only_absolute_drawio_files_are_opened(opener, path):
    code, calls = opener("drawio://" + urllib.parse.quote(path))
    assert code == 1
    assert [c[0] for c in calls] == ["osascript"]


def test_a_real_diagram_opens_in_drawio(opener, tmp_path):
    diagram = tmp_path / "my docs" / "C.drawio.png"
    diagram.parent.mkdir()
    diagram.write_bytes(b"png")
    code, calls = opener("drawio://" + urllib.parse.quote(str(diagram)))
    assert code == 0
    assert calls == [["open", "-b", "com.jgraph.drawio.desktop", str(diagram)]]

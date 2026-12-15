#!/usr/bin/env python3
"""shoot-review.py without a browser: what it may delete, and what its gallery prints.

Run with:  python3 -m pytest test_shoot_review.py
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("shoot_review", HERE / "shoot-review.py")
shoot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(shoot)


@pytest.fixture
def source(tmp_path):
    hr = tmp_path / "project" / ".human-review"
    hr.mkdir(parents=True)
    (hr / "review.html").write_text("<html></html>", encoding="utf-8")
    return hr


def test_an_out_folder_that_is_not_a_gallery_is_refused_and_kept(source, tmp_path):
    """`--out` is wiped whole before the shots go in; a snapshot or a checkout named by
    mistake must survive, and be refused before anything else happens."""
    out = tmp_path / "checkout"
    out.mkdir()
    (out / "README.md").write_text("mine", encoding="utf-8")
    with pytest.raises(SystemExit, match="refusing to replace"):
        shoot.main([str(source), "--out", str(out)])
    assert (out / "README.md").read_text(encoding="utf-8") == "mine"


def test_an_empty_folder_or_one_of_its_own_galleries_may_be_replaced(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    marked = tmp_path / "marked"
    (marked / "light").mkdir(parents=True)
    (marked / shoot.GALLERY_MARK).write_text("", encoding="utf-8")
    legacy = tmp_path / "legacy"           # a gallery written before the mark existed
    (legacy / "shots").mkdir(parents=True)
    (legacy / "index.html").write_text("", encoding="utf-8")
    assert all(shoot.replaceable(d) for d in (empty, marked, legacy))
    (legacy / "review.html").write_text("", encoding="utf-8")
    assert not shoot.replaceable(legacy)


def test_the_gallery_lede_is_the_subtitle_text_not_its_markup(tmp_path):
    shots = {"light": [{"title": "Review", "file": "01-review.png"}]}
    shoot.build_gallery(tmp_path, "T", 'A <img src=x onerror=alert(1)>vet &amp; &lt;b&gt;',
                        shots, [], "demo")
    page = (tmp_path / "index.html").read_text(encoding="utf-8")
    assert "<img src=x" not in page
    assert '<p class="lede">A vet &amp; &lt;b&gt;</p>' in page

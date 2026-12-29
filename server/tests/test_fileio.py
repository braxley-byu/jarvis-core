"""Crash-safe saves: a write is all-or-nothing, secrets stay private, a damaged file doesn't break every load after
it, and the backups now include the routines, his instructions and the skills."""
import json
import os
import stat
import threading

import pytest

from core import fileio
from core.config import DATA


def test_save_json_round_trip_and_no_temp_files_left(tmp_path):
    p = tmp_path / "a" / "data.json"
    fileio.save_json(p, {"x": 1, "name": "Brax"}, indent=1)
    assert json.loads(p.read_text()) == {"x": 1, "name": "Brax"}
    assert [f.name for f in p.parent.iterdir()] == ["data.json"]


def test_private_files_are_owner_only(tmp_path):
    p = tmp_path / "token.json"
    fileio.save_json(p, {"t": "secret"}, private=True)
    if os.name == "posix":
        assert stat.S_IMODE(p.stat().st_mode) == 0o600


def test_a_normal_file_keeps_its_permissions(tmp_path):
    p = tmp_path / "notes.md"
    p.write_text("old")
    if os.name == "posix":
        os.chmod(p, 0o640)
        fileio.save_text(p, "new")
        assert stat.S_IMODE(p.stat().st_mode) == 0o640
    assert p.read_text() == "new"


def test_a_value_that_cant_be_saved_leaves_the_old_file_alone(tmp_path):
    p = tmp_path / "agents.json"
    fileio.save_json(p, [{"name": "inbox"}])
    with pytest.raises(TypeError):
        fileio.save_json(p, {"bad": object()})
    assert json.loads(p.read_text()) == [{"name": "inbox"}]
    assert [f.name for f in tmp_path.iterdir()] == ["agents.json"]


def test_a_failed_write_leaves_the_old_file_and_no_temp(tmp_path, monkeypatch):
    p = tmp_path / ".env"
    p.write_text("GEMINI_API_KEY=abc\n")

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(fileio.os, "replace", boom)
    with pytest.raises(OSError):
        fileio.save_text(p, "GEMINI_API_KEY=abc\nNEW=1\n", private=True)
    assert p.read_text() == "GEMINI_API_KEY=abc\n"
    assert [f.name for f in tmp_path.iterdir()] == [".env"]


def test_two_threads_saving_at_once_never_mix(tmp_path):
    p = tmp_path / "google_token.json"
    big = {k: "x" * 2000 for k in "abcdefghij"}
    errors = []

    def save(tag):
        try:
            for _ in range(30):
                fileio.save_json(p, {**big, "who": tag})
        except Exception as e:  # pragma: no cover
            errors.append(e)

    ts = [threading.Thread(target=save, args=(t,)) for t in ("gmail", "calendar", "drive")]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errors
    assert json.loads(p.read_text())["who"] in ("gmail", "calendar", "drive")


def test_load_json_sets_a_damaged_file_aside(tmp_path):
    p = tmp_path / "connectors.json"
    p.write_text('{"notion": {"url": "https://')   # cut off mid-write
    assert fileio.load_json(p, {}) == {}
    assert (tmp_path / "connectors.json.broken").exists()
    assert fileio.load_json(tmp_path / "missing.json", []) == []
    (tmp_path / "empty.json").write_text("")
    assert fileio.load_json(tmp_path / "empty.json", {"d": 1}) == {"d": 1}


def test_backups_include_routines_instructions_and_skills():
    import sqlite3

    from abilities import household
    (DATA / "instructions.md").write_text("Never schedule before 9 on Saturdays.")
    c = sqlite3.connect(DATA / "jobs.sqlite")
    c.execute("CREATE TABLE IF NOT EXISTS apscheduler_jobs(id TEXT)")
    c.execute("INSERT INTO apscheduler_jobs VALUES ('morning-brief')")
    c.commit()
    c.close()
    out = household.backup_now()
    day = sorted((DATA / "backups").iterdir())[-1]
    assert (day / "instructions.md").read_text().startswith("Never schedule")
    rows = sqlite3.connect(day / "jobs.sqlite").execute("SELECT id FROM apscheduler_jobs").fetchall()
    assert ("morning-brief",) in rows
    assert (day / "skills").is_dir()
    assert out.endswith(day.name)

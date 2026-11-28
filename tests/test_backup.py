"""Unit tests for the Automated Backup System service layer (backup.py).

Run from the project folder with:

    pip install -r requirements-dev.txt
    pytest

Tests use temporary data and backup directories, so they never touch
the real ``jobs.json`` or ``backups/``.
"""

from __future__ import annotations

import os
import zipfile
from datetime import datetime, timedelta

import pytest

import backup


@pytest.fixture(autouse=True)
def isolated_data(tmp_path, monkeypatch):
    """Point the service at fresh temporary data/backup dirs per test."""
    monkeypatch.setattr(backup, "DATA_FILE", str(tmp_path / "jobs.json"))
    monkeypatch.setattr(backup, "BACKUP_DIR", str(tmp_path / "backups"))


@pytest.fixture()
def source_dir(tmp_path):
    """A small folder with two files to back up."""
    src = tmp_path / "src"
    (src / "sub").mkdir(parents=True)
    (src / "a.txt").write_text("hello\n")
    (src / "sub" / "b.txt").write_text("world\n")
    return str(src)


def test_add_job_defaults(source_dir):
    """A new job is manual-only with no runs yet."""
    job = backup.add_job("Docs", [source_dir])
    assert job["id"] == 1
    assert job["interval_minutes"] == 0
    assert job["last_run"] is None
    assert job["history"] == []


def test_add_job_rejects_blank_name(source_dir):
    """A blank job name is refused."""
    with pytest.raises(backup.BackupError, match="Job name is required"):
        backup.add_job("   ", [source_dir])


def test_add_job_rejects_missing_source(tmp_path):
    """A source that does not exist is refused."""
    with pytest.raises(backup.BackupError, match="does not exist"):
        backup.add_job("Bad", [str(tmp_path / "nope")])


def test_add_job_rejects_negative_interval(source_dir):
    """A negative interval is refused."""
    with pytest.raises(backup.BackupError, match="Interval must be"):
        backup.add_job("Bad", [source_dir], interval_minutes=-5)


def test_run_backup_creates_zip(source_dir):
    """Running a backup writes a zip with both files inside."""
    job = backup.add_job("Docs", [source_dir])
    entry = backup.run_backup(job["id"])
    assert entry["files"] == 2
    assert entry["file"].endswith(".zip")
    path = os.path.join(backup.BACKUP_DIR, entry["file"])
    assert os.path.isfile(path)
    with zipfile.ZipFile(path) as zf:
        assert len(zf.namelist()) == 2
    jobs = backup.load_jobs()
    assert jobs[0]["last_run"] is not None
    assert len(jobs[0]["history"]) == 1


def test_run_backup_missing_job():
    """Running a missing job is refused."""
    with pytest.raises(backup.BackupError, match="No backup job"):
        backup.run_backup(99)


def test_run_backup_prunes_old(source_dir, monkeypatch):
    """Only the newest MAX_BACKUPS_PER_JOB archives are kept."""
    monkeypatch.setattr(backup, "MAX_BACKUPS_PER_JOB", 2)
    job = backup.add_job("Docs", [source_dir])
    for _ in range(3):
        backup.run_backup(job["id"])
    jobs = backup.load_jobs()
    assert len(jobs[0]["history"]) == 2
    assert len(os.listdir(backup.BACKUP_DIR)) == 2


def test_due_jobs_manual_never_due(source_dir):
    """Manual-only jobs are never due."""
    backup.add_job("Manual", [source_dir], interval_minutes=0)
    assert backup.due_jobs() == []


def test_due_jobs_interval_elapsed(source_dir):
    """A scheduled job whose interval elapsed is due; a fresh one is not."""
    job = backup.add_job("Hourly", [source_dir], interval_minutes=60)
    assert backup.due_jobs()  # never run -> due immediately
    backup.run_backup(job["id"])
    assert backup.due_jobs() == []
    past = datetime.now() - timedelta(minutes=61)
    jobs = backup.load_jobs()
    jobs[0]["last_run"] = past.isoformat(timespec="seconds")
    backup.save_jobs(jobs)
    assert len(backup.due_jobs()) == 1


def test_restore_round_trip(source_dir, tmp_path):
    """A backup restores its files into the destination folder."""
    job = backup.add_job("Docs", [source_dir])
    entry = backup.run_backup(job["id"])
    dest = str(tmp_path / "restored")
    where = backup.restore_backup(entry["file"], dest)
    assert where == os.path.abspath(dest)
    assert open(os.path.join(dest, "src", "a.txt")).read() == "hello\n"


def test_restore_rejects_bad_filename(tmp_path):
    """Path-traversal filenames are refused on restore."""
    with pytest.raises(backup.BackupError, match="Invalid backup filename"):
        backup.restore_backup("../evil.zip", str(tmp_path))


def test_restore_rejects_missing_file(tmp_path):
    """Restoring a backup that does not exist is refused."""
    with pytest.raises(backup.BackupError, match="No backup file"):
        backup.restore_backup("nope.zip", str(tmp_path))


def test_delete_job_keeps_files(source_dir):
    """Deleting a job keeps its backup archives on disk."""
    job = backup.add_job("Docs", [source_dir])
    entry = backup.run_backup(job["id"])
    backup.delete_job(job["id"])
    assert backup.load_jobs() == []
    assert os.path.isfile(os.path.join(backup.BACKUP_DIR, entry["file"]))
    with pytest.raises(backup.BackupError, match="No backup job"):
        backup.delete_job(job["id"])


def test_load_jobs_corrupt_file(tmp_path, monkeypatch):
    """A corrupt jobs file falls back to an empty list."""
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    monkeypatch.setattr(backup, "DATA_FILE", str(bad))
    assert backup.load_jobs() == []


def test_job_stats(source_dir):
    """Stats count jobs, scheduled jobs, backups and bytes."""
    backup.add_job("A", [source_dir], interval_minutes=60)
    job = backup.add_job("B", [source_dir])
    backup.run_backup(job["id"])
    stats = backup.job_stats()
    assert stats["jobs"] == 2
    assert stats["scheduled"] == 1
    assert stats["backups"] == 1
    assert stats["total_bytes"] > 0

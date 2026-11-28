#!/usr/bin/env python3
"""Automated Backup System — schedule backups of selected folders and
maintain backup history.

Architecture
------------
This module is the **service layer**: pure functions that own the data
and the rules (``load_jobs`` / ``save_jobs`` plus ``add_job``,
``run_backup``, ``delete_job``, ``restore_backup`` and
``due_jobs``). They raise :class:`BackupError` on bad input instead of
printing or exiting, so the command-line app and the Flask web app
(``app.py``) can both use them.

The ``cmd_*`` functions at the bottom are the thin command-line
wrappers. ``app.py`` does the same for HTTP requests.

Backups are ``.zip`` archives stored in ``backups/`` next to this
file; job definitions and history live in ``jobs.json``.

Scheduling honesty: this is a local tool with no system cron. A job
whose interval has elapsed is run when the web app handles a request
(``app.py`` checks on each dashboard load and runs due jobs in a
background thread) or when ``backup.py check-due`` is run. The UI
says this plainly.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import threading
import zipfile
from datetime import datetime, timedelta

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_FILE = os.path.join(BASE_DIR, "jobs.json")
BACKUP_DIR = os.path.join(BASE_DIR, "backups")

# Keep at most this many backups per job; older ones are pruned.
MAX_BACKUPS_PER_JOB = 10


class BackupError(ValueError):
    """Raised when a backup operation is invalid (bad input, missing job)."""


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------

def load_jobs() -> list[dict]:
    """Load all backup jobs (empty list when missing/corrupt)."""
    if not os.path.exists(DATA_FILE):
        return []
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError):
        print(f"Warning: {DATA_FILE} is corrupted; starting with an "
              "empty list.", file=sys.stderr)
        return []
    return data if isinstance(data, list) else []


def save_jobs(jobs: list[dict]) -> None:
    """Persist ``jobs`` as indented JSON."""
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(jobs, f, indent=2, ensure_ascii=False)


def next_id(jobs: list[dict]) -> int:
    """Return the next free job id for ``jobs``."""
    return max((j["id"] for j in jobs), default=0) + 1


def find_job(jobs: list[dict], job_id: int) -> dict | None:
    """Return the job with ``job_id``, or ``None`` when missing."""
    for job in jobs:
        if job["id"] == job_id:
            return job
    return None


def slugify(name: str) -> str:
    """Turn a job name into a safe filename fragment."""
    slug = "".join(c if c.isalnum() or c in "-_" else "-" for c in name.strip().lower())
    return slug.strip("-") or "backup"


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------

def zip_folder(source: str, zf: zipfile.ZipFile, arc_prefix: str) -> int:
    """Add ``source`` (file or folder) to ``zf``; return files added."""
    count = 0
    if os.path.isfile(source):
        zf.write(source, os.path.join(arc_prefix, os.path.basename(source)))
        return 1
    for dirpath, dirnames, filenames in os.walk(source):
        dirnames[:] = [d for d in dirnames if d not in {"__pycache__", ".git"}]
        for name in filenames:
            full = os.path.join(dirpath, name)
            arc = os.path.join(arc_prefix, os.path.relpath(full, source))
            zf.write(full, arc)
            count += 1
    return count


def prune_old_backups(job: dict) -> None:
    """Delete backup files beyond ``MAX_BACKUPS_PER_JOB`` for ``job``."""
    history = job.get("history", [])
    for entry in history[MAX_BACKUPS_PER_JOB:]:
        path = os.path.join(BACKUP_DIR, entry["file"])
        if os.path.exists(path):
            try:
                os.unlink(path)
            except OSError:
                pass
    job["history"] = history[:MAX_BACKUPS_PER_JOB]


# ---------------------------------------------------------------------------
# Service operations
# ---------------------------------------------------------------------------

def add_job(name: str, sources: list[str], interval_minutes: int = 0) -> dict:
    """Create a backup job and return it.

    ``interval_minutes`` is 0 for manual-only jobs. Raises
    :class:`BackupError` on a blank name, no sources, a missing source
    folder, or a negative interval.
    """
    name = name.strip()
    if not name:
        raise BackupError("Job name is required.")
    if not sources:
        raise BackupError("At least one source folder is required.")
    clean_sources = []
    for source in sources:
        source = os.path.expanduser(source.strip())
        if not source:
            continue
        if not os.path.exists(source):
            raise BackupError(f"Source does not exist: {source!r}.")
        clean_sources.append(os.path.abspath(source))
    if not clean_sources:
        raise BackupError("At least one source folder is required.")
    if interval_minutes < 0:
        raise BackupError("Interval must be 0 (manual only) or more minutes.")
    jobs = load_jobs()
    job = {
        "id": next_id(jobs),
        "name": name,
        "sources": clean_sources,
        "interval_minutes": interval_minutes,
        "created": datetime.now().isoformat(timespec="seconds"),
        "last_run": None,
        "last_status": None,
        "history": [],
    }
    jobs.append(job)
    save_jobs(jobs)
    return job


def list_jobs() -> list[dict]:
    """Return all jobs, newest first."""
    return sorted(load_jobs(), key=lambda j: j["id"], reverse=True)


def run_backup(job_id: int) -> dict:
    """Create a zip backup for ``job_id`` now and return the history entry.

    Raises :class:`BackupError` when the job is missing or a source
    has disappeared since the job was created.
    """
    jobs = load_jobs()
    job = find_job(jobs, job_id)
    if job is None:
        raise BackupError(f"No backup job with id {job_id}.")
    for source in job["sources"]:
        if not os.path.exists(source):
            raise BackupError(f"Source no longer exists: {source!r}. "
                              "Edit or delete the job.")
    os.makedirs(BACKUP_DIR, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S%f")  # microseconds keep rapid runs unique
    filename = f"{slugify(job['name'])}-{stamp}.zip"
    dest = os.path.join(BACKUP_DIR, filename)
    files = 0
    try:
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as zf:
            for source in job["sources"]:
                files += zip_folder(source, zf, os.path.basename(source.rstrip(os.sep)) or "root")
    except OSError as exc:
        if os.path.exists(dest):
            os.unlink(dest)
        raise BackupError(f"Could not write backup: {exc}")
    entry = {
        "file": filename,
        "created": datetime.now().isoformat(timespec="seconds"),
        "size": os.path.getsize(dest),
        "files": files,
        "status": "ok",
    }
    job["history"].insert(0, entry)
    prune_old_backups(job)
    job["last_run"] = entry["created"]
    job["last_status"] = "ok"
    save_jobs(jobs)
    return entry


def due_jobs(now: datetime | None = None) -> list[dict]:
    """Return scheduled jobs whose interval has elapsed.

    A job with interval 0 is manual-only and never due; a job that has
    never run is due immediately.
    """
    now = now or datetime.now()
    due = []
    for job in load_jobs():
        interval = job.get("interval_minutes", 0)
        if not interval:
            continue
        last = job.get("last_run")
        if last is None:
            due.append(job)
        else:
            try:
                last_dt = datetime.fromisoformat(last)
            except ValueError:
                due.append(job)
                continue
            if now - last_dt >= timedelta(minutes=interval):
                due.append(job)
    return due


def run_due_jobs() -> list[dict]:
    """Run every due job; return the new history entries (failures noted)."""
    entries = []
    for job in due_jobs():
        try:
            entries.append(run_backup(job["id"]))
        except BackupError as exc:
            jobs = load_jobs()
            target = find_job(jobs, job["id"])
            if target is not None:
                target["last_status"] = f"failed: {exc}"
                save_jobs(jobs)
    return entries


def run_due_jobs_async() -> None:
    """Run due jobs in a daemon thread (used by the web app)."""
    thread = threading.Thread(target=run_due_jobs, daemon=True)
    thread.start()


def delete_job(job_id: int) -> dict:
    """Delete a job (its backup files are kept) and return it.

    Raises :class:`BackupError` when the job is missing.
    """
    jobs = load_jobs()
    job = find_job(jobs, job_id)
    if job is None:
        raise BackupError(f"No backup job with id {job_id}.")
    jobs.remove(job)
    save_jobs(jobs)
    return job


def restore_backup(filename: str, dest: str) -> str:
    """Extract ``filename`` from ``backups/`` into ``dest``; return ``dest``.

    Raises :class:`BackupError` on a missing file, a bad archive, or
    an unsafe path (``..`` escapes are rejected).
    """
    if os.path.basename(filename) != filename or ".." in filename:
        raise BackupError("Invalid backup filename.")
    path = os.path.join(BACKUP_DIR, filename)
    if not os.path.isfile(path):
        raise BackupError(f"No backup file {filename!r}.")
    if not zipfile.is_zipfile(path):
        raise BackupError(f"{filename!r} is not a valid backup archive.")
    dest = os.path.abspath(os.path.expanduser(dest))
    os.makedirs(dest, exist_ok=True)
    with zipfile.ZipFile(path) as zf:
        for member in zf.namelist():
            target = os.path.abspath(os.path.join(dest, member))
            if not target.startswith(dest + os.sep):
                raise BackupError("Backup contains an unsafe path; restore aborted.")
        zf.extractall(dest)
    return dest


def job_stats() -> dict[str, int]:
    """Return ``{"jobs", "scheduled", "backups", "total_bytes"}`` counts."""
    jobs = load_jobs()
    backups = sum(len(j.get("history", [])) for j in jobs)
    total = 0
    if os.path.isdir(BACKUP_DIR):
        for name in os.listdir(BACKUP_DIR):
            try:
                total += os.path.getsize(os.path.join(BACKUP_DIR, name))
            except OSError:
                pass
    return {
        "jobs": len(jobs),
        "scheduled": sum(1 for j in jobs if j.get("interval_minutes")),
        "backups": backups,
        "total_bytes": total,
    }


def format_job(job: dict) -> str:
    """Render one job as a multi-line string for the command line."""
    interval = job["interval_minutes"]
    sched = "manual only" if not interval else f"every {interval} min"
    return (f"[{job['id']}] {job['name']} ({sched})\n"
            f"    sources: {', '.join(job['sources'])}\n"
            f"    last run: {job.get('last_run') or '-'} "
            f"({job.get('last_status') or '-'}) | backups: {len(job.get('history', []))}")


# ---------------------------------------------------------------------------
# Command-line wrappers (thin: arguments -> service -> printed output)
# ---------------------------------------------------------------------------

def cmd_add(args: argparse.Namespace) -> int:
    """Add a backup job from parsed CLI arguments."""
    try:
        job = add_job(args.name, args.source, args.interval)
    except BackupError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(f"Added backup job [{job['id']}] {job['name']!r}.")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    """List backup jobs from parsed CLI arguments."""
    jobs = list_jobs()
    if not jobs:
        print("No backup jobs yet.")
        return 0
    for job in jobs:
        print(format_job(job))
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    """Run a backup now from parsed CLI arguments."""
    try:
        entry = run_backup(args.id)
    except BackupError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(f"Backup created: {entry['file']} "
          f"({entry['files']} files, {entry['size']} bytes).")
    return 0


def cmd_history(args: argparse.Namespace) -> int:
    """Show a job's backup history from parsed CLI arguments."""
    jobs = load_jobs()
    job = find_job(jobs, args.id)
    if job is None:
        print(f"Error: No backup job with id {args.id}.", file=sys.stderr)
        return 1
    if not job.get("history"):
        print(f"Job [{job['id']}] {job['name']!r} has no backups yet.")
        return 0
    for entry in job["history"]:
        print(f"{entry['created']}  {entry['file']}  "
              f"{entry['files']} files, {entry['size']} bytes")
    return 0


def cmd_delete(args: argparse.Namespace) -> int:
    """Delete a backup job from parsed CLI arguments."""
    try:
        job = delete_job(args.id)
    except BackupError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(f"Deleted backup job [{job['id']}] {job['name']!r} (backup files kept).")
    return 0


def cmd_restore(args: argparse.Namespace) -> int:
    """Restore a backup from parsed CLI arguments."""
    try:
        dest = restore_backup(args.file, args.dest)
    except BackupError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(f"Restored {args.file!r} into {dest}.")
    return 0


def cmd_check_due(args: argparse.Namespace) -> int:
    """Run all due scheduled jobs from parsed CLI arguments."""
    entries = run_due_jobs()
    if not entries:
        print("No scheduled backups are due.")
        return 0
    for entry in entries:
        print(f"Backup created: {entry['file']}.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line argument parser."""
    parser = argparse.ArgumentParser(
        prog="backup.py",
        description="Automated Backup System — schedule backups of "
                    "selected folders and keep a backup history.")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("add-job", help="Add a backup job.")
    p.add_argument("name", help="Job name.")
    p.add_argument("--source", action="append", required=True,
                   help="Folder (or file) to back up; repeat for more.")
    p.add_argument("--interval", type=int, default=0,
                   help="Minutes between automatic backups (0 = manual only).")
    p.set_defaults(func=cmd_add)

    p = sub.add_parser("list", help="List backup jobs.")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("run", help="Run a backup now.")
    p.add_argument("id", type=int, help="Job id.")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("history", help="Show a job's backup history.")
    p.add_argument("id", type=int, help="Job id.")
    p.set_defaults(func=cmd_history)

    p = sub.add_parser("delete", help="Delete a backup job (files kept).")
    p.add_argument("id", type=int, help="Job id.")
    p.set_defaults(func=cmd_delete)

    p = sub.add_parser("restore", help="Restore a backup archive.")
    p.add_argument("file", help="Backup filename, e.g. my-job-20261127-120000.zip.")
    p.add_argument("dest", help="Folder to restore into.")
    p.set_defaults(func=cmd_restore)

    p = sub.add_parser("check-due", help="Run all due scheduled backups now.")
    p.set_defaults(func=cmd_check_due)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Entry point for the command-line app."""
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())

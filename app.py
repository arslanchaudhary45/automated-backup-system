#!/usr/bin/env python3
"""Automated Backup System — web UI (Flask).

Thin routes only: each handler parses and validates its HTTP input,
calls one service function from :mod:`backup`, then renders a page or
redirects. All backup rules live in ``backup.py``.

Scheduling honesty: there is no system cron here. Due scheduled jobs
are checked on every dashboard load and run in a background thread;
the dashboard says so. ``backup.py check-due`` does the same from
the command line.

Run it with:

    pip install -r requirements.txt
    python app.py

Then open http://127.0.0.1:5000 in your browser.
Set the PORT environment variable to use a different port.
The command-line app still works: python3 backup.py --help
"""

from __future__ import annotations

import os
import sys

from flask import Flask, flash, redirect, render_template, request, send_from_directory, url_for

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import backup

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "dev-only-key")

APP_NAME = "Automated Backup System"
APP_TAGLINE = "Scheduled folder backups with history, download and restore"


@app.context_processor
def inject_globals() -> dict:
    """Make the app name and tagline available to every template."""
    return {"app_name": APP_NAME, "app_tagline": APP_TAGLINE}


@app.route("/")
def index() -> str:
    """Dashboard: stats, add-job form and the job/history tables.

    Due scheduled jobs are kicked off in a background thread first.
    """
    backup.run_due_jobs_async()
    return render_template("index.html", jobs=backup.list_jobs(),
                           stats=backup.job_stats())


@app.route("/add", methods=["POST"])
def add() -> str:
    """Add a backup job from the dashboard form, then go back."""
    raw_sources = request.form.get("sources", "")
    sources = [line.strip() for line in raw_sources.splitlines() if line.strip()]
    try:
        interval = int(request.form.get("interval", "0") or 0)
    except ValueError:
        flash("Interval must be a whole number of minutes.", "error")
        return redirect(url_for("index"))
    try:
        job = backup.add_job(request.form.get("name", ""), sources, interval)
    except backup.BackupError as exc:
        flash(str(exc), "error")
        return redirect(url_for("index"))
    flash(f"Added backup job [{job['id']}] {job['name']!r}.", "success")
    return redirect(url_for("index"))


@app.route("/run/<int:job_id>", methods=["POST"])
def run(job_id: int) -> str:
    """Run a backup now, then go back to the dashboard."""
    try:
        entry = backup.run_backup(job_id)
    except backup.BackupError as exc:
        flash(str(exc), "error")
        return redirect(url_for("index"))
    flash(f"Backup created: {entry['file']} ({entry['files']} files).", "success")
    return redirect(url_for("index"))


@app.route("/delete/<int:job_id>", methods=["POST"])
def delete(job_id: int) -> str:
    """Delete a backup job (its backup files are kept)."""
    try:
        job = backup.delete_job(job_id)
    except backup.BackupError as exc:
        flash(str(exc), "error")
        return redirect(url_for("index"))
    flash(f"Deleted backup job [{job['id']}] {job['name']!r} (backup files kept).",
          "success")
    return redirect(url_for("index"))


@app.route("/download/<filename>")
def download(filename: str):
    """Download one backup archive."""
    if os.path.basename(filename) != filename or ".." in filename:
        flash("Invalid backup filename.", "error")
        return redirect(url_for("index"))
    path = os.path.join(backup.BACKUP_DIR, filename)
    if not os.path.isfile(path):
        flash(f"No backup file {filename!r}.", "error")
        return redirect(url_for("index"))
    return send_from_directory(backup.BACKUP_DIR, filename, as_attachment=True)


@app.route("/restore", methods=["POST"])
def restore() -> str:
    """Restore a backup archive into a chosen folder."""
    filename = (request.form.get("file") or "").strip()
    dest = (request.form.get("dest") or "").strip()
    if not filename or not dest:
        flash("Choose a backup file and a destination folder.", "error")
        return redirect(url_for("index"))
    try:
        where = backup.restore_backup(filename, dest)
    except backup.BackupError as exc:
        flash(str(exc), "error")
        return redirect(url_for("index"))
    flash(f"Restored {filename!r} into {where}.", "success")
    return redirect(url_for("index"))


@app.route("/check-due", methods=["POST"])
def check_due() -> str:
    """Run all due scheduled backups now."""
    entries = backup.run_due_jobs()
    if not entries:
        flash("No scheduled backups are due.", "success")
    else:
        flash(f"Ran {len(entries)} due backup(s).", "success")
    return redirect(url_for("index"))


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="127.0.0.1", port=port)

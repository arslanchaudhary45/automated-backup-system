# Automated Backup System

Schedule backups of selected folders and maintain backup history.
Backups are `.zip` archives stored in `backups/` next to the code;
job definitions and history live in `jobs.json`.

## How scheduling works

This is a local tool with **no system cron**. A scheduled job runs
when its interval has elapsed *and* one of these happens:

- the web dashboard is opened (due jobs are checked on every page
  load and run in a background thread),
- you press “Run due backups now” in the dashboard, or
- you run `python3 backup.py check-due` (e.g. from your own cron).

A job with interval 0 is manual-only. The newest 10 backups per job
are kept; older ones are pruned automatically.

## Setup

```bash
cd automated-backup-system
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Web app

```bash
pip install -r requirements.txt
python app.py
```

Then open http://127.0.0.1:5000 in your browser. The web app covers
everything the CLI does: add jobs (sources + interval), run a backup
now, download any backup archive, restore a backup into a folder,
delete jobs (backup files are kept), and run due scheduled backups.
Set the `PORT` environment variable to run on a different port.

## Tests

```bash
pip install -r requirements-dev.txt
pytest
```

The tests in `tests/` cover the service layer in `backup.py`: job
validation, zip creation, pruning, due-job logic, restore round-trips,
path-traversal rejection and corrupt data files.

## Architecture

- `backup.py` — the service layer: jobs, zip creation, scheduling
  rules, pruning and restore (typed functions, `BackupError` on bad
  input). The `cmd_*` functions at the bottom are thin command-line
  wrappers.
- `app.py` — the Flask web UI: thin routes that validate HTTP input
  and call the service. No backup rules live in the routes.
- `templates/` + `static/` — the web pages and the shared design
  system (same layout, colors and components as the other projects).
- `jobs.json` — job definitions and history (created on first use).
- `backups/` — the `.zip` backup archives.

## Command line

```bash
cd automated-backup-system
python3 backup.py --help
```

## Commands

### Add a backup job

```bash
python3 backup.py add-job "Project docs" --source ~/documents --source ~/photos --interval 1440
python3 backup.py add-job "Manual copy" --source ~/notes        # manual only
```

### List jobs

```bash
python3 backup.py list
```

### Run a backup now

```bash
python3 backup.py run 1
```

### Show a job's backup history

```bash
python3 backup.py history 1
```

### Run all due scheduled backups

```bash
python3 backup.py check-due
```

### Restore a backup

```bash
python3 backup.py restore my-job-20261127-120000.zip /tmp/restored
```

### Delete a job

```bash
python3 backup.py delete 1        # backup files are kept
```

## Data

Jobs and history are saved in `jobs.json`; archives are saved in
`backups/` in this folder. Each archive is named
`<job-name>-<YYYYMMDD-HHMMSSffffff>.zip` (microseconds keep rapid
backups unique).

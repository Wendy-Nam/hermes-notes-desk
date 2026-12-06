#!/usr/bin/env python3
"""Install under the job's filename in the Hermes profile's scripts directory."""
import os
import runpy
import sys
from pathlib import Path


def main():
    job = Path(__file__).name
    if job not in {"plaud_sync.py", "google_meet_sync.py"}:
        raise SystemExit("Install this launcher as plaud_sync.py or google_meet_sync.py in the Hermes scripts directory.")
    profile = Path(os.environ.get("HERMES_HOME") or Path(__file__).resolve().parent.parent)
    data = Path(os.environ.setdefault("NOTES_DESK_DATA_DIR", str(profile)))
    app = Path(os.environ.setdefault("NOTES_DESK_APP_DIR", str(data / "apps" / "notes-desk")))
    entry = app / "scripts" / job
    if not entry.is_file() or entry.resolve() == Path(__file__).resolve():
        raise SystemExit(f"Notes Desk job not installed at {entry}")
    sys.path.insert(0, str(app))
    runpy.run_path(str(entry), run_name="__main__")


if __name__ == "__main__":
    main()

"""Vault folder lookup through the vault's own route table.

A reorganized vault lists its folders in 99_System/vault-routes.json, for example
{"routes": {"notes_desk.plaud_inbox": "90_Sources/Recordings/PLAUD"}}. Paths are
relative to the vault root. A missing table, key or unsafe value falls back to the
default, so vaults without a table keep the classic layout.

CLI (used by the installers): python3 vault_routes.py VAULT_ROOT KEY DEFAULT
"""
from __future__ import annotations

import json
import sys
from pathlib import Path, PurePosixPath

ROUTES_FILE = "99_System/vault-routes.json"

PLAUD_INBOX = ("notes_desk.plaud_inbox", "02_work/plaud-inbox")
PLAUD_AUDIO = ("notes_desk.plaud_audio", "04_assets/plaud-audio")
STUDY_LIBRARY = ("notes_desk.study_library", "02_work/study-library")


def route(vault: str | Path, key: str, default: str) -> Path:
    vault = Path(vault)
    try:
        value = json.loads((vault / ROUTES_FILE).read_text(encoding="utf-8"))["routes"][key]
    except (OSError, ValueError, KeyError, TypeError):
        value = None
    rel = PurePosixPath(value) if isinstance(value, str) and value.strip() else None
    if rel is None or rel.is_absolute() or ".." in rel.parts or "\\" in value or "\0" in value:
        rel = PurePosixPath(default)
    return vault.joinpath(*rel.parts)


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit("usage: vault_routes.py VAULT_ROOT KEY DEFAULT")
    print(route(*sys.argv[1:]))

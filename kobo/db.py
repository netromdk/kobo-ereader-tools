import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

from .constants import KOBO_TIME_FORMAT, ENV_VAR, DB_NAME, KOBO_DIR, TESTED_DB_VERSION


def now_kobo():
  return datetime.now(timezone.utc).strftime(KOBO_TIME_FORMAT)


def connect_db(db_path, read_only=True):
  uri = Path(db_path).resolve().as_uri()
  mode = "ro" if read_only else "rw"
  conn = sqlite3.connect(f"{uri}?mode={mode}", uri=True)
  conn.row_factory = sqlite3.Row
  return conn


def is_kobo_db(path):
  try:
    conn = connect_db(path)
    cur = conn.cursor()
    cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
    tables = {row[0] for row in cur.fetchall()}
    conn.close()
    required = {"Shelf", "ShelfContent", "content"}
    return required.issubset(tables)
  except sqlite3.Error:
    return False


def warn_if_untested_db(db_path):
  version = None
  try:
    conn = connect_db(db_path)
    row = conn.execute("SELECT version FROM DbVersion LIMIT 1").fetchone()
    conn.close()
    if row is not None:
      version = int(row[0])
  except (sqlite3.Error, OSError, TypeError, ValueError):
    version = None

  if version is None:
    print(
      "WARNING: could not determine Kobo DB version. Results may be unreliable.",
      file=sys.stderr,
    )
    return
  if version > TESTED_DB_VERSION:
    print(
      "WARNING: Kobo DB version "
      f"{version} is newer than the tested version ({TESTED_DB_VERSION}). "
      "Results may be unreliable.",
      file=sys.stderr,
    )


def _candidates_from_dir(base):
  base_path = Path(base)
  return [
    base_path / DB_NAME,
    base_path / KOBO_DIR / DB_NAME,
  ]


def find_kobo_db(explicit=None, kobo_root=None):
  if explicit:
    p = Path(explicit).expanduser().resolve()
    if p.is_file() and is_kobo_db(p):
      return p
    raise SystemExit(f"Not a valid Kobo database: {p}")

  env = os.environ.get(ENV_VAR)
  if env:
    p = Path(env).expanduser().resolve()
    if p.is_file() and is_kobo_db(p):
      return p
    raise SystemExit(f"{ENV_VAR} is set but is not a valid Kobo database: {p}")

  start = Path(kobo_root).expanduser().resolve() if kobo_root else Path.cwd().resolve()

  for base in [start, *start.parents]:
    for p in _candidates_from_dir(base):
      if p.is_file() and is_kobo_db(p):
        return p

  for base in [start]:
    try:
      for child in base.iterdir():
        if not child.is_dir():
          continue
        p = child / KOBO_DIR / DB_NAME
        if p.is_file() and is_kobo_db(p):
          return p
    except PermissionError:
      pass

  raise SystemExit(
    f"Could not find {DB_NAME} starting from {start}.\n"
    f"Use `--db PATH` or set {ENV_VAR}."
  )


def is_shelf_deleted(row):
  if row is None:
    return True
  v = row["_IsDeleted"]
  if isinstance(v, bool):
    return v
  if isinstance(v, int):
    return v != 0
  if isinstance(v, str):
    s = v.strip().lower()
    if s in ("true", "1", "yes"):
      return True
    if s in ("false", "0", "no", ""):
      return False
    return False
  return False


def sql_not_deleted(column="_IsDeleted"):
  if column not in {"_IsDeleted", "sc._IsDeleted"}:
    raise ValueError(f"unsupported column: {column}")
  return f"({column} IS NULL OR {column} IN (0,'0','false',''))"

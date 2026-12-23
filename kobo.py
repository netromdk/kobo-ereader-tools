#!/usr/bin/env python3
import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path


DB_NAME = "KoboReader.sqlite"
KOBO_DIR = ".kobo"
ENV_VAR = "KOBO_DB"
ONBOARD_PREFIX = "file:///mnt/onboard/"
CALIBRE_METADATA = "metadata.calibre"
EBOOK_SUFFIXES = (".epub", ".pdf", ".mobi", ".cbz", ".cbr")
KOBO_TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
BACKUP_TIME_FORMAT = "%Y%m%d_%H%M%S"
BACKUP_TIME_RE = r"\d{4}\d{2}\d{2}_\d{2}\d{2}\d{2}"
BACKUP_SUFFIX = ".bak"
TESTED_DB_VERSION = 176  # Via "version.DbVersion".


def now_kobo():
  return datetime.now(timezone.utc).strftime(KOBO_TIME_FORMAT)


def backup_path(db_path):
  stamp = datetime.now().strftime(BACKUP_TIME_FORMAT)
  base = Path(f"{db_path}.{stamp}{BACKUP_SUFFIX}")
  path = base
  n = 1
  while path.exists():
    path = Path(f"{base}.{n}")
    n += 1
  return str(path)


def list_backups(db_path):
  # List the timestamped .bak files with potential nonduplications and the end, like ".3".
  pattern = re.compile(
    r"^" + re.escape(str(db_path)) + r"\.(" + BACKUP_TIME_RE + r")"
    + re.escape(BACKUP_SUFFIX) + r"(?:\.(\d+))?$"
  )
  found = []
  for entry in Path(db_path).parent.iterdir():
    m = pattern.fullmatch(str(entry))
    if not m or not entry.is_file():
      continue
    try:
      created = datetime.strptime(m.group(1), BACKUP_TIME_FORMAT)
    except ValueError:
      continue
    collision = int(m.group(2) or 0)
    found.append(((created, collision), created, entry))
  found.sort(key=lambda item: item[0], reverse=True)
  return [(created, entry) for _, created, entry in found]


def format_size(size):
  value = float(size)
  for unit in ("B", "KiB", "MiB"):
    if value < 1024:
      return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
    value /= 1024
  return f"{value:.1f} GiB"


def format_age(created):
  seconds = max(0, int((datetime.now() - created).total_seconds()))
  if seconds < 60:
    return f"{seconds}s ago"
  minutes = seconds // 60
  if minutes < 60:
    return f"{minutes}m ago"
  hours = minutes // 60
  if hours < 24:
    return f"{hours}h ago"
  days = hours // 24
  rem_hours = hours % 24
  if rem_hours:
    return f"{days}d {rem_hours}h ago"
  return f"{days}d ago"


def positive_int(value):
  try:
    n = int(value)
  except ValueError as exc:
    raise argparse.ArgumentTypeError("expected an integer >= 1") from exc
  if n < 1:
    raise argparse.ArgumentTypeError("expected an integer >= 1")
  return n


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


def get_non_deleted_shelves(cur):
  cur.execute("SELECT Name, Id, _IsDeleted FROM Shelf")
  rows = cur.fetchall()
  result = []
  for s in rows:
    if is_shelf_deleted(s):
      continue
    result.append(s)
  return result


def shelf_exists(cur, name):
  cur.execute(
    f"""
    SELECT 1 FROM Shelf
    WHERE Name = ? AND {sql_not_deleted()}
    """,  # nosec B608
    (name,),
  )
  return cur.fetchone() is not None


def create_shelf(cur, name, now):
  # If shelf exists and is soft-deleted then set not deleted instead of adding a row.
  cur.execute("SELECT Id, _IsDeleted FROM Shelf WHERE Name = ?", (name,))
  row = cur.fetchone()
  if row:
    if is_shelf_deleted(row):
      undelete_shelf(cur, name, now)
    return
  cur.execute(
    """
    INSERT INTO Shelf (CreationDate, Id, InternalName, LastModified, Name, Type, _IsDeleted,
                       _IsVisible, _IsSynced)
    VALUES (?, ?, ?, ?, ?, '', 'false', 'true', 'false')
    """,
    (now, name, name, now, name),
  )


def delete_shelf_soft(cur, name, now):
  cur.execute(
    """
    UPDATE Shelf SET _IsDeleted = 'true', LastModified = ?, _IsSynced = 'false'
    WHERE Name = ?
    """,
    (now, name),
  )
  cur.execute(
    """
    UPDATE ShelfContent SET _IsDeleted = 'true', DateModified = ?, _IsSynced = 'false'
    WHERE ShelfName = ?
    """,
    (now, name),
  )


def undelete_shelf(cur, name, now):
  cur.execute(
    """
    UPDATE Shelf SET _IsDeleted = 'false', LastModified = ?, _IsSynced = 'false'
    WHERE Name = ?
    """,
    (now, name),
  )
  cur.execute(
    """
    UPDATE ShelfContent SET _IsDeleted = 'false', DateModified = ?, _IsSynced = 'false'
    WHERE ShelfName = ?
    """,
    (now, name),
  )

def membership_exists(cur, shelf_name, cid):
  cur.execute(
    f"""
    SELECT 1 FROM ShelfContent
    WHERE ShelfName = ? AND ContentId = ? AND {sql_not_deleted()}
    """,  # nosec B608
    (shelf_name, cid),
  )
  return cur.fetchone() is not None


def add_to_shelf(cur, shelf_name, cid, now):
  cur.execute(
    """
    INSERT OR REPLACE INTO ShelfContent
      (ShelfName, ContentId, DateModified, _IsDeleted, _IsSynced)
    VALUES (?, ?, ?, 'false', 'false')
    """,
    (shelf_name, cid, now),
  )
  cur.execute("UPDATE Shelf SET LastModified = ? WHERE Name = ?", (now, shelf_name))


def get_mount_root(db_path):
  p = Path(db_path).resolve()
  if p.name == DB_NAME and p.parent.name == KOBO_DIR:
    return p.parent.parent
  return p.parent


def uri_to_local_path(content_id, mount_root):
  if content_id and content_id.startswith(ONBOARD_PREFIX):
    rel = content_id[len(ONBOARD_PREFIX):]
    if rel.startswith("/"):
      rel = rel[1:]
    return Path(mount_root) / rel
  return None


def find_metadata_calibre(mount_root):
  p = Path(mount_root) / CALIBRE_METADATA
  if p.is_file():
    return p
  return None


def load_metadata_calibre(path):
  with open(path, "r", encoding="utf-8") as f:
    data = json.load(f)
  return data


def find_file_on_mount(mount_root, lpath):
  if not lpath:
    return None
  p1 = Path(mount_root) / lpath
  if p1.is_file():
    return p1
  base = os.path.basename(lpath)
  p2 = Path(mount_root) / base
  if p2.is_file():
    return p2
  for root, _, files in os.walk(mount_root):
    if base in files:
      return Path(root) / base
  return None


def file_to_content_id(local_path, mount_root):
  try:
    rel = local_path.resolve().relative_to(mount_root.resolve())
  except Exception:
    return None
  rel_str = str(rel).replace("\\", "/")
  return ONBOARD_PREFIX + rel_str


def get_all_content_ids(db_path):
  conn = connect_db(db_path)
  cur = conn.cursor()
  cur.execute("SELECT ContentID FROM content")
  ids = set()
  for (cid,) in cur.fetchall():
    if not cid:
      continue
    ids.add(cid)
    base = cid.split("#", 1)[0].split("!", 1)[0]
    ids.add(base)
    if base.startswith("file://"):
      ids.add(base[len("file://"):])
  conn.close()
  return ids


def find_unindexed_ebooks(mount_root, known_ids):
  found = []
  root = Path(mount_root).resolve()
  for current, dirs, files in os.walk(root):
    dirs[:] = [d for d in dirs if d != KOBO_DIR and not d.startswith(".")]
    for name in files:
      if name.startswith("."):
        continue
      if not any(name.lower().endswith(suffix) for suffix in EBOOK_SUFFIXES):
        continue
      path = Path(current) / name
      cid = file_to_content_id(path, root)
      if cid and cid not in known_ids:
        found.append(path)
  return sorted(found)


def resolve_metadata_path(arg, mount_root):
  if arg:
    p = Path(arg).expanduser().resolve()
    if p.is_file():
      return p
    found = find_metadata_calibre(p)
    if found:
      return found
    raise SystemExit(f"{CALIBRE_METADATA} not found under {p}")
  found = find_metadata_calibre(mount_root)
  if not found:
    raise SystemExit(f"{CALIBRE_METADATA} not found under {mount_root}")
  return found


def series_number_text(value):
  if value is None or value == "":
    return None
  if isinstance(value, float) and value.is_integer():
    return str(int(value))
  text = str(value)
  if text.endswith(".0"):
    return text[:-2]
  return text


def series_number_float(value):
  if value is None or value == "":
    return None
  try:
    return float(value)
  except (TypeError, ValueError):
    return None


def content_id_path(cid):
  if cid and cid.startswith("file://"):
    return cid[len("file://"):]
  return cid


def load_content_rows_by_path(cur):
  cur.execute(
    """
    SELECT ContentID, Series, SeriesNumber, SeriesNumberFloat, SeriesID
    FROM content
    """
  )
  rows = {}
  for row in cur.fetchall():
    rows.setdefault(content_id_path(row["ContentID"]), []).append(row)
  return rows


def book_name_key(name):
  if not name:
    return ""
  key = str(name).replace("\\", "/").lower()
  if key.endswith(".kepub.epub"):
    key = key[:-len(".kepub.epub")] + ".epub"
  return os.path.basename(key)


def build_metadata_index(books):
  index = {}
  ambiguous = set()
  for book in books:
    key = book_name_key(book.get("lpath"))
    if not key:
      continue
    if key in index:
      ambiguous.add(key)
    else:
      index[key] = book
  return index, sorted(ambiguous)


def mime_type_for_book(path, book):
  if book and book.get("mime"):
    return book["mime"]
  suffixes = {
    ".epub": "application/x-kobo-epub+zip",
    ".pdf": "application/pdf",
    ".mobi": "application/x-mobipocket-ebook",
    ".cbz": "application/vnd.comicbook+zip",
    ".cbr": "application/vnd.comicbook-rar",
  }
  return suffixes.get(path.suffix.lower(), "application/octet-stream")


def plan_create_missing(db_path, mount_root, index, ambiguous):
  known_ids = get_all_content_ids(db_path)
  inserts = {}
  ambiguous_found = []
  for path in find_unindexed_ebooks(mount_root, known_ids):
    key = book_name_key(path.name)
    if key in ambiguous:
      ambiguous_found.append((path.name, key))
      continue
    book = index.get(key)
    if not book or not book.get("series"):
      continue
    cid = file_to_content_id(path, mount_root)
    if not cid or cid in inserts:
      continue
    created = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    title = book.get("title") or path.stem
    authors = book.get("authors") or []
    inserts[cid] = {
      "content_id": cid,
      "key": key,
      "values": {
        "MimeType": mime_type_for_book(path, book),
        "Title": title,
        "Attribution": ", ".join(authors),
        "DateCreated": created,
        "Series": book["series"],
        "SeriesID": book["series"],
        "SeriesNumber": series_number_text(book.get("series_index")),
        "SeriesNumberFloat": series_number_float(book.get("series_index")),
        "___FileSize": path.stat().st_size,
      },
    }
  return {"inserts": list(inserts.values()), "ambiguous": ambiguous_found}


def insert_content_rows(cur, inserts):
  for item in inserts:
    v = item["values"]
    cur.execute(
      """
      INSERT INTO content
        (ContentID, ContentType, MimeType, Title, Attribution, DateCreated,
         ___UserID, FavouritesIndex, IsDownloaded, InWishlist, IsSocialEnabled,
         EpubType, ReadStateSynced, IsInternetArchive, DateAdded, Series,
         SeriesID, SeriesNumber, SeriesNumberFloat, ___FileSize, ___PercentRead,
         ReadStatus, Accessibility)
      VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
      """,
      (
        item["content_id"], "6", v["MimeType"], v["Title"], v["Attribution"],
        v["DateCreated"], "kepub_user", -1, "true", "FALSE", "true", -1,
        "true", "false", v["DateCreated"], v["Series"], v["SeriesID"],
        v["SeriesNumber"], v["SeriesNumberFloat"], v["___FileSize"], 0, 0, -1,
      ),
    )


def plan_series_sync(db_path, mount_root, books, create_missing=False, inserts=None,
                     ambiguous=None):
  conn = connect_db(db_path)
  cur = conn.cursor()
  rows_by_path = load_content_rows_by_path(cur)
  inserts = inserts or []
  inserted_cids = {item["content_id"] for item in inserts}
  matched_keys = {book_name_key(path) for path in rows_by_path} | {
    item["key"] for item in inserts
  }
  ambiguous = set(ambiguous or [])
  ambiguous_seen = set()
  updates = {}
  missing_file = []
  missing_db = []
  ambiguous_found = []
  unchanged = 0

  for book in books:
    series = book.get("series")
    if not series:
      continue
    lpath = book.get("lpath")
    key = book_name_key(lpath)
    if key in ambiguous:
      if key not in ambiguous_seen:
        ambiguous_found.append((os.path.basename(str(lpath)) or str(lpath), key))
        ambiguous_seen.add(key)
      continue
    local = find_file_on_mount(mount_root, lpath)
    cid = file_to_content_id(local, mount_root) if local else None
    if not cid:
      if not create_missing or key not in matched_keys:
        missing_file.append((book.get("title"), lpath))
      continue
    rows = rows_by_path.get(content_id_path(cid), [])
    if not rows:
      if not create_missing or cid not in inserted_cids:
        missing_db.append((book.get("title"), cid))
      continue
    new_values = {
      "Series": series,
      "SeriesID": series,
      "SeriesNumber": series_number_text(book.get("series_index")),
      "SeriesNumberFloat": series_number_float(book.get("series_index")),
    }
    for row in rows:
      old_values = {
        "Series": row["Series"],
        "SeriesID": row["SeriesID"],
        "SeriesNumber": row["SeriesNumber"],
        "SeriesNumberFloat": row["SeriesNumberFloat"],
      }
      if old_values == new_values:
        unchanged += 1
        continue
      updates[row["ContentID"]] = {
        "content_id": row["ContentID"],
        "old": old_values,
        "new": new_values,
      }

  conn.close()
  return {
    "updates": list(updates.values()),
    "missing_file": missing_file,
    "missing_db": missing_db,
    "ambiguous": ambiguous_found,
    "unchanged": unchanged,
  }


def apply_series_sync(plan, db_path, dry_run_flag, yes):
  for title, lpath in plan["missing_file"]:
    print(f"File not found (skipped): {title} ({lpath})")
  for title, cid in plan["missing_db"]:
    print(f"DB row not found (skipped): {title} ({cid})")
  for name, key in plan["ambiguous"]:
    print(f"Ambiguous match (skipped): {name} ({key})")

  has_changes = bool(plan["updates"] or plan["inserts"])

  if dry_run_flag or not yes:
    for insert in plan["inserts"]:
      series = insert["values"]["Series"]
      print(f"Would insert {insert['content_id']} with Series={series!r}")
    for update in plan["updates"]:
      print(f"Would update {update['content_id']}: {update['old']} -> {update['new']}")
    if not has_changes:
      print("No changes needed")
    else:
      print("Dry run complete. Use --yes to apply series updates.")
    return 0

  if not has_changes:
    print("No changes needed")
    return 0

  backup = backup_path(db_path)
  shutil.copy2(db_path, backup)
  print(f"Backed up to {backup}")

  conn = connect_db(db_path, read_only=False)
  cur = conn.cursor()
  insert_content_rows(cur, plan["inserts"])
  for insert in plan["inserts"]:
    print(f"Inserted {insert['content_id']}")
  for update in plan["updates"]:
    new = update["new"]
    cur.execute(
      """
      UPDATE content
      SET Series = ?, SeriesID = ?, SeriesNumber = ?, SeriesNumberFloat = ?
      WHERE ContentID = ?
      """,
      (
        new["Series"],
        new["SeriesID"],
        new["SeriesNumber"],
        new["SeriesNumberFloat"],
        update["content_id"],
      ),
    )
    print(f"Updated {update['content_id']}")
  conn.commit()
  conn.close()
  print(
    f"Done. Inserted {len(plan['inserts'])} row(s), "
    f"updated {len(plan['updates'])} content row(s)."
  )
  return 0


def cmd_series_sync(args):
  db_path = args.db_path
  mount_root = get_mount_root(db_path)
  metadata_path = resolve_metadata_path(getattr(args, "calibre", None), mount_root)
  if getattr(args, "show_metadata", True):
    print(f"Using {CALIBRE_METADATA}: {metadata_path}")
  books = load_metadata_calibre(metadata_path)
  inserts = []
  skipped_ambiguous = []
  create_missing = getattr(args, "create_missing", False)
  index, metadata_ambiguous = build_metadata_index(books)
  if create_missing:
    extra = plan_create_missing(db_path, mount_root, index, metadata_ambiguous)
    inserts = extra["inserts"]
    skipped_ambiguous = extra["ambiguous"]
  plan = plan_series_sync(
    db_path, mount_root, books, create_missing, inserts, metadata_ambiguous
  )
  plan["inserts"] = inserts
  seen = {item[1] for item in plan.get("ambiguous", [])}
  for item in skipped_ambiguous:
    if item[1] not in seen:
      plan.setdefault("ambiguous", []).append(item)
      seen.add(item[1])
  print(f"Planned updates: {len(plan['updates'])}")
  print(f"Planned inserts: {len(plan['inserts'])}")
  print(f"Skipped {plan['unchanged']} unchanged row(s)")
  return apply_series_sync(
    plan, db_path, getattr(args, "dry_run", False), getattr(args, "yes", False)
  )


def get_book_info(cur, cid):
  if not cid:
    return None, None
  cur.execute(
    """
    SELECT BookTitle, Attribution
    FROM content
    WHERE ContentID = ?
    ORDER BY CASE WHEN ContentID LIKE '%#%' OR ContentID LIKE '%!%' THEN 1 ELSE 0 END
    LIMIT 1
    """,
    (cid,),
  )
  row = cur.fetchone()
  if row and row["BookTitle"]:
    return row["BookTitle"], row["Attribution"]
  for sep in ["#", "!"]:
    cur.execute(
      """
      SELECT BookTitle, Attribution
      FROM content
      WHERE ContentID LIKE ?
      ORDER BY LENGTH(ContentID)
      LIMIT 1
      """,
      (cid + sep + "%",),
    )
    row = cur.fetchone()
    if row and row["BookTitle"]:
      return row["BookTitle"], row["Attribution"]
  no_scheme = cid
  if no_scheme.startswith("file://"):
    no_scheme = no_scheme[7:]
  if no_scheme and no_scheme != cid:
    cur.execute(
      """
      SELECT BookTitle, Attribution
      FROM content
      WHERE ContentID = ? OR ContentID LIKE ? OR ContentID LIKE ?
      ORDER BY CASE WHEN ContentID LIKE '%#%' OR ContentID LIKE '%!%' THEN 1 ELSE 0 END
      LIMIT 1
      """,
      (no_scheme, no_scheme + "#%", no_scheme + "!%"),
    )
    row = cur.fetchone()
    if row and row["BookTitle"]:
      return row["BookTitle"], row["Attribution"]
  base = os.path.basename(cid)
  if base:
    cur.execute(
      """
      SELECT BookTitle, Attribution
      FROM content
      WHERE ContentID LIKE ?
      LIMIT 1
      """,
      ("%" + base + "%",),
    )
    row = cur.fetchone()
    if row and row["BookTitle"]:
      return row["BookTitle"], row["Attribution"]
  return None, None


def cmd_collections_list(args):
  db_path = args.db_path
  mount_root = get_mount_root(db_path)
  conn = connect_db(db_path)
  cur = conn.cursor()
  filter_name = getattr(args, "name", None)
  if filter_name:
    cur.execute(
      """
      SELECT Name, Id, CreationDate, LastModified, _IsDeleted, _IsVisible, _IsSynced
      FROM Shelf
      WHERE Name = ?
      ORDER BY Name
      """,
      (filter_name,),
    )
    shelves = cur.fetchall()
  else:
    cur.execute(
      """
      SELECT Name, Id, CreationDate, LastModified, _IsDeleted, _IsVisible, _IsSynced
      FROM Shelf
      ORDER BY Name
      """
    )
    shelves = cur.fetchall()
  for s in shelves:
    deleted = is_shelf_deleted(s)
    if deleted and filter_name is None:
      continue
    if filter_name and deleted:
      continue
    cur.execute(
      f"""
      SELECT sc.ContentId, sc.DateModified
      FROM ShelfContent sc
      WHERE sc.ShelfName = ?
        AND {sql_not_deleted("sc._IsDeleted")}
      """,  # nosec B608
      (s["Name"],),
    )
    items = cur.fetchall()
    print(f"Collection: {s['Name']}")
    print(
      f"  Id: {s['Id']} | Created: {s['CreationDate']} | Modified: {s['LastModified']}"
    )
    print(
      f"  Visible: {s['_IsVisible']} | Synced: {s['_IsSynced']} | Books: {len(items)}"
    )
    if not items:
      print("  (no books)")
      print()
      continue
    for it in items:
      cid = it["ContentId"]
      title, author = get_book_info(cur, cid)
      if not title:
        title = "(unknown)"
      if not author:
        author = ""
      local = uri_to_local_path(cid, mount_root)
      if not local:
        if cid and cid.startswith("/"):
          local = Path(mount_root) / cid.lstrip("/")
      exists = local.exists() if local else False
      line = f"  - {title}"
      if author:
        line += f" by {author}"
      line += f" | {cid}"
      line += f" | on_disk={exists}"
      if local:
        line += f" ({local})"
      print(line)
    print()
  if filter_name and not shelves:
    print(f"Collection not found: {filter_name}")
  conn.close()
  return 0


def plan_tags_to_collections(db_path, mount_root, books, ignore):
  wanted_tags = set()
  for b in books:
    for t in (b.get("tags") or []):
      if t and t not in ignore:
        wanted_tags.add(t)
  conn = connect_db(db_path)
  cur = conn.cursor()
  shelves = get_non_deleted_shelves(cur)
  to_delete = []
  for s in shelves:
    name = s["Name"]
    if name not in wanted_tags:
      to_delete.append(name)
  to_create = set()
  to_add = []
  seen_add = set()
  for b in books:
    tags = [t for t in (b.get("tags") or []) if t and t not in ignore]
    if not tags:
      continue
    lpath = b.get("lpath")
    local = find_file_on_mount(mount_root, lpath)
    if not local:
      continue
    cid = file_to_content_id(local, mount_root)
    if not cid:
      continue
    for tag in tags:
      if not shelf_exists(cur, tag):
        to_create.add(tag)
      if not membership_exists(cur, tag, cid):
        key = (tag, cid)
        if key not in seen_add:
          to_add.append(key)
          seen_add.add(key)
  conn.close()
  return {
    "wanted_tags": wanted_tags,
    "to_delete": sorted(set(to_delete)),
    "to_create": sorted(list(to_create)),
    "to_add": to_add,
    "has_destructive": len(to_delete) > 0,
  }


def apply_tags_to_collections(plan, db_path, dry_run_flag):
  has_changes = bool(plan["to_delete"] or plan["to_create"] or plan["to_add"])
  if dry_run_flag:
    for name in plan["to_delete"]:
      print(f"Would remove collection: {name}")
    for tag in plan["to_create"]:
      print(f"Would create collection: {tag}")
    for tag, cid in plan["to_add"]:
      print(f"Would add {cid} to {tag}")
    if not has_changes:
      print("No changes needed")
    else:
      print("Dry run complete")
    return 0
  if not has_changes:
    print("No changes needed")
    return 0
  backup = backup_path(db_path)
  shutil.copy2(db_path, backup)
  print(f"Backed up to {backup}")
  conn = connect_db(db_path, read_only=False)
  cur = conn.cursor()
  now = now_kobo()
  for name in plan["to_delete"]:
    delete_shelf_soft(cur, name, now)
    print(f"Removed collection: {name}")
  for tag in plan["to_create"]:
    create_shelf(cur, tag, now)
    print(f"Created collection: {tag}")
  count_added = 0
  for tag, cid in plan["to_add"]:
    if not membership_exists(cur, tag, cid):
      add_to_shelf(cur, tag, cid, now)
      print(f"Added {cid} to {tag}")
      count_added += 1
  conn.commit()
  conn.close()
  print(f"Done. Added {count_added} memberships")
  return 0


def cmd_tags_to_collections(args):
  db_path = args.db_path
  mount_root = get_mount_root(db_path)
  meta_path = resolve_metadata_path(getattr(args, "calibre", None), mount_root)
  if getattr(args, "show_metadata", True):
    print(f"Using {CALIBRE_METADATA}: {meta_path}")
  books = load_metadata_calibre(meta_path)
  ignore = set()
  if getattr(args, "ignore_tags", None):
    for t in args.ignore_tags.split(","):
      t = t.strip()
      if t:
        ignore.add(t)
  dry_run_flag = getattr(args, "dry_run", False) or not getattr(args, "yes", False)
  plan = plan_tags_to_collections(db_path, mount_root, books, ignore)
  return apply_tags_to_collections(plan, db_path, dry_run_flag)


def cmd_update(args):
  meta = resolve_metadata_path(getattr(args, "calibre", None), get_mount_root(args.db_path))
  print(f"Using {CALIBRE_METADATA}: {meta}")
  steps = (
    ("series-sync", cmd_series_sync, str(meta)),
    ("tags-to-collections", cmd_tags_to_collections, str(meta)),
  )
  for name, func, calibre in steps:
    print(f"=== {name} ===")
    step = argparse.Namespace(**vars(args))
    step.calibre = calibre
    step.show_metadata = False
    rc = func(step)
    if rc:
      return rc
  return 0


def cmd_backups(args):
  db_path = args.db_path
  backups = list_backups(db_path)
  keep = getattr(args, "keep", None)
  prune = getattr(args, "prune", None)
  print(f"Backups: {len(backups)}")
  for created, entry in backups:
    age = format_age(created)
    size = format_size(entry.stat().st_size)
    print(f"  {entry} | {size} | {age}")
  if keep is None and prune is None and not getattr(args, "prune_all", False):
    return 0
  if getattr(args, "prune_all", False):
    to_remove = list(backups)
  elif keep is not None:
    to_remove = backups[keep:]
  else:
    to_remove = backups[-prune:] if prune else []
  if not to_remove:
    print("No backups to prune")
    return 0
  if getattr(args, "dry_run", False) or not getattr(args, "yes", False):
    for _, entry in to_remove:
      print(f"Would remove backup: {entry}")
    print("Dry run complete. Use --yes to prune backups.")
    return 0
  for _, entry in to_remove:
    print(f"Will remove backup: {entry}")
  try:
    answer = input(f"Remove {len(to_remove)} backup(s)? [yes/no]: ")
  except EOFError:
    answer = ""
  if answer.strip().lower() not in ("y", "yes"):
    print("Aborted.")
    return 1
  for _, entry in to_remove:
    entry.unlink()
    print(f"Removed backup: {entry}")
  print(f"Done. Removed {len(to_remove)} backup(s).")
  return 0


def build_parser():
  p = argparse.ArgumentParser(
    prog="kobo.py",
    description="Kobo database tool.",
  )
  p.add_argument("--db", help=f"Path to {DB_NAME}")
  p.add_argument("--kobo-root", help=f"Kobo mount root containing {KOBO_DIR}")
  sub = p.add_subparsers(dest="command")
  sp_col = sub.add_parser("collections", aliases=["c"], help="List/show collections")
  sp_col.add_argument("name", nargs="?")
  sp_col.set_defaults(func=cmd_collections_list)
  sp_tags = sub.add_parser("tags-to-collections", aliases=["t2c"],
                           help="Turn Calibre tags into Kobo collections")
  sp_tags.add_argument("--calibre", help="Path to mounted Kobo root or Calibre library")
  sp_tags.add_argument("--dry-run", action="store_true", help="Show changes without applying")
  sp_tags.add_argument("--yes", action="store_true", help="Apply changes")
  sp_tags.add_argument("--ignore-tags", help="Comma separated tags to ignore")
  sp_tags.set_defaults(func=cmd_tags_to_collections)
  sp_series = sub.add_parser(
    "series-sync", aliases=["ss"],
    help="Sync series metadata from Calibre into the Kobo database"
  )
  sp_series.add_argument("--calibre", help="Path to Calibre library or metadata.calibre")
  sp_series.add_argument("--dry-run", action="store_true", help="Show changes without applying")
  sp_series.add_argument("--yes", action="store_true", help="Apply series updates")
  sp_series.add_argument(
    "--create-missing", "--create", "-m", action="store_true", dest="create_missing",
    help="Insert DB rows for new books that have series metadata",
  )
  sp_series.set_defaults(func=cmd_series_sync)
  sp_update = sub.add_parser(
    "update", aliases=["up"], help="Run series-sync then tags-to-collections"
  )
  sp_update.add_argument(
    "--calibre", help="Path to Calibre library, mount root, or metadata.calibre"
  )
  sp_update.add_argument("--dry-run", action="store_true", help="Show changes without applying")
  sp_update.add_argument("--yes", action="store_true", help="Apply changes")
  sp_update.add_argument(
    "--create-missing", "--create", "-m", action="store_true", dest="create_missing",
    help="Insert DB rows for new books with series metadata",
  )
  sp_update.add_argument("--ignore-tags", help="Comma separated tags to ignore")
  sp_update.set_defaults(func=cmd_update)
  sp_backups = sub.add_parser(
    "backups", aliases=["b"], help="List or prune timestamped SQLite backups"
  )
  selection = sp_backups.add_mutually_exclusive_group()
  selection.add_argument(
    "--keep", type=positive_int, metavar="N",
    help="Keep only the N newest backups (dry-run unless --yes)",
  )
  selection.add_argument(
    "--prune", type=positive_int, metavar="N",
    help="Remove the N oldest backups (dry-run unless --yes)",
  )
  selection.add_argument(
    "--prune-all", action="store_true",
    help="Remove all matching backups (dry-run unless --yes)",
  )
  sp_backups.add_argument("--dry-run", action="store_true", help="Show changes without applying")
  sp_backups.add_argument(
    "--yes", action="store_true", help="Delete pruned backups after yes/no confirmation"
  )
  sp_backups.set_defaults(func=cmd_backups)
  return p


def main(argv=None):
  parser = build_parser()
  args = parser.parse_args(argv)
  db_path = find_kobo_db(explicit=args.db, kobo_root=args.kobo_root)
  args.db_path = db_path
  warn_if_untested_db(db_path)
  print(f"Using SQLite: {db_path}")
  if hasattr(args, "func"):
    return args.func(args)
  return 0


if __name__ == "__main__":
  sys.exit(main())

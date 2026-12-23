import os
import shutil
from datetime import datetime

from .backups import backup_path
from .calibre import book_name_key, mime_type_for_book, series_number_float, series_number_text
from .db import connect_db
from .paths import content_id_path, file_to_content_id, find_file_on_mount, find_unindexed_ebooks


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

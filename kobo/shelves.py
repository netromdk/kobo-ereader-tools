import os
from pathlib import Path

from .db import connect_db, is_shelf_deleted, sql_not_deleted
from .paths import find_file_on_mount, file_to_content_id, uri_to_local_path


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


def list_collections(db_path, mount_root, name=None):
  conn = connect_db(db_path)
  cur = conn.cursor()
  filter_name = name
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
  import shutil
  from .backups import backup_path
  from .db import now_kobo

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

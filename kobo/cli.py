import argparse
from pathlib import Path

from .backups import list_backups
from .calibre import build_metadata_index, load_metadata_calibre, resolve_metadata_path
from .constants import CALIBRE_METADATA, DB_NAME, KOBO_DIR
from .db import connect_db, find_kobo_db, is_shelf_deleted, sql_not_deleted, warn_if_untested_db
from .paths import get_mount_root, uri_to_local_path
from .series import apply_series_sync, plan_create_missing, plan_series_sync
from .shelves import get_book_info, plan_tags_to_collections, apply_tags_to_collections
from .utils import format_age, format_size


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


def positive_int(value):
  try:
    n = int(value)
  except ValueError as exc:
    raise argparse.ArgumentTypeError("expected an integer >= 1") from exc
  if n < 1:
    raise argparse.ArgumentTypeError("expected an integer >= 1")
  return n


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

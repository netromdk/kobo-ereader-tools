import os
from pathlib import Path

from .constants import DB_NAME, KOBO_DIR, CALIBRE_METADATA, ONBOARD_PREFIX, EBOOK_SUFFIXES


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


def content_id_path(cid):
  if cid and cid.startswith("file://"):
    return cid[len("file://"):]
  return cid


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

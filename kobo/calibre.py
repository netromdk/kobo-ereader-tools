import json
import os
from pathlib import Path

from .constants import CALIBRE_METADATA
from .paths import find_metadata_calibre


def load_metadata_calibre(path):
  with open(path, "r", encoding="utf-8") as f:
    data = json.load(f)
  return data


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

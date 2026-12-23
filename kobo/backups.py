import re
from datetime import datetime
from pathlib import Path

from .constants import BACKUP_TIME_FORMAT, BACKUP_TIME_RE, BACKUP_SUFFIX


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

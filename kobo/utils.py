from datetime import datetime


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

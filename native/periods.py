"""Calendar windows on the source Mac. All-time covers the locally retained records."""
from datetime import date, datetime, timedelta

WINDOWS = ("day", "week", "month", "all")
METRICS = ("total", "input", "output", "cached", "cacheWrite", "reasoning")


def local_date(now=None):
    if now is None:
        return date.today()
    if isinstance(now, datetime):
        return now.astimezone().date() if now.tzinfo else now.date()
    if isinstance(now, date):
        return now
    return datetime.fromtimestamp(now).date()


def period_starts(now=None):
    day = local_date(now)
    return {"day": day, "week": day - timedelta(days=day.weekday()),
            "month": day.replace(day=1), "all": None}


def totals(ledgers):
    measured = [item for item in ledgers if item and item.get("total") is not None]
    if not measured:
        return None
    result = {}
    for metric in METRICS:
        values = [item.get(metric) if item["total"] else 0 for item in measured]
        result[metric] = sum(values) if all(v is not None for v in values) else None
    return result


def period_totals(days, now=None):
    """A known empty window is zero. Unmeasured rows are never converted to zero."""
    starts = period_starts(now)
    through = starts["day"]
    result = {}
    for name, start in starts.items():
        entries = [row for day, row in days.items() if day <= through and (start is None or day >= start)]
        result[name] = totals(entries) if entries else dict.fromkeys(METRICS, 0)
    return result

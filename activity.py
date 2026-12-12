"""Combine local agent state. Only the menu receives thread metadata."""

from pathlib import Path
from urllib.parse import unquote, urlsplit

ORDER = ("approval", "input", "error", "work", "idle")


def state_of(item):
    if item["type"] == "systemError":
        return "error"
    if item["type"] != "active":
        return "idle"
    flags = item.get("activeFlags", ())
    if "waitingOnApproval" in flags:
        return "approval"
    if "waitingOnUserInput" in flags:
        return "input"
    return "work"


def group_threads(threads):
    """Count each conversation once. A waiting child still raises its parent's alert."""
    groups = {}
    for key, item in threads.items():
        if item["type"] not in ("active", "idle", "systemError"):
            continue
        root, seen = key, set()
        while root not in seen:
            seen.add(root)
            parent = threads[root].get("parent")
            if not parent or parent not in threads:
                break
            root = parent
        group = groups.setdefault(root, {**threads[root], "children": []})
        if root != key:
            if item["type"] != "idle":
                group["children"].append(item)
            if ORDER.index(state_of(item)) < ORDER.index(state_of(group)):
                group.update(type=item["type"], activeFlags=item.get("activeFlags", []))
    return groups


def sample(codex, providers):
    threads, primary = codex.sample()
    sources = {"Codex": primary}
    merged = dict(threads)
    for name, adapter in providers.items():
        try:
            rows, sources[name] = adapter.sample()
            if name == "agy" and not rows and sources[name] == "live":
                sources[name] = "configured"
            merged.update(rows)
        except Exception:
            # A missing optional CLI or a bad settings file must not break USB.
            sources[name] = "offline"
    return group_threads(merged), sources


def availability(sources):
    """Track source loss separately from a conversation ending normally."""
    healthy = []
    for provider, status in sources.items():
        if status in ("live", "configured"):
            healthy.append(provider)
        elif status.startswith("local history"):
            healthy.append(provider + " history")
    return ",".join(sorted(healthy)) or "offline"


def clean(value, limit):
    return " ".join(str(value or "").split())[:limit]


def display_row(key, item):
    path = item.get("cwd") or ""
    if path.startswith("file:///"):
        path = unquote(urlsplit(path).path)
    provider = item.get("provider", "Codex")
    title = item.get("name") or (Path(path).name if path else "") or provider + " session"
    return {
        "key": key, "id": item.get("id", key), "name": clean(title, 160),
        "provider": provider, "state": state_of(item),
        "cwd": path if path.startswith("/") else "",
        "children": [clean(child.get("name") or "Subagent", 64) + " · " + state_of(child)
                     for child in item["children"]],
    }


def snapshot(threads, sources, state, count, usb, jobs, muted):
    rows = [display_row(key, item) for key, item in threads.items()]
    rows.sort(key=lambda row: (ORDER.index(row["state"]), row["provider"], row["name"].casefold()))
    return {"state": state, "count": count, "usb": usb, "jobs": jobs, "muted": muted,
            "sources": sources, "rows": rows}

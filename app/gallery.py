"""Media files seen from the point of view of their content, not of each message."""

from __future__ import annotations

SHARE_KEYS = ("chat", "title", "group", "sender", "me", "ts", "id", "zip")


def group_files(items: list[dict]) -> list[dict]:
    """One entry per distinct file, with every chat it was sent in. `items` is newest first.

    Two files are the same when they have the same kind, checksum and size.
    """
    found: dict[tuple, dict] = {}
    for g in items:
        key = (g["section"], g["crc"], g["size"]) if g.get("size") else (g["url"],)
        entry = found.get(key)
        if not entry:
            entry = found[key] = {**g, "shares": []}
        entry["first"] = g["ts"]
        entry["shares"].append({k: g[k] for k in SHARE_KEYS})
    return list(found.values())


def sort_groups(items: list[dict], sort: str) -> list[dict]:
    if sort == "old":
        return sorted(items, key=lambda g: g["first"])
    if sort == "shared":
        return sorted(items, key=lambda g: len(g["shares"]), reverse=True)
    if sort in ("big", "small"):
        return sorted(items, key=lambda g: g["size"], reverse=sort == "big")
    return items

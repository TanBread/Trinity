"""
Trinity Recall - two-layer trigger, coarse-to-fine cascade.
Layer 1: overview()  - always-on store map (~200 tokens), so the model KNOWS.
Layer 2: recall()    - query -> day-grouped hits (manifest-level) -> read deeper.
Miss -> caller falls back to research. Trinity never blocks an answer.
Stdlib only.
"""

import os
import re

import index as index_mod
from store import STORE_ROOT, list_sessions, read_messages
from store import read_session as store_read_session


def overview(root=None, recent=5, snippet=80):
    """Layer 1: a compact store map - projects, date range, recent session
    headlines (first user message of each). Cheap enough to always inject."""
    root = root or STORE_ROOT
    stats = index_mod.overview_stats(root)
    if stats["session_count"] == 0:
        return "[Trinity store: empty]"

    lines = [
        f"[Trinity store] range: {stats['range']} | "
        f"sessions: {stats['session_count']} | projects: {', '.join(stats['projects']) or '-'}",
    ]
    for day in reversed(stats["days"][-recent:]):
        sessions = list_sessions(day, root)
        if not sessions:
            continue
        name = sessions[-1]  # latest session of that day
        headline = ""
        try:
            msgs = read_messages(os.path.join(root, day, name))
            first_user = next((m for m in msgs if m["role"] == "user"), None)
            if first_user and first_user["content"]:
                headline = " ".join(first_user["content"].split())[:snippet]
        except OSError:
            pass
        model = name[:-3].split("_", 1)[1].split("_", 1)[0] if name.count("_") >= 2 else "?"
        lines.append(f"  {day} {name[:6]} [{model}] {headline}")
    return "\n".join(lines)


def recall(query, conn=None, root=None, limit=8):
    """Layer 2, stage 1: search -> hits grouped by day (the manifest-level
    pass). The MODEL judges the match from these; if yes it calls read_day /
    read_session, if no it researches."""
    root = root or STORE_ROOT
    own_conn = conn is None
    if own_conn:
        conn = index_mod.connect()
    try:
        hits = index_mod.search(conn, query, limit=limit)
    finally:
        if own_conn:
            conn.close()

    by_day = {}
    for h in hits:
        by_day.setdefault(h["day"], []).append(h)

    return {
        "query": query,
        "found": bool(hits),
        "days": sorted(by_day.keys(), reverse=True),
        "hits": hits,  # [{path, day, model, project, role, text, rank}]
    }


def read_day(day, root=None):
    """Stage 2: list the sessions of a matched day (titles for the model to pick)."""
    root = root or STORE_ROOT
    return list_sessions(day, root)


def read_session(day, name, root=None):
    """Stage 3: raw text of one container (verbatim - the truth, whole).
    Tool-argument inputs are sanitized: basename + strict day format."""
    root = root or STORE_ROOT
    name = os.path.basename(str(name))
    m = re.match(r"^\d{4}-\d{2}-\d{2}$", str(day))
    if not m:
        return "[invalid day]"
    return store_read_session(m.group(0), name, root)


if __name__ == "__main__":
    # smoke run: python recall.py
    print(overview())
    result = recall("Trinity")
    print(f"  recall: found={result['found']} days={result['days']}")
    for h in result["hits"][:3]:
        print(f"    [{h['day']}] {h['role']}: {h['text'][:70]}")

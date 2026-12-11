"""
Trinity Recall - two-layer trigger, coarse-to-fine cascade (v5 store-aware).
Layer 1: overview() - always-on store map (range, files, models, projects, headlines)
Layer 2: recall()   - query -> BM25 hits over raw AND compacts, grouped by day
Escalation per design: compacts first (role="compact" ranks in the same
search), then the day, then messages. Miss -> the caller researches.
Trinity never blocks an answer. Stdlib only.
"""

import os
import re

import index as index_mod
from store import (STORE_ROOT, list_day_files, list_legacy, list_models,
                   read_messages)


def _day_files(day, root):
    """[(label, path)] for a day: legacy flat files + model/day.md|compacts.md."""
    out = []
    for name in list_legacy(day, root):
        out.append((name, os.path.join(root, day, name)))
    for model in list_models(day, root):
        for fname in list_day_files(day, model, root):
            out.append((f"{model}/{fname}", os.path.join(root, day, model, fname)))
    out.sort()
    return out


def overview(root=None, recent=5, snippet=80):
    """Layer 1: a compact store map - cheap enough to always inject."""
    root = root or STORE_ROOT
    stats = index_mod.overview_stats(root)
    if stats["session_count"] == 0:
        return "[Trinity store: empty]"

    lines = [
        f"[Trinity store] range: {stats['range']} | "
        f"files: {stats['session_count']} | "
        f"models: {', '.join(stats['models']) or '-'} | "
        f"projects: {', '.join(stats['projects']) or '-'}",
    ]
    for day in reversed(stats["days"][-recent:]):
        files = _day_files(day, root)
        if not files:
            continue
        label, path = files[-1]  # lexically latest = newest stamp / newest model
        headline = ""
        try:
            msgs = read_messages(path)
            first_user = next((m for m in msgs if m["role"] == "user"), None)
            if first_user and first_user["content"]:
                headline = " ".join(first_user["content"].split())[:snippet]
        except OSError:
            pass
        model = label.split("/")[0] if "/" in label else (
            label[:-3].split("_", 1)[1].split("_", 1)[0]
            if label.count("_") >= 2 else "?")
        lines.append(f"  {day} {model} — {headline or label}")
    return "\n".join(lines)


def recall(query, conn=None, root=None, limit=8):
    """Layer 2, stage 1: BM25 search (raw + compacts) grouped by day."""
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
        "hits": hits,
    }


def read_day(day, root=None):
    """Stage 2: every file of a matched day (labels for the model to pick)."""
    root = root or STORE_ROOT
    return [label for label, _ in _day_files(day, root)]


def read_session(day, name, root=None):
    """Stage 3: raw text of one file. Sanitized: at most 2 path segments,
    no '..', non-word chars neutralized - tool arguments can't traverse."""
    root = root or STORE_ROOT
    m = re.match(r"^\d{4}-\d{2}-\d{2}$", str(day))
    if not m:
        return "[invalid day]"
    segs = [s for s in str(name).replace("\\", "/").split("/")
            if s and s not in (".", "..")]
    if not segs or len(segs) > 2:
        return "[invalid name]"
    safe = "/".join(re.sub(r"[^\w.\-]", "_", s) for s in segs)
    path = os.path.join(root, m.group(0), safe)
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    except OSError:
        return "[not found]"


if __name__ == "__main__":
    print(overview())
    result = recall("Trinity")
    print(f"  recall: found={result['found']} days={result['days']}")
    for h in result["hits"][:3]:
        print(f"    [{h['day']}] {h['role']}: {h['text'][:70]}")

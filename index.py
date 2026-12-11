"""
Trinity Index - SQLite FTS5 (BM25) over BOTH store schemes.
Derived, local, rebuildable: files are the truth, this is just fast.
v5: handles growing day.md files (size-tracked delete+reinsert) and indexes
compacts with role="compact" so compact-first search is one query.
Stdlib only (sqlite3 ships FTS5 in CPython).
"""

import os
import sqlite3
import time

from store import (STATE_DIR, STORE_ROOT, list_day_files, list_days,
                   list_legacy, list_models, read_messages)

DB_PATH = os.environ.get("TRINITY_INDEX") or os.path.join(STATE_DIR, "trinity_index.db")


def connect(db_path=None):
    db_path = db_path or DB_PATH
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    init(conn)
    return conn


def init(conn):
    conn.execute(
        """CREATE TABLE IF NOT EXISTS meta (
               path TEXT PRIMARY KEY,
               indexed_at TEXT NOT NULL
           )"""
    )
    try:
        conn.execute("ALTER TABLE meta ADD COLUMN bytes INTEGER")
    except sqlite3.OperationalError:
        pass  # column already there
    conn.execute(
        """CREATE VIRTUAL TABLE IF NOT EXISTS chunks USING fts5(
               path UNINDEXED,
               day UNINDEXED,
               model UNINDEXED,
               project UNINDEXED,
               role UNINDEXED,
               text,
               tokenize='unicode61'
           )"""
    )
    conn.commit()


def _meta_fields(name):
    """Structural keys from a legacy container filename: HHMMSS_model_project."""
    parts = name[:-3].split("_", 2) if name.endswith(".md") else name.split("_", 2)
    if len(parts) >= 3:
        return parts[1], parts[2]
    return "unknown", "unknown"


def index_file(conn, path, root=None, quiet=False):
    """Index one file (both schemes). Files grow (day.md is append-only), so
    meta tracks byte size: unchanged = skip, grown = delete + reinsert.
    Returns True if rows were written."""
    root = root or STORE_ROOT
    rel = os.path.relpath(path, root).replace("\\", "/")
    try:
        size = os.path.getsize(path)
    except OSError:
        return False

    row = conn.execute("SELECT bytes FROM meta WHERE path = ?", (rel,)).fetchone()
    if row is not None and row["bytes"] is not None and size <= row["bytes"]:
        return False  # immutable legacy file, or nothing new since last pass

    messages = read_messages(path)
    parts = rel.split("/")
    day = parts[0]
    if len(parts) >= 3:            # new scheme: day/model/file.md
        model, legacy_project, name = parts[1], "", parts[2]
    else:                          # legacy: day/file.md
        name = parts[1] if len(parts) > 1 else ""
        model, legacy_project = _meta_fields(name)

    conn.execute("DELETE FROM chunks WHERE path = ?", (rel,))
    n = 0
    for msg in messages:
        if not msg["content"]:
            continue  # empty/tool-only entries carry nothing searchable
        project = msg.get("project", "-")
        if project in ("-", ""):
            project = legacy_project or "unknown"
        conn.execute(
            "INSERT INTO chunks (path, day, model, project, role, text) VALUES (?,?,?,?,?,?)",
            (rel, day, model, project, msg["role"], msg["content"]),
        )
        n += 1

    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    if row is None:
        conn.execute("INSERT INTO meta (path, indexed_at, bytes) VALUES (?,?,?)",
                     (rel, now, size))
    else:
        conn.execute("UPDATE meta SET indexed_at = ?, bytes = ? WHERE path = ?",
                     (now, size, rel))
    conn.commit()
    if not quiet and n:
        print(f"  index: {n} rows  {rel}")
    return n > 0


def index_new(root=None, db_path=None, quiet=False):
    """Walk the store (both schemes), index everything new or grown.
    Incremental by construction. Returns count of files that produced rows."""
    root = root or STORE_ROOT
    conn = connect(db_path)
    count = 0
    try:
        for day in list_days(root):
            for name in list_legacy(day, root):
                if index_file(conn, os.path.join(root, day, name), root, quiet=quiet):
                    count += 1
            for model in list_models(day, root):
                for fname in list_day_files(day, model, root):
                    if index_file(conn, os.path.join(root, day, model, fname),
                                  root, quiet=quiet):
                        count += 1
        if count == 0 and not quiet:
            print("  index: up to date")
        return count
    finally:
        conn.close()  # Windows: an open connection locks the db file


def _sanitize_query(query):
    """FTS5 syntax-proof: quote every term, OR them (broad net for judging)."""
    import re
    terms = [t.replace('"', "") for t in re.findall(r"\w+", query)]
    terms = [t for t in terms if t]
    if not terms:
        return None
    return " OR ".join(f'"{t}"' for t in terms)


def search(conn, query, limit=10):
    """BM25-ranked message hits (raw + compacts). Returns list of dicts."""
    match = _sanitize_query(query)
    if not match:
        return []
    rows = conn.execute(
        """SELECT path, day, model, project, role, text,
                  bm25(chunks) AS rank
           FROM chunks WHERE chunks MATCH ?
           ORDER BY rank LIMIT ?""",
        (match, limit),
    ).fetchall()
    return [dict(r) for r in rows]


def overview_stats(root=None):
    """Cheap structural facts for Layer 1 (dir listing only, no file reads)."""
    root = root or STORE_ROOT
    days = list_days(root)
    projects = set()
    models = set()
    sessions = 0
    for day in days:
        for name in list_legacy(day, root):
            sessions += 1
            parts = name[:-3].split("_", 2)
            if len(parts) >= 3:
                projects.add(parts[2])
        for model in list_models(day, root):
            models.add(model)
            sessions += len(list_day_files(day, model, root))
    return {
        "days": days,
        "session_count": sessions,
        "projects": sorted(projects),
        "models": sorted(models),
        "range": f"{days[0]} .. {days[-1]}" if days else "empty",
    }


if __name__ == "__main__":
    # smoke run: python index.py
    conn = connect()
    index_new()
    print(f"  stats: {overview_stats()}")
    hits = search(conn, "Trinity")
    for h in hits[:5]:
        print(f"  hit [{h['day']}] {h['role']}: {h['text'][:60]}")

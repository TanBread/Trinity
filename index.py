"""
Trinity Index - SQLite FTS5 (BM25) over store containers.
Derived, local, rebuildable: the files are the truth, this is just fast.
Stdlib only - sqlite3 ships FTS5 (C core) in CPython. No pickle, no deps.
"""

import os
import re
import sqlite3
import time

from store import STORE_ROOT, STATE_DIR, list_days, list_sessions, read_messages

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
    """Structural keys from the container filename: HHMMSS_model_project."""
    parts = name[:-3].split("_", 2)
    if len(parts) >= 3:
        return parts[1], parts[2]
    return "unknown", "unknown"


def index_file(conn, path, root=None, quiet=False):
    """Index one container (one row per message). Files are immutable, so a
    path in meta means 'already indexed' - never re-indexes."""
    root = root or STORE_ROOT
    rel = os.path.relpath(path, root).replace("\\", "/")
    if conn.execute("SELECT 1 FROM meta WHERE path = ?", (rel,)).fetchone():
        return False
    day, name = rel.split("/", 1)
    messages = read_messages(path)
    if not messages:
        # header-only file (session still open): skip, index at close
        return False
    model, project = _meta_fields(name)
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    for msg in messages:
        if msg["content"]:
            conn.execute(
                "INSERT INTO chunks (path, day, model, project, role, text) VALUES (?,?,?,?,?,?)",
                (rel, day, model, project, msg["role"], msg["content"]),
            )
    conn.execute("INSERT INTO meta (path, indexed_at) VALUES (?,?)", (rel, now))
    conn.commit()
    if not quiet:
        print(f"  index: +{len(messages)} rows  {rel}")
    return True


def index_new(root=None, db_path=None, quiet=False):
    """Walk the store, index every container we haven't seen. Incremental by
    construction (immutable files). Returns count of files indexed."""
    root = root or STORE_ROOT
    conn = connect(db_path)
    count = 0
    try:
        for day in list_days(root):
            for name in list_sessions(day, root):
                if index_file(conn, os.path.join(root, day, name), root, quiet=quiet):
                    count += 1
        if count == 0 and not quiet:
            print("  index: up to date")
        return count
    finally:
        conn.close()  # Windows: an open connection locks the db file


def _sanitize_query(query):
    """FTS5 syntax-proof: quote every term, OR them (broad net for judging)."""
    terms = [t.replace('"', "") for t in re.findall(r"\w+", query)]
    terms = [t for t in terms if t]
    if not terms:
        return None
    return " OR ".join(f'"{t}"' for t in terms)


def search(conn, query, limit=10):
    """BM25-ranked message hits. Returns list of dicts."""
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
    """Structural facts for Layer 1: days, sessions, projects (no file reads)."""
    root = root or STORE_ROOT
    days = list_days(root)
    projects = set()
    sessions = 0
    for day in days:
        for name in list_sessions(day, root):
            sessions += 1
            parts = name[:-3].split("_", 2)
            if len(parts) >= 3:
                projects.add(parts[2])
    return {
        "days": days,
        "session_count": sessions,
        "projects": sorted(projects),
        "range": f"{days[0]} .. {days[-1]}" if days else "empty",
    }


if __name__ == "__main__":
    # smoke run: python index.py  (indexes whatever is in the store, then searches)
    conn = connect()
    index_new()
    stats = overview_stats()
    print(f"  stats: {stats}")
    hits = search(conn, "Trinity")
    for h in hits[:5]:
        print(f"  hit [{h['day']}] {h['role']}: {h['text'][:60]}")

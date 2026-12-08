"""
Tests for index.py + recall.py - the coarse-to-fine cascade on a temp store.
Run: python test_index.py
"""

import os
import tempfile
import time

import index
import recall
from store import append_message, close_container, open_container

FIXED = time.struct_time((2026, 12, 7, 14, 30, 22, 0, 341, -1))


def build_fixture(root):
    """One closed session with a distinctive fact."""
    path = open_container("qwen3-8b", "voila", now=FIXED, root=root)
    append_message(path, "user", "The staging server password is zebrafish-42.", now=FIXED)
    append_message(path, "assistant", "Stored it in notes.", now=FIXED)
    close_container(path, message_count=2, token_count=16)
    return path


def test_index_and_search():
    with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as tmp:
        build_fixture(root)
        db = os.path.join(tmp, "test.db")
        conn = index.connect(db)

        assert index.index_new(root, db) == 1
        assert index.index_new(root, db) == 0  # immutable -> never re-indexed

        hits = index.search(conn, "zebrafish-42")
        assert len(hits) == 1, hits
        assert hits[0]["day"] == "2026-12-07"
        assert hits[0]["project"] == "voila"
        assert "zebrafish-42" in hits[0]["text"]

        assert index.search(conn, "qwertyzzz") == []  # miss
        conn.close()
        print("  index: OK (BM25 hit, miss, incremental-only)")


def test_cascade():
    with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as tmp:
        build_fixture(root)
        db = os.path.join(tmp, "test.db")
        index.index_new(root, db)
        conn = index.connect(db)

        # Layer 1: overview names the project and day without being asked
        ov = recall.overview(root)
        assert "voila" in ov and "2026-12-07" in ov, ov

        # Layer 2: recall groups hits by day
        result = recall.recall("staging password", conn, root)
        assert result["found"] and result["days"] == ["2026-12-07"], result

        # Stage 2/3: day -> session -> verbatim text
        sessions = recall.read_day("2026-12-07", root)
        assert len(sessions) == 1
        raw = recall.read_session("2026-12-07", sessions[0], root)
        assert "zebrafish-42" in raw

        # Path traversal guard on tool arguments
        assert recall.read_session("2026-12-07/../../etc", "passwd", root) == "[invalid day]"
        conn.close()
        print("  cascade: OK (overview -> recall -> day -> session)")


if __name__ == "__main__":
    test_index_and_search()
    test_cascade()
    print("index+recall: ALL PASS")

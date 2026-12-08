"""
Tests for store.py - round-trip fidelity of verbatim containers.
Run: python test_store.py
"""

import os
import tempfile
import time

from store import (
    append_message,
    close_container,
    container_filename,
    list_days,
    list_sessions,
    open_container,
    read_messages,
)

# fixed timestamp for deterministic names: 2026-12-07 14:30:22 local
FIXED = time.struct_time((2026, 12, 7, 14, 30, 22, 0, 341, -1))


def test_roundtrip():
    with tempfile.TemporaryDirectory() as root:
        path = open_container("qwen3-8b", "voila", now=FIXED, root=root)
        assert path.endswith("143022_qwen3-8b_voila.md"), path

        append_message(path, "user", "The password is zebrafish-42.", now=FIXED)
        append_message(
            path,
            "assistant",
            "Noted.",
            tool_calls=[{"function": {"name": "read_file", "arguments": {"path": "a.py"}}}],
            now=FIXED,
        )
        append_message(path, "tool", "file contents here", now=FIXED)
        close_container(path, message_count=3, token_count=20)

        msgs = read_messages(path)
        assert len(msgs) == 3, f"expected 3, got {len(msgs)}"
        assert msgs[0]["role"] == "user"
        assert msgs[0]["content"] == "The password is zebrafish-42."
        assert msgs[1]["tool_calls"][0]["function"]["name"] == "read_file"
        assert msgs[2]["role"] == "tool"
        print("  roundtrip: OK (verbatim content + tool_calls survive)")


def test_structure():
    with tempfile.TemporaryDirectory() as root:
        p1 = open_container("model-a", "proj-x", now=FIXED, root=root)
        append_message(p1, "user", "one", now=FIXED)
        close_container(p1, 1, 4)

        days = list_days(root)
        assert days == ["2026-12-07"], days
        sessions = list_sessions(days[0], root)
        assert sessions == ["143022_model-a_proj-x.md"], sessions

        # same-second collision -> suffix, never overwrite
        p2 = open_container("model-a", "proj-x", now=FIXED, root=root)
        assert p2 != p1 and os.path.exists(p2)
        assert len(list_sessions(days[0], root)) == 2
        print("  structure: OK (day shard, naming, collision suffix)")


def test_immutable_append():
    with tempfile.TemporaryDirectory() as root:
        path = open_container("m", "p", now=FIXED, root=root)
        with open(path, "r", encoding="utf-8") as f:
            header = f.read()
        append_message(path, "user", "first", now=FIXED)
        append_message(path, "user", "second", now=FIXED)
        with open(path, "r", encoding="utf-8") as f:
            after = f.read()
        assert after.startswith(header)  # original bytes untouched - pure append
        assert "first" in after and "second" in after
        print("  immutable: OK (files only ever grow)")


if __name__ == "__main__":
    test_roundtrip()
    test_structure()
    test_immutable_append()
    print("store: ALL PASS")

"""
Tests for store.py - v5 scheme: day/model/day.md + compacts.md,
plus legacy (v1) readability. Run: python test_store.py
"""

import os
import tempfile
import time

from store import (
    append_compact,
    append_fresh,
    file_tokens,
    iter_store_files,
    list_day_files,
    list_days,
    list_models,
    read_messages,
    sanitize,
)

FIXED = time.struct_time((2026, 12, 7, 14, 30, 22, 0, 341, -1))


def test_write_through_roundtrip():
    with tempfile.TemporaryDirectory() as root:
        path = append_fresh("qwen3:0.6b", "voila", [
            {"role": "user", "content": "The password is zebrafish-42."},
            {"role": "assistant", "content": "Noted.",
             "tool_calls": [{"function": {"name": "read_file",
                                          "arguments": {"path": "a.py"}}}]},
            {"role": "tool", "content": "file contents here"},
        ], root=root, now=FIXED)
        assert path.endswith(os.path.join("2026-12-07", "qwen3-0.6b", "day.md")), path
        msgs = read_messages(path)
        assert len(msgs) == 3, len(msgs)
        assert msgs[0]["stamp"] == "143022", msgs[0]
        assert msgs[0]["project"] == "voila", msgs[0]
        assert msgs[0]["role"] == "user"
        assert msgs[0]["content"] == "The password is zebrafish-42."
        assert msgs[1]["tool_calls"][0]["function"]["name"] == "read_file"
        assert msgs[2]["role"] == "tool"
        print("  write-through: OK (HHMMSS [project] stamp, verbatim, tool_calls)")


def test_model_folder_sanitized():
    with tempfile.TemporaryDirectory() as root:
        path = append_fresh("mimo-v2.6:latest", "p",
                            [{"role": "user", "content": "hi"}], root=root, now=FIXED)
        assert "mimo-v2.6-latest" in path, path  # ':' illegal on Windows -> '-'
        assert list_models("2026-12-07", root) == ["mimo-v2.6-latest"]
        print("  sanitize: OK (illegal chars stripped from model folder)")


def test_compact_capture():
    with tempfile.TemporaryDirectory() as root:
        p = append_compact("qwen3:0.6b", "Session summary: built the store v5.",
                           project="voila", root=root, now=FIXED)
        assert p.endswith(os.path.join("2026-12-07", "qwen3-0.6b", "compacts.md")), p
        msgs = read_messages(p)
        assert len(msgs) == 1, msgs
        assert msgs[0]["role"] == "compact", msgs[0]
        assert "built the store v5" in msgs[0]["content"]
        assert msgs[0]["project"] == "voila"
        print("  compacts: OK (captured as role=compact in compacts.md)")


def test_growth_and_listing():
    with tempfile.TemporaryDirectory() as root:
        p = append_fresh("m", "proj", [{"role": "user", "content": "first message content"}],
                         root=root, now=FIXED)
        with open(p, "r", encoding="utf-8") as f:
            first = f.read()
        # same file grows (append-only, never rewritten)
        append_fresh("m", "proj", [{"role": "user", "content": "second message content"}],
                     root=root, now=FIXED)
        with open(p, "r", encoding="utf-8") as f:
            after = f.read()
        assert after.startswith(first), "append must never rewrite the head"
        assert len(read_messages(p)) == 2
        assert list_days(root) == ["2026-12-07"]
        assert list_models("2026-12-07", root) == ["m"]
        assert list_day_files("2026-12-07", "m", root) == ["day.md"]
        files = list(iter_store_files(root))
        assert len(files) == 1 and files[0][0] == "2026-12-07" and files[0][1] == "m"
        assert file_tokens(p) > 0
        print("  growth+listing: OK (append-only, day/model/file walk, tokens)")


def test_legacy_still_parses():
    with tempfile.TemporaryDirectory() as root:
        day_dir = os.path.join(root, "2026-12-05")
        os.makedirs(day_dir)
        legacy = os.path.join(day_dir, "091533_model-a_proj-x.md")
        with open(legacy, "w", encoding="utf-8", newline="\n") as f:
            f.write("---\ncreated: x\nmodel: model-a\nproject: proj-x\n---\n\n"
                    "## [09:15:33] user\n\nhello legacy\n\n")
        msgs = read_messages(legacy)
        assert len(msgs) == 1, msgs
        assert msgs[0]["stamp"] == "091533", msgs[0]
        assert msgs[0]["project"] == "-"  # legacy has no per-entry project
        assert msgs[0]["content"] == "hello legacy"
        entries = list(iter_store_files(root))
        assert len(entries) == 1 and entries[0][1] == ""  # '' = legacy marker
        print("  legacy: OK (v1 files still parse and walk)")


def test_sanitize():
    assert sanitize("a:b/c*?") == "a-b-c--"
    assert sanitize("...") == "unnamed"
    print("  sanitize: OK")


if __name__ == "__main__":
    test_write_through_roundtrip()
    test_model_folder_sanitized()
    test_compact_capture()
    test_growth_and_listing()
    test_legacy_still_parses()
    test_sanitize()
    print("store: ALL PASS")

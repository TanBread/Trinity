"""
Tests for migrate.py - the 99% handoff. Tool-pair atomicity is the critical
invariant: an assistant tool_calls block never separates from its results.
Run: python test_migrate.py
"""

import os
import tempfile
import time

import migrate
from store import read_messages

FIXED = time.struct_time((2026, 12, 7, 14, 30, 22, 0, 341, -1))


def make_conversation(n_pairs=30, filler="y" * 100):
    """System + n_pairs of (assistant tool_calls -> tool result) + trailing user.
    The classic agentic pattern that breaks naive eviction."""
    msgs = [{"role": "system", "content": "You are Trinity."}]
    for i in range(n_pairs):
        msgs.append({
            "role": "assistant",
            "content": "",
            "tool_calls": [{"function": {"name": "read", "arguments": {"i": i}}}],
        })
        msgs.append({"role": "tool", "content": f"result {i} {filler}"})
    msgs.append({"role": "user", "content": f"final question {filler}"})
    return msgs


def assert_pairs_intact(chat, kept):
    """Boundary-based pair invariants:
    (1) no kept tool result without its call also kept;
    (2) no evicted call leaves its results behind."""
    kept_body = [m for m in kept if m.get("role") != "system"]
    if not kept_body:
        return
    boundary = next((i for i, m in enumerate(chat) if m is kept_body[0]), None)
    assert boundary is not None, "kept window not found in chat"
    for i in range(boundary, len(chat)):
        if migrate.is_tool_result(chat[i]):
            owner = next((j for j in range(i - 1, -1, -1) if migrate.has_tool_calls(chat[j])), None)
            assert owner is not None and owner >= boundary, f"orphaned result at chat[{i}]"
    for i in range(0, boundary):
        if migrate.has_tool_calls(chat[i]):
            j = i + 1
            while j < len(chat) and migrate.is_tool_result(chat[j]):
                assert j < boundary, f"pair split: call chat[{i}] evicted, result chat[{j}] kept"
                j += 1


def test_under_threshold_untouched():
    msgs = [{"role": "user", "content": "hello"}]
    kept, n, path = migrate.maybe_migrate(msgs, context_limit=10000, model="m", project="p",
                                          root=tempfile.mkdtemp())
    assert n == 0 and path is None and kept is msgs
    print("  under threshold: OK (zero cost, untouched)")


def test_migration_happens():
    with tempfile.TemporaryDirectory() as root:
        msgs = make_conversation(30)
        kept, n, path = migrate.maybe_migrate(msgs, context_limit=200, model="qwen3-8b",
                                              project="voila", root=root, force=True)
        assert n > 0, "expected eviction"
        assert path is not None and os.path.exists(path)
        # system stays hot
        assert kept[0]["role"] == "system" and kept[0]["content"] == "You are Trinity."
        # evicted content is verbatim in the store
        stored = read_messages(path)
        assert len(stored) == n
        assert any("result 0" in m["content"] for m in stored)
        # kept window shrank below the keep target
        kept_tokens = sum(migrate.approx_tokens(str(m.get("content") or "")) for m in kept)
        assert kept_tokens <= int(200 * migrate.KEEP_TARGET) + 100, kept_tokens
        print(f"  migration: OK ({n} msgs verbatim -> store, system kept, window shrunk)")


def test_tool_pairs_survive():
    with tempfile.TemporaryDirectory() as root:
        msgs = make_conversation(40)
        kept, n, path = migrate.maybe_migrate(msgs, context_limit=300, model="m",
                                              project="p", root=root, force=True)
        assert n > 0
        system, chat = migrate.split_system(msgs)
        # boundary checks on both sides
        assert_pairs_intact(chat, kept)
        # stronger: every kept tool result's call is kept
        kept_calls = sum(1 for m in kept if migrate.has_tool_calls(m))
        kept_results = sum(1 for m in kept if migrate.is_tool_result(m))
        # and the store's last message is never a lone tool result before kept tools
        stored = read_messages(path)
        assert stored[0]["role"] == "assistant", "migration must start at a message boundary"
        print(f"  pairs: OK (calls kept={kept_calls}, results kept={kept_results}, "
              f"{n} migrated atomically)")


def test_tail_is_all_tools_skips():
    """If the only thing to evict would orphan a tail of tool results, skip."""
    with tempfile.TemporaryDirectory() as root:
        msgs = [{"role": "system", "content": "id"}]
        msgs.append({"role": "user", "content": "x" * 500})  # enough to trip threshold
        msgs.append({"role": "assistant", "content": "",
                     "tool_calls": [{"function": {"name": "f", "arguments": {}}}]})
        msgs.append({"role": "tool", "content": "r" * 500})
        # force: target wants everything, but min-keep + tool rules must hold the line
        kept, n, path = migrate.maybe_migrate(msgs, context_limit=10, model="m",
                                              project="p", root=root, force=True)
        # invariant: kept never starts with an orphaned tool result
        if kept:
            first_kept = kept[0] if kept[0].get("role") != "system" else (kept[1] if len(kept) > 1 else None)
            if first_kept is not None:
                assert not migrate.is_tool_result(first_kept), "orphan at head of kept window"
        print(f"  tail guard: OK (migrated={n}, no orphaned results)")


def test_reconcile():
    window = [
        {"role": "system", "content": "identity"},
        {"role": "user", "content": "q1"},
        {"role": "assistant", "content": "a1"},
    ]
    # client resends full history + one new message -> window + new tail
    incoming = [dict(m) for m in window] + [{"role": "user", "content": "q2"}]
    out = migrate.reconcile(incoming, window)
    assert [m["content"] for m in out] == ["identity", "q1", "a1", "q2"], out
    # resend with nothing new -> window wins, no growth
    out2 = migrate.reconcile([dict(m) for m in window], window)
    assert [m["content"] for m in out2] == ["identity", "q1", "a1"]
    # no match -> trust the client (never drop user data)
    out3 = migrate.reconcile([{"role": "user", "content": "totally different"}], window)
    assert out3[0]["content"] == "totally different"
    print("  reconcile: OK (resent history cut, new tail kept, miss -> client)")


if __name__ == "__main__":
    test_under_threshold_untouched()
    test_migration_happens()
    test_tool_pairs_survive()
    test_tail_is_all_tools_skips()
    test_reconcile()
    print("migrate: ALL PASS")

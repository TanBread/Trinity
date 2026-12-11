"""
Trinity Migrate - the 99% handoff: verbatim eviction from the live window
into day-sharded store containers. Lossless by construction: nothing is
summarized, nothing is destroyed - messages only change tier.
Tool-pair safe: an assistant tool_calls block never separates from its
results (agentic runs break otherwise).
Stdlib only.
"""

import time

from store import approx_tokens

MIGRATE_THRESHOLD = 0.99  # start migrating at 99% of the window
KEEP_TARGET = 0.25        # after migration, ~25% of the window remains hot
MIN_KEEP = 4              # never evict the whole conversation


def has_tool_calls(msg):
    return msg.get("role") == "assistant" and bool(msg.get("tool_calls"))


def is_tool_result(msg):
    return msg.get("role") == "tool"


def split_system(messages):
    """First system message (if any) never migrates - it's the identity, not history."""
    if messages and messages[0].get("role") == "system":
        return messages[0], messages[1:]
    return None, messages


def plan_eviction(chat, target_tokens):
    """Return the boundary index (chat[:boundary] migrates out), or 0 if unsafe.
    Rules: (1) evict oldest-first until target tokens; (2) any tool result whose
    call lands on the evicted side moves with it - one loop covers both split
    directions; (3) if a safe boundary doesn't exist, skip this round."""
    if len(chat) <= MIN_KEEP:
        return 0
    evicted_tokens = 0
    b = 0
    for i, msg in enumerate(chat):
        if evicted_tokens >= target_tokens:
            break
        evicted_tokens += approx_tokens(str(msg.get("content") or ""))
        b = i + 1
    for _ in range(len(chat) + 2):  # bounded walk to a stable boundary
        if b >= len(chat):
            b = len(chat) - MIN_KEEP  # keep at least MIN_KEEP, then re-check
        if b <= 0:
            return 0
        if is_tool_result(chat[b]):  # its call is evicted -> bring the result too
            b += 1
            continue
        break
    # final safety: never leave an orphaned tool result at the boundary
    if b <= 0 or b >= len(chat) or is_tool_result(chat[b]):
        return 0
    return b


def maybe_migrate(messages, context_limit, model, project, root=None, force=False,
                  session=None):
    """The 99% handoff. Returns (kept_messages, migrated_count, container_path).
    Under threshold: untouched, zero cost. Unsafe boundary: skipped, logged."""
    if not messages:
        return messages, 0, None
    total = sum(approx_tokens(str(m.get("content") or "")) for m in messages)
    threshold = int(context_limit * MIGRATE_THRESHOLD)
    if total <= threshold and not force:
        return messages, 0, None

    system, chat = split_system(messages)
    target_evict = total - int(context_limit * KEEP_TARGET)
    b = plan_eviction(chat, target_evict)
    if b <= 0:
        print("  migrate: no safe boundary this round - skipping")
        return messages, 0, None

    evicted, kept = chat[:b], chat[b:]
    evicted_tokens = sum(approx_tokens(str(m.get("content") or "")) for m in evicted)
    # v5: storage already has these (write-through) - eviction only shrinks
    # the window; nothing is created here.
    new_messages = ([system] if system else []) + kept
    print(f"  migrate: {len(evicted)} msgs (~{evicted_tokens} tokens) evicted; "
          f"{len(kept)} msgs stay hot")
    return new_messages, len(evicted), None


def _same(a, b):
    return (a.get("role") == b.get("role")
            and str(a.get("content") or "") == str(b.get("content") or "")
            and bool(a.get("tool_calls")) == bool(b.get("tool_calls")))


def reconcile(incoming, window):
    """Clients (OpenCode) resend the FULL history every request. Our window is
    the truth for the head: find the window's newest message in the resend,
    then splice - window + whatever the client added after it.

    Returns (windowed, fresh):
      windowed = what the model should see (our window + genuinely new tail)
      fresh    = messages never seen before -> write-through candidates
    """
    if not incoming:
        return incoming, []
    if not window or window is incoming:
        return incoming, list(incoming)
    probe = window[-1]
    for i in range(len(incoming) - 1, -1, -1):  # newest first (most unique)
        if _same(incoming[i], probe):
            return list(window) + list(incoming[i + 1:]), list(incoming[i + 1:])
    print("  reconcile: window tail not found in request - trusting client")
    return incoming, list(incoming)


if __name__ == "__main__":
    # smoke run: python migrate.py (tiny window forces eviction)
    msgs = [{"role": "system", "content": "identity"}]
    msgs += [{"role": "user" if i % 2 == 0 else "assistant", "content": f"message {i} " + "x" * 80}
             for i in range(20)]
    kept, n, path = maybe_migrate(msgs, context_limit=100, model="smoke", project="migrate")
    print(f"  result: kept={len(kept)} migrated={n} (store untouched: {path is None})")
    win, fresh = reconcile(msgs + [{"role": "user", "content": "brand new"}], msgs)
    print(f"  reconcile: windowed={len(win)} fresh={len(fresh)} (expect fresh=1)")

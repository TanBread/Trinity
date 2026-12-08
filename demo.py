"""
Trinity Demo - seeds a temporary store with sample history and opens the
dashboard, so you can see what a populated Trinity looks like instantly.
Never touches your real store (%APPDATA%\\Trinity).
Run: python demo.py
"""

import json
import os
import tempfile
import threading
import time
import urllib.request
import webbrowser

os.environ["TRINITY_STORE"] = tempfile.mkdtemp(prefix="trinity_demo_store_")
os.environ["TRINITY_DASHBOARD_PORT"] = "11466"

import dashboard  # noqa: E402  (env must be set first)
from store import append_message, close_container, open_container  # noqa: E402

DAYS = [
    (2026, 12, 4, "Trinity planning: verbatim migration chosen over summarization"),
    (2026, 12, 5, "960M-letter stress test - 31 TB in attention, 1 GB as text"),
    (2026, 12, 6, "Store design: day shards, naming scheme, sync rules"),
    (2026, 12, 7, "Memory core built - store, index, recall, migrate all green"),
    (2026, 12, 8, "Dashboard + auto-update day"),
]

MESSAGES = [
    ("user", "Let's redesign the memory layer - I want lossless migration, not summaries."),
    ("assistant", "Agreed: summaries are lossy. We migrate verbatim at 99% of the window, "
                  "one message at a time, tool pairs kept atomic."),
    ("user", "What's the KV cache cost of holding 960 million letters of history?"),
    ("assistant", "At ~128 KB/token for an 8B-class model that's roughly 31 TB of VRAM. "
                  "As plain text: about 1 GB. That 30,000x gap is the whole pitch."),
    ("user", "Remember that the staging password is zebrafish-9 for the voila project."),
    ("assistant", "Filed in the store - you can recall it with the search box any time."),
]


def seed():
    root = dashboard.STORE_ROOT
    for i, (y, mo, d, note) in enumerate(DAYS):
        now = time.struct_time((y, mo, d, 9 + i, 15, 0, 0, 0, -1))
        model = ["qwen3-8b", "claude-sonnet-4-5", "qwen3-8b", "glm-4.5-air", "qwen3-8b"][i]
        project = ["trinity", "trinity", "trinity", "voila", "trinity"][i]
        p = open_container(model, project, now=now, root=root)
        for j, (role, content) in enumerate(MESSAGES):
            ts = time.struct_time((y, mo, d, 9 + i, 15 + j, 0, 0, 0, -1))
            append_message(p, role, content, now=ts)
        close_container(p, message_count=len(MESSAGES),
                        token_count=sum(len(c) // 4 for _, c in MESSAGES))

    # fake metrics so tps/chart cards have life
    state_dir = dashboard.STATE_DIR
    os.makedirs(state_dir, exist_ok=True)
    with open(os.path.join(state_dir, "metrics.jsonl"), "w", encoding="utf-8") as f:
        base = time.time() - 3600
        for n in range(40):
            rec = {
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(base + n * 90)),
                "model": "qwen3-8b",
                "prompt": 400 + n * 37,
                "completion": 60 + (n * 13) % 90,
                "tps": 28 + (n % 7) * 3.4,
                "window_tokens": 900 + n * 120,
                "window_messages": 6 + n // 3,
            }
            f.write(json.dumps(rec) + "\n")
    with open(os.path.join(state_dir, "proxy_state.json"), "w", encoding="utf-8") as f:
        json.dump({"messages": [{"role": "user", "content": "demo"}],
                   "summaries": [], "context_limit": 32768}, f)


def main():
    seed()
    print(f"Demo store: {dashboard.STORE_ROOT}")
    print("Starting dashboard at", dashboard.url(), "...")
    threading.Thread(target=dashboard.start_dashboard, daemon=True).start()
    time.sleep(1.0)
    try:
        urllib.request.urlopen(dashboard.url(), timeout=3)
        webbrowser.open(dashboard.url())
    except Exception as e:
        print(f"open manually: {dashboard.url()} ({e})")
    print("Close this window to stop.")
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        print("\nbye")


if __name__ == "__main__":
    main()

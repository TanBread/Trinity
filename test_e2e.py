"""
End-to-end: fake Ollama + the REAL proxy + the memory path.
Proves the whole loop: request flows through, store overview is injected
exactly once, migration fires at 99% (window shrinks, verbatim lands in the
store), and reconcile handles full-history resends without growth.
Run: python test_e2e.py
"""

import json
import os
import tempfile
import threading
import time
import urllib.request
from http.server import HTTPServer, BaseHTTPRequestHandler

# isolate store + state BEFORE importing proxy/migrate
E2E_ROOT = tempfile.mkdtemp(prefix="trinity_e2e_store_")
E2E_STATE = tempfile.mkdtemp(prefix="trinity_e2e_state_")
os.environ["TRINITY_STORE"] = E2E_ROOT
os.environ["TRINITY_MEMORY"] = "1"
# own port: ephemeral (0) - Windows excluded-port ranges break fixed high ports,
# and the OpenCode plugin may be running a REAL proxy on 11435
TEST_PORT = 0

import migrate
import proxy
from store import append_fresh, iter_store_files, list_days


class FakeOllama(BaseHTTPRequestHandler):
    last_request = None

    def log_message(self, *a):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        FakeOllama.last_request = json.loads(self.rfile.read(length))
        resp = json.dumps({"message": {"role": "assistant", "content": "ok"}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(resp)


def post(payload, headers=None):
    req = urllib.request.Request(
        f"http://127.0.0.1:{TEST_PORT}/v1/chat/completions",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())


def overview_count(messages):
    return sum(1 for m in messages if "[Trinity store]" in str(m.get("content", "")))


def test_e2e():
    # fake Ollama on an ephemeral port - the REAL Ollama may own 11434,
    # and Windows refuses a conflicting bind (WinError10013)
    ollama = HTTPServer(("127.0.0.1", 0), FakeOllama)
    proxy.OLLAMA_URL = f"http://127.0.0.1:{ollama.server_address[1]}"
    threading.Thread(target=ollama.serve_forever, daemon=True).start()

    # the real proxy, small window (forces migration), state in temp
    proxy.STATE_DIR = E2E_STATE
    proxy.STATE_FILE = os.path.join(E2E_STATE, "proxy_state.json")
    proxy.SUMMARY_DIR = os.path.join(E2E_STATE, "summaries")
    proxy.conversation_state["context_limit"] = 200
    proxy.conversation_state["messages"] = []
    global TEST_PORT
    p = HTTPServer(("127.0.0.1", TEST_PORT), proxy.ProxyHandler)
    TEST_PORT = p.server_address[1]  # the OS-assigned free port
    threading.Thread(target=p.serve_forever, daemon=True).start()
    time.sleep(0.2)

    # seed the store so the overview has something to show (write-through style)
    append_fresh("e2e-model", "e2e",
                 [{"role": "user", "content": "The magic word is xylophone-7."}],
                 root=E2E_ROOT)

    # --- request 1: plain pass-through + overview injection ---
    r1 = post({"model": "fake", "messages": [{"role": "user", "content": "hello"}],
               "stream": False})
    assert r1["choices"][0]["message"]["content"] == "ok"
    sent1 = FakeOllama.last_request["messages"]
    assert overview_count(sent1) == 1, f"overview missing/duplicated: {sent1}"
    print("  e2e pass-through: OK (200 + overview injected once)")

    # --- request 2: 750-token history vs 200-token window -> migration ---
    big = [{"role": "system", "content": "identity"}]
    big += [{"role": "user" if i % 2 == 0 else "assistant",
             "content": f"msg {i} " + "z" * 100} for i in range(30)]
    r2 = post({"model": "fake", "messages": big, "stream": False},
              headers={"X-Trinity-Session": "sess-42",
                       "X-Trinity-Project": "voila",
                       "X-Trinity-Kind": "primary"})
    assert r2["choices"][0]["message"]["content"] == "ok"
    sent2 = FakeOllama.last_request["messages"]
    assert len(sent2) < len(big), f"window did not shrink: {len(sent2)} vs {len(big)}"
    assert overview_count(sent2) == 1

    days = list_days(E2E_ROOT)
    assert days, "write-through created no day shard"
    files = list(iter_store_files(E2E_ROOT))
    assert len(files) >= 2, f"seed + write-through files expected: {files}"
    # write-through: the fake model's day.md holds the new messages, project-stamped
    fake_files = [p for d, m, p in files if m == "fake"]
    assert fake_files, files
    from store import read_messages
    written = read_messages(fake_files[0])
    assert any("msg 0" in m["content"] for m in written), "fresh messages not written"
    assert any(m["project"] == "voila" for m in written), "project stamp missing"
    # migration still shrank the window (eviction, no store write needed)
    print(f"  e2e write-through: OK (31 msgs -> {len(sent2)} hot, "
          f"{len(written)} written verbatim to day.md)")

    # --- request 3: full resend of our window + one new message -> reconcile ---
    window = list(proxy.conversation_state["messages"])
    resend = [dict(m) for m in window] + [{"role": "user", "content": "and one more"}]
    r3 = post({"model": "fake", "messages": resend, "stream": False})
    assert r3["choices"][0]["message"]["content"] == "ok"
    sent3 = FakeOllama.last_request["messages"]
    assert overview_count(sent3) == 1, "overview accumulated across requests"
    # window + 1 new + overview = len(window) + 2 (no history re-growth)
    assert len(sent3) <= len(window) + 2, f"history re-grew: {len(sent3)} vs {len(window)}"
    print("  e2e reconcile: OK (resent history cut, no overview accumulation)")

    p.shutdown()
    ollama.shutdown()


if __name__ == "__main__":
    test_e2e()
    print("e2e: ALL PASS")

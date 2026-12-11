"""
Tests for dashboard.py + updater.py - the read-only window.
Fixture store + fixture metrics in temp dirs; server on an ephemeral port.
Run: python test_dashboard.py
"""

import json
import os
import tempfile
import threading
import time
import urllib.request
from http.server import HTTPServer

# isolate BEFORE importing dashboard/store
DASH_ROOT = tempfile.mkdtemp(prefix="trinity_dash_store_")
DASH_STATE = tempfile.mkdtemp(prefix="trinity_dash_state_")
os.environ["TRINITY_STORE"] = DASH_ROOT

import dashboard
import index
import updater
from store import append_fresh

FIXED = time.struct_time((2026, 12, 8, 10, 30, 0, 0, 342, -1))


def seed_store():
    append_fresh("qwen3-8b", "voila", [
        {"role": "user", "content": "The launch code is zebrafish-9."},
        {"role": "assistant", "content": "Filed."},
    ], root=DASH_ROOT, now=FIXED)
    # second day
    day2 = time.struct_time((2026, 12, 7, 9, 0, 0, 0, 341, -1))
    append_fresh("claude", "voila", [
        {"role": "user", "content": "yesterday's note about gamma calibration"},
    ], root=DASH_ROOT, now=day2)


def seed_state_and_metrics():
    with open(os.path.join(DASH_STATE, "proxy_state.json"), "w") as f:
        json.dump({"messages": [{"role": "user", "content": "x" * 400}],
                   "summaries": [], "context_limit": 4096}, f)
    with open(os.path.join(DASH_STATE, "metrics.jsonl"), "w") as f:
        today = time.strftime("%Y-%m-%dT%H:%M:%S")
        f.write(json.dumps({"ts": today, "model": "m", "prompt": 300, "completion": 50,
                            "tps": 42.0, "window_tokens": 100, "window_messages": 3,
                            "user_words": 42}) + "\n")
        f.write(json.dumps({"ts": today, "model": "m", "prompt": 200, "completion": 60,
                            "tps": 38.5, "window_tokens": 120, "window_messages": 4}) + "\n")


def get(url):
    with urllib.request.urlopen(url, timeout=10) as r:
        return r.status, r.read()


def test_stats_payload():
    payload = dashboard.stats()
    s, w, m, r = payload["store"], payload["window"], payload["metrics"], payload["ram"]
    assert s["total_tokens"] == 18, s["total_tokens"]   # parse-based: 7+1+10
    assert s["sessions"] == 2 and s["days"] == 2, s
    assert s["projects"] == [], s["projects"]           # new scheme: no filename projects
    assert s["by_model"] == {"qwen3-8b": 8, "claude": 10}, s["by_model"]
    assert len(s["by_day"]) == 2 and "2026-12-08" in s["by_day"]
    assert w["limit"] == 4096 and w["tokens"] == 120, w       # freshest = last metrics record
    assert len(w["preview"]) == 1 and w["preview"][0]["role"] == "user", w
    assert w["summaries"]["count"] == 0, w
    assert len(w["series"]) == 2, w["series"]                 # both metrics records
    assert m["tps_last"] == 38.5, m
    assert abs(m["tps_avg"] - 40.25) < 0.06, m["tps_avg"]
    assert m["today_tokens"] == 610, m["today_tokens"]
    assert isinstance(m["today_hourly"], dict) and m["today_hourly"], m
    assert "tokens" in m["last_hour"] and "tps_avg" in m["last_hour"], m["last_hour"]
    # v4 General-tile stats
    assert m["user_words_avg"] == 42, m["user_words_avg"]
    assert m["usage"]["days"] == 1 and m["usage"]["avg_day"] == 610, m["usage"]
    assert m["usage"]["avg_week"] == 4270 and m["usage"]["avg_month"] == 18300, m["usage"]
    assert m["tps_avg_24h"] is not None, m
    assert m["by_model_usage"] == {"m": 610}, m["by_model_usage"]
    assert w["words"] == 1, w["words"]  # "x"*400 splits into a single word
    # rolling 24h hourly buckets for the graph panels
    assert len(m["hourly_24h"]) == 24, len(m["hourly_24h"])
    assert sum(x["tok"] for x in m["hourly_24h"]) == 610, m["hourly_24h"]
    assert all("h" in x and "tps" in x for x in m["hourly_24h"])
    assert r["store_kv_bytes"] == 18 * dashboard.KV_BYTES_PER_TOKEN
    assert r["text_bytes"] == 120 * 4
    print("  stats: OK (store/window/metrics/ram all computed)")


def test_search_hits():
    hits = dashboard.search("zebrafish-9")
    assert hits and "zebrafish-9" in hits[0]["text"], hits
    assert dashboard.search("") == []
    print("  search: OK (BM25 hit + empty query)")


def test_server_endpoints():
    srv = HTTPServer(("127.0.0.1", 0), dashboard.DashboardHandler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"

    status, body = get(base + "/")
    assert status == 200 and b"Three tiers" in body and b"last 30 days" in body
    assert b'class="kpis"' in body and b'hdr-search' in body and b">Words<" in body
    assert b"KV rent avoided" not in body, "old layout should be gone"
    assert b"cdn." not in body.lower(), "must be fully offline (no CDN)"

    status, body = get(base + "/api/stats")
    data = json.loads(body)
    assert data["store"]["total_tokens"] == 18
    assert data["paths"]["store"] == DASH_ROOT

    status, body = get(base + "/api/search?q=zebrafish-9")
    assert json.loads(body), "endpoint search failed"

    status, _ = get(base + "/api/update")
    assert status == 200  # offline-safe: mode git/offline/no-git all fine

    srv.shutdown()
    print("  server: OK (/ serves UI, stats/search/update endpoints respond)")


def test_updater_local():
    sha = updater.local_sha()
    assert sha is None or len(sha) >= 7, sha
    res = updater.check(force=True)
    assert res["mode"] in ("git", "no-git", "offline"), res
    print(f"  updater: OK (mode={res['mode']}, local={res.get('local')})")


if __name__ == "__main__":
    seed_store()
    seed_state_and_metrics()
    # point dashboard + index at the fixtures (STATE_DIR/DB_PATH are not env-switchable)
    dashboard.STATE_DIR = DASH_STATE
    index.DB_PATH = os.path.join(DASH_STATE, "dash_test.db")
    index.index_new(DASH_ROOT, index.DB_PATH)
    dashboard._stats_cache["ts"] = 0.0
    dashboard._health_cache["ts"] = 0.0
    dashboard._health_cache["ollama"] = None
    test_stats_payload()
    test_search_hits()
    test_server_endpoints()
    test_updater_local()
    print("dashboard: ALL PASS")

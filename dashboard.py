"""Trinity stats API - the data source for gui.py (the native
window). Stdlib http.server on port 11436; serves /api/* only (web UI
purged). Runs inside proxy.py automatically, or standalone."""

import json
import os
import re
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from http.server import HTTPServer, BaseHTTPRequestHandler

import index
import updater
from store import (STATE_DIR, STORE_ROOT, file_tokens, iter_store_files,
                   list_days)

DASHBOARD_PORT = int(os.environ.get("TRINITY_DASHBOARD_PORT", "11436"))
KV_BYTES_PER_TOKEN = 128 * 1024   # 8B-class fp16 - the pitch number
TEXT_BYTES_PER_TOKEN = 4
_stats_cache = {"ts": 0.0, "data": None}
_health_cache = {"ts": 0.0, "ollama": None}


def url():
    return f"http://127.0.0.1:{DASHBOARD_PORT}"


def _fmt_tokens(n):
    if n >= 1_000_000_000:
        return f"{n / 1_000_000_000:.2f}B"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}k"
    return str(n)


def _fmt_bytes(b):
    if b >= 1024 ** 4:
        return f"{b / 1024 ** 4:.2f} TB"
    if b >= 1024 ** 3:
        return f"{b / 1024 ** 3:.2f} GB"
    if b >= 1024 ** 2:
        return f"{b / 1024 ** 2:.1f} MB"
    if b >= 1024:
        return f"{b / 1024:.1f} KB"
    return f"{b} B"


def _footer_tokens(path):
    """Read only the last bytes of a container - its footer counts."""
    try:
        with open(path, "rb") as f:
            f.seek(max(0, os.path.getsize(path) - 256))
            tail = f.read().decode("utf-8", "ignore")
    except OSError:
        return 0
    m = re.search(r"tokens:\s*(\d+)", tail)
    return int(m.group(1)) if m else 0


def store_stats():
    root = STORE_ROOT
    total_bytes = total_tokens = sessions = 0
    projects = set()
    by_day = {}
    by_project = {}
    by_model = {}
    recent = []
    days = list_days(root)
    for day, model, path in iter_store_files(root):
        try:
            size = os.path.getsize(path)
        except OSError:
            continue
        tok = file_tokens(path)
        total_bytes += size
        total_tokens += tok
        sessions += 1
        fname = os.path.basename(path)
        if model == "":  # legacy flat container: HHMMSS_model_project.md
            parts = fname[:-3].split("_", 2)
            mname = parts[1] if len(parts) >= 3 else "unknown"
            proj = parts[2] if len(parts) >= 3 else "unknown"
            label = parts[0] if parts else fname
            projects.add(proj)
            by_project[proj] = by_project.get(proj, 0) + tok
        else:            # new scheme: day/model/day.md | compacts.md
            mname, proj, label = model, "", fname
        by_model[mname] = by_model.get(mname, 0) + tok
        d = by_day.setdefault(day, {"tokens": 0, "bytes": 0, "sessions": 0})
        d["tokens"] += tok
        d["bytes"] += size
        d["sessions"] += 1
        recent.append({"day": day, "label": label, "model": mname,
                       "project": proj, "tokens": tok, "bytes": size})
    recent.sort(key=lambda r: (r["day"], r["label"], r["model"]), reverse=True)
    extra_bytes = 0
    for f in ("trinity_index.db", "proxy_state.json", "metrics.jsonl"):
        p = os.path.join(STATE_DIR, f)
        if os.path.exists(p):
            extra_bytes += os.path.getsize(p)

    return {
        "total_tokens": total_tokens,
        "total_bytes": total_bytes,
        "extra_bytes": extra_bytes,
        "sessions": sessions,
        "days": len(days),
        "projects": sorted(projects),
        "by_day": {d: by_day[d] for d in sorted(by_day)[-30:]},
        "by_project": dict(sorted(by_project.items(), key=lambda kv: -kv[1])),
        "by_model": dict(sorted(by_model.items(), key=lambda kv: -kv[1])),
        "recent": recent[:20],
    }


def window_stats():
    """Live window: freshest metrics record wins; state file is the fallback."""
    tokens = messages = limit = words = 0
    preview = []
    summaries = {"count": 0, "tokens": 0}
    path = os.path.join(STATE_DIR, "proxy_state.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        msgs = data.get("messages", [])
        tokens = sum(len(str(m.get("content") or "")) // 4 for m in msgs)
        words = sum(len(str(m.get("content") or "").split()) for m in msgs)
        messages = len(msgs)
        limit = data.get("context_limit", 65536)
        sums = data.get("summaries", [])
        summaries = {"count": len(sums),
                     "tokens": sum(len(str(s)) // 4 for s in sums)}
        for m in msgs[-12:]:
            text = " ".join(str(m.get("content") or "").split())[:220]
            if not text and m.get("tool_calls"):
                text = "[tool calls]"
            preview.append({"role": m.get("role", "?"), "text": text})
    except (OSError, json.JSONDecodeError):
        pass
    recs = _read_metrics(cap=80)
    series = [r.get("window_tokens", 0) for r in recs if r.get("window_tokens")]
    if recs:
        last = recs[-1]
        if last.get("window_tokens"):
            tokens = last["window_tokens"]
            messages = last.get("window_messages", messages)
    return {"tokens": tokens, "messages": messages, "limit": limit or 65536,
            "words": words,
            "summaries": summaries, "preview": preview, "series": series}


def _read_metrics(cap=1000):
    path = os.path.join(STATE_DIR, "metrics.jsonl")
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.readlines()
    except OSError:
        return []
    out = []
    for line in lines[-cap:]:
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def metrics_stats():
    recs = _read_metrics()
    now = datetime.now()
    today = now.strftime("%Y-%m-%d")
    today_recs = [r for r in recs if str(r.get("ts", "")).startswith(today)]
    today_tokens = sum(r.get("prompt", 0) + r.get("completion", 0) for r in today_recs)
    total_tokens = sum(r.get("prompt", 0) + r.get("completion", 0) for r in recs)
    tps_values = [r["tps"] for r in recs if r.get("tps")]

    # hourly buckets for today (the little graph under tokens today)
    hourly = {}
    for r in today_recs:
        ts = str(r.get("ts", ""))
        hour = ts[11:13] if len(ts) >= 13 else "00"
        hourly[hour] = hourly.get(hour, 0) + r.get("prompt", 0) + r.get("completion", 0)

    # last 60 minutes: tokens + average tps "over that hour"
    cutoff = (now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S")
    hour_recs = [r for r in recs if str(r.get("ts", "")) >= cutoff]
    hour_tokens = sum(r.get("prompt", 0) + r.get("completion", 0) for r in hour_recs)
    hour_tps = [r["tps"] for r in hour_recs if r.get("tps")]

    # usage aggregates: daily / weekly / monthly, per-hour, per-model
    dates = {str(r.get("ts", ""))[:10] for r in recs if r.get("ts")}
    usage_days = len(dates)
    avg_day = round(total_tokens / usage_days) if usage_days else 0

    cut24 = (now - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%S")
    recs24 = [r for r in recs if str(r.get("ts", "")) >= cut24]
    tokens24 = sum(r.get("prompt", 0) + r.get("completion", 0) for r in recs24)
    tps24 = [r["tps"] for r in recs24 if r.get("tps")]
    active_hours24 = len({str(r.get("ts", ""))[11:13] for r in recs24 if r.get("ts")})

    by_model_usage = {}
    for r in recs:
        key = r.get("model") or "unknown"
        by_model_usage[key] = (by_model_usage.get(key, 0)
                               + r.get("prompt", 0) + r.get("completion", 0))
    by_model_usage = dict(sorted(by_model_usage.items(), key=lambda kv: -kv[1]))

    user_words = [r["user_words"] for r in recs if r.get("user_words")]

    # rolling last-24h hourly buckets (tokens + avg tps per hour)
    slots = {}
    for r in recs:
        ts = str(r.get("ts", ""))
        if ts < cut24:
            continue
        b = slots.setdefault(ts[:13], {"tok": 0, "tps": []})
        b["tok"] += r.get("prompt", 0) + r.get("completion", 0)
        if r.get("tps"):
            b["tps"].append(r["tps"])
    base = now.replace(minute=0, second=0, microsecond=0)
    hourly_24h = []
    for i in range(23, -1, -1):
        k = base - timedelta(hours=i)
        b = slots.get(k.strftime("%Y-%m-%dT%H"), {"tok": 0, "tps": []})
        hourly_24h.append({
            "h": k.strftime("%H"),
            "label": k.strftime("%m-%d %H"),
            "tok": b["tok"],
            "tps": round(sum(b["tps"]) / len(b["tps"]), 1) if b["tps"] else None,
        })

    return {
        "requests": len(recs),
        "today_tokens": today_tokens,
        "total_tokens": total_tokens,
        "tps_last": tps_values[-1] if tps_values else None,
        "tps_avg": round(sum(tps_values[-50:]) / len(tps_values[-50:]), 1) if tps_values else None,
        "tps_avg_24h": round(sum(tps24) / len(tps24), 1) if tps24 else None,
        "tps_series": tps_values[-80:],
        "total_prompt": sum(r.get("prompt", 0) for r in recs),
        "total_completion": sum(r.get("completion", 0) for r in recs),
        "today_hourly": hourly,
        "last_hour": {
            "tokens": hour_tokens,
            "tps_avg": round(sum(hour_tps) / len(hour_tps), 1) if hour_tps else None,
            "records": len(hour_recs),
        },
        "usage": {
            "days": usage_days,
            "avg_day": avg_day,
            "avg_week": avg_day * 7,
            "avg_month": avg_day * 30,
            "tokens_24h": tokens24,
            "tok_per_hour": round(tokens24 / active_hours24) if active_hours24 else None,
            "active_hours_24h": active_hours24,
        },
        "by_model_usage": by_model_usage,
        "user_words_avg": round(sum(user_words) / len(user_words)) if user_words else None,
        "hourly_24h": hourly_24h,
    }


def health():
    now = time.time()
    if now - _health_cache["ts"] > 10:
        try:
            urllib.request.urlopen("http://localhost:11434/api/tags", timeout=1)
            _health_cache["ollama"] = True
        except Exception:
            _health_cache["ollama"] = False
        _health_cache["ts"] = now
    return {"ollama": _health_cache["ollama"]}


def stats():
    now = time.time()
    if now - _stats_cache["ts"] < 3 and _stats_cache["data"]:
        return _stats_cache["data"]
    store = store_stats()
    window = window_stats()
    metrics = metrics_stats()
    payload = {
        "store": store,
        "window": window,
        "metrics": metrics,
        "health": health(),
        "paths": {"store": STORE_ROOT, "state": STATE_DIR},
        "ram": {
            "text_bytes": window["tokens"] * TEXT_BYTES_PER_TOKEN,
            "kv_bytes": window["tokens"] * KV_BYTES_PER_TOKEN,
            "store_kv_bytes": store["total_tokens"] * KV_BYTES_PER_TOKEN,
        },
    }
    _stats_cache["data"] = payload
    _stats_cache["ts"] = now
    return payload


def search(q, limit=8):
    if not q.strip():
        return []
    conn = index.connect()
    try:
        return index.search(conn, q, limit=limit)
    finally:
        conn.close()


def fmt_tokens(n):
    return _fmt_tokens(n)


def fmt_bytes(b):
    return _fmt_bytes(b)


class DashboardHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/":
            body = b"Trinity stats API - launch the GUI (Trinity GUI.bat) for the interface."
            self._send(200, body, "text/plain; charset=utf-8")
        elif parsed.path == "/api/stats":
            self._send(200, stats())
        elif parsed.path == "/api/search":
            q = urllib.parse.parse_qs(parsed.query).get("q", [""])[0]
            self._send(200, search(q))
        elif parsed.path == "/api/update":
            force = "force=1" in parsed.query
            self._send(200, updater.check(force=force))
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        if self.path == "/api/update/apply":
            self._send(200, updater.apply())
        else:
            self._send(404, {"error": "not found"})


def start_dashboard(port=None):
    server = HTTPServer(("127.0.0.1", port or DASHBOARD_PORT), DashboardHandler)
    print(f"Stats API: {url() if port is None else f'http://127.0.0.1:{port}'}")
    server.serve_forever()


if __name__ == "__main__":
    print("Trinity dashboard — close this window to stop.")
    start_dashboard()

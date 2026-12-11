"""
Trinity Dashboard - the read-only window into the store.
Web UI on port 11436 (stdlib http.server, no deps, no CDN - fully offline).
Layout: search-in-header, 3 KPIs (memory / tokens-today+hourly / storage),
tokens-per-day chart, tokens-by-model percentage bars.
Run standalone: python dashboard.py   (proxy.py starts it automatically)
"""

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


HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Trinity — Three tiers. One memory.</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  :root {
    --bg: #0c0c0d; --panel: #161618; --line: #26262a;
    --text: #ececec; --dim: #8a8a92; --yellow: #f2c94c; --blue: #8ec9ff;
    --good: #3ddc84; --bad: #ff5c7a;
    --hot: #ff6b4a; --warm: #ffb84d; --cool: #4da3ff;
    --kv: #380012; --ram: #045a6e; --store: #003826;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { background: var(--bg); color: var(--text);
    font: 14px/1.45 -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
    padding: 18px 22px 36px; }

  header { display: flex; align-items: center; gap: 18px; margin-bottom: 16px; flex-wrap: wrap; }
  .brand { display: flex; align-items: center; gap: 14px; }
  .logo { display: flex; flex-direction: column; gap: 3px; }
  .logo i { display: block; width: 30px; border-radius: 2px; }
  .logo i:nth-child(1) { background: var(--kv); height: 7px; }
  .logo i:nth-child(2) { background: var(--ram); height: 7px; width: 22px; }
  .logo i:nth-child(3) { background: var(--store); height: 7px; width: 14px; }
  h1 { font-size: 22px; letter-spacing: .5px; }
  .sub { color: var(--dim); font-size: 13px; }
  .hdr-search { flex: 1; display: flex; gap: 8px; max-width: 560px;
    min-width: 260px; margin: 0 auto; }
  .hdr-search input { flex: 1; background: #101012; border: 1px solid var(--line);
    color: var(--text); border-radius: 8px; padding: 10px 14px; font-size: 14px; outline: none; }
  .hdr-search input:focus { border-color: var(--cool); }
  .health { margin-left: auto; }
  .dot { width: 9px; height: 9px; border-radius: 50%; background: var(--good);
    display: inline-block; margin-right: 6px; box-shadow: 0 0 8px var(--good); }
  .dot.off { background: var(--bad); box-shadow: 0 0 8px var(--bad); }

  button { background: var(--cool); color: #06101f; border: 0; border-radius: 8px;
    padding: 9px 15px; font-weight: 700; cursor: pointer; font-size: 13px; }
  button.ghost { background: transparent; color: var(--cool); border: 1px solid var(--cool); }
  button:disabled { opacity: .5; cursor: default; }

  #banner { display: none; margin-bottom: 14px; padding: 12px 16px; border-radius: 10px;
    background: #1c2a44; border: 1px solid #2c4370;
    align-items: center; gap: 12px; flex-wrap: wrap; }
  #banner.show { display: flex; }

  .kpis { display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 12px; }
  .kpi { background: var(--panel); border: 1px solid var(--line); border-radius: 10px;
    padding: 14px 18px 16px; }
  .kpi .label { color: var(--dim); font-size: 11px; text-transform: uppercase;
    letter-spacing: 1.1px; margin-bottom: 8px; }
  .kpi .value { font-size: 34px; font-weight: 800; letter-spacing: -.5px; line-height: 1.1; }
  .kpi .value small { font-size: 14px; font-weight: 600; color: var(--dim); }
  .kpi .foot { color: var(--dim); font-size: 12px; margin-top: 6px; }
  .kpi.accent-hot { border-top: 2px solid var(--hot); }
  .kpi.accent-warm { border-top: 2px solid var(--warm); }
  .kpi.accent-cool { border-top: 2px solid var(--cool); }
  .kpi.accent-kv { border-top: 2px solid #c23a58; }
  .kpi.accent-ram { border-top: 2px solid #22a3c4; }
  .kpi.accent-store { border-top: 2px solid #1fb57e; }

  .minibars { display: flex; gap: 2px; align-items: flex-end; height: 34px; margin-top: 10px; }
  .minibars i { flex: 1; background: var(--warm); min-height: 2px; border-radius: 2px; opacity: .9; }
  .minibars i.now { background: var(--blue); }

  .panel { background: var(--panel); border: 1px solid var(--line); border-radius: 12px;
    padding: 16px 18px; margin-top: 14px; }
  .panel h3 { font-size: 12.5px; color: #b9b9c0; font-weight: 600; margin-bottom: 14px; }

  .chart { display: flex; align-items: flex-end; gap: 8px; height: 150px;
    position: relative; }
  .chart .col { flex: 1; display: flex; flex-direction: column; align-items: center;
    gap: 6px; height: 100%; justify-content: flex-end; min-width: 0; }
  .chart .col i { display: block; width: 100%; border-radius: 4px 4px 0 0;
    background: var(--yellow); min-height: 0; }
  .chart .col.today i { background: var(--blue); }
  .chart .col span { font-size: 10px; color: var(--dim); white-space: nowrap; }
  .chart .col b { font-size: 10.5px; color: var(--text); font-weight: 600; }
  .chartavg { position: absolute; left: 0; right: 0; border-top: 2px dashed var(--blue);
    pointer-events: none; }
  .chartavg b { position: absolute; right: 2px; top: -17px; font-size: 10.5px;
    color: var(--blue); font-weight: 600; }
  .pfoot { color: var(--dim); font-size: 11.5px; margin-top: 10px; }
  .mini-rows .mrow { display: flex; justify-content: space-between; gap: 8px;
    font-size: 12.5px; padding: 4px 0; border-bottom: 1px solid #1e1e22; }
  .mini-rows .mrow:last-child { border-bottom: 0; }
  .mini-rows .mrow .mn { color: var(--dim); overflow: hidden;
    text-overflow: ellipsis; white-space: nowrap; }
  .mini-rows .mrow b { font-variant-numeric: tabular-nums; font-weight: 600;
    white-space: nowrap; }
  .mini-rows .mrow span { color: var(--dim); font-size: 11px; margin-left: 6px; }

  .hbars .hrow { display: grid; grid-template-columns: 140px 1fr 145px; gap: 12px;
    align-items: center; padding: 8px 0; font-size: 13px; }
  .hbars .hrow .name { color: var(--dim); overflow: hidden; text-overflow: ellipsis;
    white-space: nowrap; }
  .hbars .track { background: #101012; border-radius: 6px; height: 18px; position: relative; }
  .hbars .track i { position: absolute; left: 0; top: 0; bottom: 0; border-radius: 6px;
    background: var(--blue); min-width: 2px; transition: width .5s; }
  .hbars .num { text-align: right; font-variant-numeric: tabular-nums; }
  .hbars .num b { font-size: 15px; }
  .hbars .num span { color: var(--dim); font-size: 11.5px; margin-left: 6px; }

  .hit { border-left: 3px solid var(--cool); padding: 8px 12px; margin-top: 8px;
    background: #101012; border-radius: 0 8px 8px 0; }
  .hit .meta { font-size: 11px; color: var(--dim); margin-bottom: 3px; }
  .hit .meta b { color: var(--warm); font-weight: 600; }
  .hit .txt { font-size: 13px; }
  .empty { color: var(--dim); font-size: 13px; padding: 8px 0; }

  .tabs { display: flex; gap: 8px; margin-bottom: 14px; flex-wrap: wrap; }
  .row2 { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; }
  .row2 .panel { margin-top: 14px; }
  @media (max-width: 900px) { .row2 { grid-template-columns: 1fr; } }
  .tab { background: var(--panel); border: 1px solid var(--line); border-radius: 8px;
    padding: 9px 20px; font-size: 13px; font-weight: 600; color: var(--dim);
    cursor: pointer; user-select: none; transition: border-color .15s, color .15s; }
  .tab:hover { border-color: #3a3a42; color: var(--text); }
  .tab.active { background: #20202a; color: var(--text); border-color: var(--cool);
    box-shadow: inset 0 -2px 0 var(--cool); }
  .tab[data-tab="kv"].active { background: var(--kv); border-color: #7a2038;
    box-shadow: inset 0 -2px 0 #c23a58; }
  .tab[data-tab="ram"].active { background: var(--ram); border-color: #0a7d96;
    box-shadow: inset 0 -2px 0 #22a3c4; }
  .tab[data-tab="storage"].active { background: var(--store); border-color: #0a6b4a;
    box-shadow: inset 0 -2px 0 #1fb57e; }
  section.tabpane { display: none; }
  section.tabpane.show { display: block; animation: drop .18s ease-out; }
  @keyframes drop { from { opacity: 0; transform: translateY(-7px); }
    to { opacity: 1; transform: none; } }

  .bar { height: 12px; background: #101012; border-radius: 7px; margin: 14px 0 6px;
    position: relative; overflow: hidden; }
  .bar i { position: absolute; left: 0; top: 0; bottom: 0; border-radius: 7px;
    background: linear-gradient(90deg, var(--kv), var(--hot)); transition: width .5s; }
  .statrows .srow { display: flex; justify-content: space-between; padding: 10px 0;
    border-bottom: 1px solid #1e1e22; font-size: 13.5px; }
  .statrows .srow:last-child { border-bottom: 0; }
  .statrows .srow span { color: var(--dim); }
  .statrows .srow b { font-variant-numeric: tabular-nums; font-weight: 600; }
  svg.line { width: 100%; height: 140px; display: block; }
  .msgline { display: flex; gap: 12px; padding: 9px 0; border-bottom: 1px solid #1e1e22;
    font-size: 13px; align-items: baseline; }
  .msgline:last-child { border-bottom: 0; }
  .msgline .role { flex: none; width: 76px; font-size: 11px; text-transform: uppercase;
    letter-spacing: .8px; }
  .msgline .role.user { color: var(--blue); }
  .msgline .role.assistant { color: var(--yellow); }
  .msgline .role.system { color: var(--good); }
  .msgline .role.tool { color: var(--dim); }
  .msgline .snippet { color: #c9c9d1; overflow: hidden; text-overflow: ellipsis;
    white-space: nowrap; }

  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th { text-align: left; color: var(--dim); font-size: 11px; text-transform: uppercase;
    letter-spacing: 1px; padding: 6px 8px; border-bottom: 1px solid var(--line); }
  td { padding: 7px 8px; border-bottom: 1px solid #1e1e22; }
  td.num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
  .tag { background: #20202a; border: 1px solid #2f2f3a; border-radius: 999px;
    padding: 1px 8px; font-size: 11px; color: var(--blue); white-space: nowrap; }

  footer { margin-top: 20px; color: var(--dim); font-size: 12px; display: flex;
    gap: 18px; flex-wrap: wrap; align-items: center; }
  footer code { background: #101012; padding: 2px 6px; border-radius: 5px; color: var(--warm); }
</style>
</head>
<body>
<header>
  <div class="brand">
    <div class="logo"><i></i><i></i><i></i></div>
    <h1>Trinity</h1>
    <span class="sub">Three tiers. One memory.</span>
  </div>
  <div class="hdr-search">
    <input id="q" placeholder="search everything you ever said…"
           onkeydown="if(event.key==='Enter')doSearch()">
    <button class="ghost" onclick="doSearch()">Recall</button>
  </div>
  <span class="sub health"><span class="dot" id="hdot"></span><span id="health">…</span></span>
</header>

<div id="banner">
  <strong>⬆ Update available</strong>
  <span id="upmsg"></span>
  <button id="upbtn" onclick="applyUpdate()">Update now</button>
  <span id="upnote" class="sub"></span>
</div>

<div class="tabs">
  <div class="tab active" data-tab="general" onclick="switchTab('general')">General</div>
  <div class="tab" data-tab="kv" onclick="switchTab('kv')">KV cache</div>
  <div class="tab" data-tab="ram" onclick="switchTab('ram')">RAM</div>
  <div class="tab" data-tab="storage" onclick="switchTab('storage')">Storage</div>
</div>

<div class="panel" id="results" style="display:none">
  <h3>Recall results</h3>
  <div id="results-body"></div>
</div>

<section id="tab-general" class="tabpane show">
<div class="kpis">
  <div class="kpi accent-ram">
    <div class="label">Tokens in RAM</div>
    <div class="value" id="k-ram">—</div>
    <div class="foot" id="k-ram-f">—</div>
  </div>
  <div class="kpi accent-store">
    <div class="label">Tokens in storage</div>
    <div class="value" id="k-sto">—</div>
    <div class="foot" id="k-sto-f">—</div>
  </div>
  <div class="kpi accent-store">
    <div class="label">Storage</div>
    <div class="value" id="k-bytes">—</div>
    <div class="foot" id="k-bytes-f">—</div>
  </div>
  <div class="kpi accent-warm">
    <div class="label">Top models by usage</div>
    <div class="mini-rows" id="k-models">
      <div class="empty">no usage yet</div>
    </div>
  </div>
  <div class="kpi accent-ram">
    <div class="label">Words</div>
    <div class="value" id="k-words">—</div>
    <div class="foot" id="k-words-f">—</div>
  </div>
</div>

<div class="panel">
  <h3 id="h-days">Tokens per day — last 30 days</h3>
  <div class="chart" id="chart-days"></div>
  <div class="pfoot" id="f-days"></div>
</div>

<div class="panel">
  <h3 id="h-hours">Tokens per hour — last 24 hours</h3>
  <div class="chart" id="chart-hours"></div>
  <div class="pfoot" id="f-hours"></div>
</div>

<div class="panel">
  <h3 id="h-tps">Tokens per second — last 24 hours</h3>
  <div class="chart" id="chart-tps24"></div>
  <div class="pfoot" id="f-tps">tps = tokens the model writes per second while generating — its writing speed</div>
</div>
</section>

<section id="tab-kv" class="tabpane">
  <div class="panel">
    <h3>KV cache — what's hot right now</h3>
    <div class="value" style="font-size:30px;font-weight:800" id="kv-big">—</div>
    <div class="bar"><i id="kv-bar" style="width:0%"></i></div>
    <div class="statrows" id="kv-stats"></div>
  </div>
  <div class="panel">
    <h3>Window size over time — every drop is a migration</h3>
    <svg class="line" id="kv-line" viewBox="0 0 800 140" preserveAspectRatio="none"></svg>
  </div>
</section>

<section id="tab-ram" class="tabpane">
  <div class="panel">
    <h3>RAM — the text your model is holding</h3>
    <div class="statrows" id="ram-stats"></div>
  </div>
  <div class="panel">
    <h3>Window contents — live messages in memory</h3>
    <div id="ram-preview"><div class="empty">no state yet</div></div>
  </div>
</section>

<section id="tab-storage" class="tabpane">
  <div class="panel">
    <h3>Store by day</h3>
    <table>
      <thead><tr><th>Day</th><th style="text-align:right">Sessions</th>
        <th style="text-align:right">Tokens</th><th style="text-align:right">Size</th></tr></thead>
      <tbody id="tbl-days"><tr><td colspan="4" class="empty">store empty</td></tr></tbody>
    </table>
  </div>
  <div class="panel">
    <h3>Latest sessions</h3>
    <table>
      <thead><tr><th>Day</th><th>Session</th><th>Model</th><th>Project</th>
        <th style="text-align:right">Tokens</th><th style="text-align:right">Size</th></tr></thead>
      <tbody id="tbl-sessions"><tr><td colspan="6" class="empty">store empty</td></tr></tbody>
    </table>
  </div>
</section>

<footer>
  <span id="f-version">—</span>
  <span>store: <code id="f-store">—</code></span>
  <span>state: <code id="f-state">—</code></span>
  <button class="ghost" style="margin-left:auto" onclick="checkUpdate(true)">Check for updates</button>
</footer>

<script>
const $ = id => document.getElementById(id);
const fmtT = n => n >= 1e9 ? (n/1e9).toFixed(2)+"B" : n >= 1e6 ? (n/1e6).toFixed(1)+"M"
  : n >= 1e3 ? (n/1e3).toFixed(1)+"k" : String(n);
const fmtB = b => b >= 1024**4 ? (b/1024**4).toFixed(2)+" TB" : b >= 1024**3 ? (b/1024**3).toFixed(2)+" GB"
  : b >= 1024**2 ? (b/1024**2).toFixed(1)+" MB" : b >= 1024 ? (b/1024).toFixed(1)+" KB" : b+" B";
const HEX = ["#8ec9ff", "#f2c94c", "#3ddc84", "#ff6b4a", "#ffb84d", "#4da3ff"];
const rows = a => a.map(([k, v]) =>
  `<div class="srow"><span>${k}</span><b>${v}</b></div>`).join("");

function switchTab(name) {
  document.querySelectorAll(".tab").forEach(t =>
    t.classList.toggle("active", t.dataset.tab === name));
  document.querySelectorAll(".tabpane").forEach(s =>
    s.classList.toggle("show", s.id === "tab-" + name));
}

function sparkline(elID, series, color) {
  const el = $(elID);
  if (!series || series.length < 2) {
    el.innerHTML = '<text x="400" y="70" text-anchor="middle" fill="#8a8a92" font-size="13">no data yet</text>';
    return;
  }
  const W = 800, H = 140, PAD = 10;
  const max = Math.max(...series), min = Math.min(...series);
  const range = Math.max(1e-9, max - min);
  const pts = series.map((v, i) => {
    const x = (i / (series.length - 1)) * W;
    const y = H - PAD - ((v - min) / range) * (H - 2 * PAD);
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  }).join(" ");
  el.innerHTML = `<polyline points="${pts}" fill="none" stroke="${color}"
    stroke-width="2.5" stroke-linejoin="round" stroke-linecap="round"/>`;
}

async function load() {
  let d;
  try { d = await (await fetch("/api/stats")).json(); } catch(e) { return; }
  const s = d.store, m = d.metrics, w = d.window, u = m.usage || {}, ram = d.ram;

  // --- General: KPI tiles ---
  $("k-ram").innerHTML = fmtT(w.tokens) + " <small>tok</small>";
  $("k-ram-f").textContent = `${w.messages} messages · ${fmtT(w.words || 0)} words`;

  $("k-sto").innerHTML = fmtT(s.total_tokens) + " <small>tok</small>";
  $("k-sto-f").textContent = `≈${fmtT(Math.round(s.total_tokens * 0.75))} words · ${s.sessions} sessions`;

  $("k-bytes").innerHTML = fmtB(s.total_bytes + s.extra_bytes) + " <small>disk</small>";
  $("k-bytes-f").textContent = `RAM ${fmtB(ram.text_bytes)} · store ${fmtB(s.total_bytes)}`;

  // top models — compact rows in the bar
  const usageAll = m.by_model_usage || {};
  const modelEntries = Object.entries(usageAll).slice(0, 3);
  const mTotal = Object.values(usageAll).reduce((a, v) => a + v, 0) || 1;
  $("k-models").innerHTML = modelEntries.length ? modelEntries.map(([name, v]) => `
    <div class="mrow"><span class="mn" title="${escapeHtml(name)}">${escapeHtml(name)}</span>
      <b>${((v / mTotal) * 100).toFixed(1)}%<span>${fmtT(Math.round(v / (u.days || 1)))}/day</span></b></div>`
  ).join("") : '<div class="empty">no usage yet</div>';

  // words tile
  $("k-words").innerHTML = fmtT(w.words || 0) + " <small>words</small>";
  $("k-words-f").textContent = `disk ≈${fmtT(Math.round(s.total_tokens * 0.75))} · ` +
    (m.user_words_avg != null ? `avg msg ${fmtT(m.user_words_avg)} words` : "avg msg —");

  // --- Graph 1: tokens per day (30) + average line ---
  const days = Object.keys(s.by_day).sort();
  const dmax = Math.max(1, ...days.map(k => s.by_day[k].tokens));
  const bdAvg = days.length
    ? Math.round(days.reduce((a, k) => a + s.by_day[k].tokens, 0) / days.length) : 0;
  const today = new Date().toISOString().slice(0,10);
  $("chart-days").innerHTML = days.map(k => {
    const v = s.by_day[k].tokens;
    const h = Math.max(3, Math.round((v / dmax) * 100));
    return `<div class="col ${k===today?'today':''}" title="${k} — ${fmtT(v)} tokens"><b>${v?fmtT(v):''}</b>
      <i style="height:${h}%"></i><span>${k.slice(5)}</span></div>`;
  }).join("") + avgLine(bdAvg, dmax, fmtT(bdAvg) + "/day avg");
  $("h-days").textContent = `Tokens per day — last 30 days · avg ${fmtT(bdAvg)}/day`;
  $("f-days").textContent =
    `≈${fmtT(Math.round(bdAvg * 0.75))} words/day · throughput: ` +
    `${fmtT(u.avg_day || 0)}/day · ${fmtT(u.avg_week || 0)}/week · ${fmtT(u.avg_month || 0)}/month`;

  // --- Graph 2: tokens per hour (rolling 24h) + average line ---
  const h24 = m.hourly_24h || [];
  const hMax = Math.max(1, ...h24.map(x => x.tok));
  $("chart-hours").innerHTML = h24.map(x => {
    const bh = x.tok > 0 ? Math.max(3, Math.round((x.tok / hMax) * 100)) : 0;
    return `<div class="col" title="${x.label} — ${fmtT(x.tok)} tokens"><b>${x.tok?fmtT(x.tok):''}</b>
      <i style="height:${bh}%"></i><span>${x.h}</span></div>`;
  }).join("") + avgLine(u.tok_per_hour, hMax, fmtT(u.tok_per_hour || 0) + "/hr avg");
  $("h-hours").textContent = `Tokens per hour — last 24 hours · avg ${fmtT(u.tok_per_hour || 0)}/hr`;
  $("f-hours").textContent = `≈${fmtT(Math.round((u.tok_per_hour || 0) * 0.75))} words/hour average`;

  // --- Graph 3: tokens per second per hour (rolling 24h) + average line ---
  const tMax = Math.max(1, ...h24.map(x => x.tps || 0));
  $("chart-tps24").innerHTML = h24.map(x => {
    const v = x.tps || 0;
    const th = v > 0 ? Math.max(3, Math.round((v / tMax) * 100)) : 0;
    return `<div class="col" title="${x.label} — ${v ? v.toFixed(1) : "—"} tps"><b>${v?v.toFixed(1):''}</b>
      <i style="height:${th}%"></i><span>${x.h}</span></div>`;
  }).join("") + avgLine(m.tps_avg_24h, tMax,
    m.tps_avg_24h != null ? m.tps_avg_24h.toFixed(1) + " tps avg" : "");
  $("h-tps").textContent = m.tps_avg_24h != null
    ? `Tokens per second — last 24 hours · avg ${m.tps_avg_24h.toFixed(1)}`
    : "Tokens per second — last 24 hours";

  // --- KV cache pane ---
  const wpct = Math.min(100, (w.tokens / w.limit) * 100);
  $("kv-big").innerHTML = fmtT(w.tokens) +
    ` <small style="font-size:15px;color:var(--dim)">/ ${fmtT(w.limit)} tokens</small>`;
  $("kv-bar").style.width = wpct + "%";
  $("kv-stats").innerHTML = rows([
    ["Window used", wpct.toFixed(1) + "%"],
    ["Messages in window", String(w.messages)],
    ["Equivalent as text", fmtB(w.tokens * 4)],
    ["KV rent if kept in VRAM", fmtB(w.tokens * 131072)],
    ["Last tps", m.tps_last != null ? m.tps_last.toFixed(1) : "—"],
    ["Average tps (last 50)", m.tps_avg != null ? m.tps_avg.toFixed(1) : "—"],
  ]);
  sparkline("kv-line", w.series || [], "#ffb84d");

  // --- RAM pane ---
  const sm = w.summaries || { count: 0, tokens: 0 };
  $("ram-stats").innerHTML = rows([
    ["Window text", fmtB(d.ram.text_bytes)],
    ["Summaries", `${sm.count} (~${fmtT(sm.tokens)} tok)`],
    ["KV rent for this text", fmtB(d.ram.kv_bytes)],
    ["Tier 3 store on disk", `${fmtB(s.total_bytes)} · ${fmtT(s.total_tokens)} tok`],
  ]);
  $("ram-preview").innerHTML = (w.preview || []).map(p =>
    `<div class="msgline"><span class="role ${escapeHtml(p.role)}">${escapeHtml(p.role)}</span>` +
    `<span class="snippet" title="${escapeHtml(p.text)}">${escapeHtml(p.text) || "[empty]"}</span></div>`
  ).join("") || '<div class="empty">no state yet</div>';

  // --- Storage pane ---
  $("tbl-days").innerHTML = Object.keys(s.by_day).sort().reverse().map(k => {
    const v = s.by_day[k];
    return `<tr><td>${k}</td><td class="num">${v.sessions}</td>` +
      `<td class="num">${fmtT(v.tokens)}</td><td class="num">${fmtB(v.bytes)}</td></tr>`;
  }).join("") || '<tr><td colspan="4" class="empty">store empty</td></tr>';
  $("tbl-sessions").innerHTML = (s.recent || []).map(row =>
    `<tr><td>${row.day}</td><td>${escapeHtml(row.label)}</td>` +
    `<td><span class="tag">${escapeHtml(row.model || "?")}</span></td>` +
    `<td>${escapeHtml(row.project || "—")}</td>` +
    `<td class="num">${fmtT(row.tokens)}</td><td class="num">${fmtB(row.bytes)}</td></tr>`
  ).join("") || '<tr><td colspan="6" class="empty">store empty</td></tr>';

  $("f-store").textContent = d.paths.store;
  $("f-state").textContent = d.paths.state;
  $("health").textContent = d.health.ollama ? "Ollama connected" : "Ollama offline";
  $("hdot").className = "dot" + (d.health.ollama ? "" : " off");
}

function mini(hourly) {
  const now = new Date();
  const cur = now.getHours();
  const vals = [];
  for (let h = 0; h <= cur; h++) vals.push(hourly[String(h).padStart(2, "0")] || 0);
  const max = Math.max(1, ...vals);
  $("k-today-chart").innerHTML = vals.map((v, i) =>
    `<i class="${i === cur ? "now" : ""}" style="height:${Math.max(6, (v / max) * 100)}%"
        title="${String(i).padStart(2, "0")}:00 — ${fmtT(v)} tok"></i>`).join("");
}

function hbars(byModel) {
  const el = $("bars-model");
  const entries = Object.entries(byModel || {});
  if (!entries.length) { el.innerHTML = '<div class="empty">store empty</div>'; return; }
  const total = entries.reduce((a, [, v]) => a + v, 0) || 1;
  const max = Math.max(...entries.map(([, v]) => v)) || 1;
  el.innerHTML = entries.map(([name, v], i) => {
    const pct = ((v / total) * 100).toFixed(1);
    return `
    <div class="hrow">
      <div class="name" title="${escapeHtml(name)}">${escapeHtml(name)}</div>
      <div class="track"><i style="width:${Math.max(2, (v / max) * 100)}%;
        background:${HEX[i % HEX.length]}"></i></div>
      <div class="num"><b>${pct}%</b><span>${fmtT(v)}</span></div>
    </div>`;
  }).join("");
}

function avgLine(avg, max, label) {
  if (avg == null || !label) return "";
  const pct = Math.min(99, Math.max(1, (avg / max) * 100));
  return `<div class="chartavg" style="bottom:${pct}%"><b>${label}</b></div>`;
}

function usageBars(byUsage, days) {
  const el = $("bars-model");
  const all = Object.entries(byUsage || {});
  if (!all.length) { el.innerHTML = '<div class="empty">no usage yet</div>'; return; }
  const total = all.reduce((a, [, v]) => a + v, 0) || 1;
  const entries = all.slice(0, 3); // top three most used
  const max = Math.max(...entries.map(([, v]) => v)) || 1;
  el.innerHTML = entries.map(([name, v], i) => {
    const pct = ((v / total) * 100).toFixed(1);
    const perDay = days ? fmtT(Math.round(v / days)) : "—";
    return `
    <div class="hrow">
      <div class="name" title="${escapeHtml(name)}">${escapeHtml(name)}</div>
      <div class="track"><i style="width:${Math.max(2, (v / max) * 100)}%;
        background:${HEX[i % HEX.length]}"></i></div>
      <div class="num"><b>${pct}%</b><span>${perDay}/day</span></div>
    </div>`;
  }).join("");
}

async function doSearch() {
  const q = $("q").value.trim();
  const panel = $("results");
  if (!q) { panel.style.display = "none"; return; }
  $("results-body").innerHTML = "searching…";
  panel.style.display = "block";
  try {
    const hits = await (await fetch("/api/search?q=" + encodeURIComponent(q))).json();
    $("results-body").innerHTML = hits.length ? hits.map(h => `
      <div class="hit"><div class="meta"><b>${h.day}</b> · ${h.role} · ${h.project} · ${h.model}</div>
      <div class="txt">${escapeHtml(h.text).slice(0,240)}${h.text.length>240?'…':''}</div></div>`).join("")
      : '<div class="empty">no match — this one needs research.</div>';
  } catch(e) { $("results-body").textContent = "search failed"; }
}
function escapeHtml(s){return s.replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));}

async function checkUpdate(force) {
  try {
    const u = await (await fetch("/api/update" + (force?"?force=1":""))).json();
    if (u.update_available) {
      $("banner").classList.add("show");
      $("upmsg").textContent = `${u.local} → ${u.remote} · ${u.message||""}`;
      $("upnote").textContent = "";
    } else {
      $("f-version").textContent = u.local ? `v${u.local} · up to date`
        : (u.note || "no version info");
      if (force) { $("upnote").textContent = u.note || "already up to date ✓";
        setTimeout(()=>{$("upnote").textContent="";}, 3000); }
      $("banner").classList.remove("show");
    }
  } catch(e) { /* offline */ }
}

async function applyUpdate() {
  $("upbtn").disabled = true;
  $("upnote").textContent = "pulling…";
  try {
    const r = await (await fetch("/api/update/apply", {method:"POST"})).json();
    $("upnote").textContent = r.ok
      ? "✓ updated — restart the proxy to run the new code"
      : "failed: " + (r.output||"").slice(0,120);
  } catch(e) { $("upnote").textContent = "failed"; }
  $("upbtn").disabled = false;
}

load();
checkUpdate(false);
setInterval(load, 2500);
setInterval(()=>checkUpdate(false), 600000);
</script>
</body>
</html>
"""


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
            self._send(200, HTML.encode(), "text/html; charset=utf-8")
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
    print(f"Dashboard: {url() if port is None else f'http://127.0.0.1:{port}'}")
    server.serve_forever()


if __name__ == "__main__":
    print("Trinity dashboard — close this window to stop.")
    start_dashboard()

"""
Trinity Dashboard - the read-only window into the store.
Web UI on port 11436 (stdlib http.server, no deps, no CDN - fully offline).
Shows: memory stored, tokens/day, tokens per second per message, storage,
the live window in RAM, the KV-rent counter, store search, update banner.
Run standalone: python dashboard.py   (proxy.py starts it automatically)
"""

import json
import os
import re
import time
import urllib.parse
import urllib.request
from http.server import HTTPServer, BaseHTTPRequestHandler

import index
import updater
from store import STATE_DIR, STORE_ROOT, list_days, list_sessions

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
    recent = []
    days = list_days(root)
    for day in days:
        for name in list_sessions(day, root):
            p = os.path.join(root, day, name)
            try:
                size = os.path.getsize(p)
            except OSError:
                continue
            tok = _footer_tokens(p)
            total_bytes += size
            total_tokens += tok
            sessions += 1
            parts = name[:-3].split("_", 2)
            if len(parts) >= 3:
                projects.add(parts[2])
            d = by_day.setdefault(day, {"tokens": 0, "bytes": 0, "sessions": 0})
            d["tokens"] += tok
            d["bytes"] += size
            d["sessions"] += 1
            recent.append({"day": day, "name": name, "tokens": tok, "bytes": size})
    recent.sort(key=lambda r: (r["day"], r["name"]), reverse=True)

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
        "by_day": {d: by_day[d] for d in sorted(by_day)[-14:]},
        "recent": recent[:8],
    }


def window_stats():
    """Live window: freshest metrics record wins; state file is the fallback."""
    tokens = messages = limit = 0
    path = os.path.join(STATE_DIR, "proxy_state.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        msgs = data.get("messages", [])
        tokens = sum(len(str(m.get("content") or "")) // 4 for m in msgs)
        messages = len(msgs)
        limit = data.get("context_limit", 65536)
    except (OSError, json.JSONDecodeError):
        pass
    recs = _read_metrics(cap=1)
    if recs:
        last = recs[-1]
        if last.get("window_tokens"):
            tokens = last["window_tokens"]
            messages = last.get("window_messages", messages)
    return {"tokens": tokens, "messages": messages, "limit": limit or 65536}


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
    today = time.strftime("%Y-%m-%d")
    today_tokens = sum(r.get("prompt", 0) + r.get("completion", 0)
                       for r in recs if str(r.get("ts", "")).startswith(today))
    total_tokens = sum(r.get("prompt", 0) + r.get("completion", 0) for r in recs)
    tps_values = [r["tps"] for r in recs if r.get("tps")]
    return {
        "requests": len(recs),
        "today_tokens": today_tokens,
        "total_tokens": total_tokens,
        "tps_last": tps_values[-1] if tps_values else None,
        "tps_avg": round(sum(tps_values[-50:]) / len(tps_values[-50:]), 1) if tps_values else None,
        "tps_series": tps_values[-60:],
        "total_prompt": sum(r.get("prompt", 0) for r in recs),
        "total_completion": sum(r.get("completion", 0) for r in recs),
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
    --bg: #0b0e14; --card: #131826; --line: #1f2739; --text: #e6ebf5;
    --dim: #8b94a7; --hot: #ff6b4a; --warm: #ffb84d; --cool: #4da3ff;
    --good: #3ddc84; --bad: #ff5c7a;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { background: var(--bg); color: var(--text);
    font: 14px/1.45 -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
    padding: 24px 28px 40px; }
  header { display: flex; align-items: center; gap: 14px; margin-bottom: 6px; flex-wrap: wrap; }
  .logo { display: flex; flex-direction: column; gap: 3px; }
  .logo i { display: block; width: 30px; border-radius: 2px; }
  .logo i:nth-child(1) { background: var(--hot); height: 7px; }
  .logo i:nth-child(2) { background: var(--warm); height: 7px; width: 22px; }
  .logo i:nth-child(3) { background: var(--cool); height: 7px; width: 14px; }
  h1 { font-size: 24px; letter-spacing: .5px; }
  .sub { color: var(--dim); font-size: 13px; margin-left: 2px; }
  .dot { width: 9px; height: 9px; border-radius: 50%; background: var(--good);
    display: inline-block; margin-right: 6px; box-shadow: 0 0 8px var(--good); }
  .dot.off { background: var(--bad); box-shadow: 0 0 8px var(--bad); }
  #banner { display: none; margin: 14px 0; padding: 12px 16px; border-radius: 10px;
    background: linear-gradient(90deg, #1c2a44, #16233a); border: 1px solid #2c4370;
    align-items: center; gap: 12px; flex-wrap: wrap; }
  #banner.show { display: flex; }
  button { background: var(--cool); color: #06101f; border: 0; border-radius: 8px;
    padding: 8px 14px; font-weight: 700; cursor: pointer; font-size: 13px; }
  button.ghost { background: transparent; color: var(--cool); border: 1px solid var(--cool); }
  button:disabled { opacity: .5; cursor: default; }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr));
    gap: 14px; margin-top: 18px; }
  .card { background: var(--card); border: 1px solid var(--line); border-radius: 14px;
    padding: 16px 18px; position: relative; overflow: hidden; }
  .card::before { content: ""; position: absolute; left: 0; top: 0; bottom: 0; width: 4px;
    background: var(--accent, var(--cool)); }
  .card .label { color: var(--dim); font-size: 11px; text-transform: uppercase;
    letter-spacing: 1.2px; margin-bottom: 8px; }
  .card .big { font-size: 30px; font-weight: 800; letter-spacing: -.5px; }
  .card .big small { font-size: 15px; font-weight: 600; color: var(--dim); }
  .card .note { color: var(--dim); font-size: 12px; margin-top: 6px; }
  .bar { height: 8px; background: #0d1220; border-radius: 6px; margin-top: 10px;
    position: relative; overflow: hidden; }
  .bar i { position: absolute; left: 0; top: 0; bottom: 0; border-radius: 6px;
    background: linear-gradient(90deg, var(--warm), var(--hot)); transition: width .6s; }
  .bar u { position: absolute; top: -2px; bottom: -2px; width: 2px; background: var(--dim);
    text-decoration: none; }
  .row2 { display: flex; gap: 18px; margin-top: 8px; }
  .row2 div { flex: 1; }
  .row2 b { display: block; font-size: 16px; }
  .row2 span { color: var(--dim); font-size: 11px; text-transform: uppercase; letter-spacing: 1px; }
  .panel { background: var(--card); border: 1px solid var(--line); border-radius: 14px;
    padding: 18px; margin-top: 14px; }
  .panel h2 { font-size: 13px; text-transform: uppercase; letter-spacing: 1.2px;
    color: var(--dim); margin-bottom: 14px; }
  .cols { display: grid; grid-template-columns: 1.2fr 1fr; gap: 14px; }
  @media (max-width: 900px) { .cols { grid-template-columns: 1fr; } }
  .chart { display: flex; align-items: flex-end; gap: 6px; height: 130px; }
  .chart .col { flex: 1; display: flex; flex-direction: column; align-items: center; gap: 6px;
    height: 100%; justify-content: flex-end; min-width: 0; }
  .chart .col i { display: block; width: 100%; border-radius: 4px 4px 0 0;
    background: linear-gradient(180deg, var(--cool), #2a5f9e); min-height: 3px; }
  .chart .col.today i { background: linear-gradient(180deg, var(--warm), #b07020); }
  .chart .col span { font-size: 10px; color: var(--dim); white-space: nowrap; }
  .chart .col b { font-size: 10px; color: var(--text); font-weight: 600; }
  svg.spark { width: 100%; height: 70px; display: block; }
  .searchbox { display: flex; gap: 8px; }
  .searchbox input { flex: 1; background: #0d1220; border: 1px solid var(--line);
    color: var(--text); border-radius: 8px; padding: 10px 12px; font-size: 14px; outline: none; }
  .searchbox input:focus { border-color: var(--cool); }
  .hit { border-left: 3px solid var(--cool); padding: 8px 12px; margin-top: 8px;
    background: #0f1422; border-radius: 0 8px 8px 0; }
  .hit .meta { font-size: 11px; color: var(--dim); margin-bottom: 3px; }
  .hit .meta b { color: var(--warm); font-weight: 600; }
  .hit .txt { font-size: 13px; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th { text-align: left; color: var(--dim); font-size: 11px; text-transform: uppercase;
    letter-spacing: 1px; padding: 6px 8px; border-bottom: 1px solid var(--line); }
  td { padding: 7px 8px; border-bottom: 1px solid #171e2e; }
  td.num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
  .tag { background: #1b2438; border: 1px solid #2a3b55; border-radius: 999px;
    padding: 1px 8px; font-size: 11px; color: var(--cool); white-space: nowrap; }
  footer { margin-top: 22px; color: var(--dim); font-size: 12px; display: flex;
    gap: 18px; flex-wrap: wrap; align-items: center; }
  footer code { background: #0d1220; padding: 2px 6px; border-radius: 5px; color: var(--warm); }
  .empty { color: var(--dim); font-size: 13px; padding: 8px 0; }
</style>
</head>
<body>
<header>
  <div class="logo"><i></i><i></i><i></i></div>
  <h1>Trinity</h1>
  <span class="sub">Three tiers. One memory.</span>
  <span class="sub" style="margin-left:auto"><span class="dot" id="hdot"></span><span id="health">…</span></span>
</header>

<div id="banner">
  <strong>⬆ Update available</strong>
  <span id="upmsg"></span>
  <button id="upbtn" onclick="applyUpdate()">Update now</button>
  <span id="upnote" class="sub"></span>
</div>

<div class="grid">
  <div class="card" style="--accent: var(--cool)">
    <div class="label">Memory recorded (store)</div>
    <div class="big" id="s-total">—</div>
    <div class="note" id="s-total-note">—</div>
  </div>
  <div class="card" style="--accent: var(--warm)">
    <div class="label">Tokens today</div>
    <div class="big" id="s-today">—</div>
    <div class="note" id="s-today-note">—</div>
  </div>
  <div class="card" style="--accent: var(--hot)">
    <div class="label">Live window (in RAM)</div>
    <div class="big" id="s-window">—</div>
    <div class="bar"><i id="s-window-bar" style="width:0%"></i><u id="s-window-mark" style="left:99%"></u></div>
    <div class="note" id="s-window-note">—</div>
  </div>
  <div class="card" style="--accent: var(--hot)">
    <div class="label">KV rent avoided</div>
    <div class="big" id="s-rent">—</div>
    <div class="note" id="s-rent-note">—</div>
  </div>
  <div class="card" style="--accent: var(--warm)">
    <div class="label">Tokens / second</div>
    <div class="big" id="s-tps">—</div>
    <div class="note" id="s-tps-note">—</div>
    <svg class="spark" id="s-spark" viewBox="0 0 300 70" preserveAspectRatio="none"></svg>
  </div>
  <div class="card" style="--accent: var(--cool)">
    <div class="label">Storage used</div>
    <div class="big" id="s-storage">—</div>
    <div class="note" id="s-storage-note">—</div>
  </div>
</div>

<div class="cols" style="margin-top:14px">
  <div class="panel">
    <h2>Tokens per day — last 14 days</h2>
    <div class="chart" id="s-chart"></div>
  </div>
  <div class="panel">
    <h2>Search the store</h2>
    <div class="searchbox">
      <input id="q" placeholder="anything you ever said… (e.g. password, decision, file.py)"
             onkeydown="if(event.key==='Enter')doSearch()">
      <button class="ghost" onclick="doSearch()">Recall</button>
    </div>
    <div id="results" class="empty">BM25 over every stored message — local, instant, private.</div>
  </div>
</div>

<div class="panel">
  <h2>Recent sessions</h2>
  <table>
    <thead><tr><th>Day</th><th>Session</th><th>Model</th><th>Project</th>
      <th style="text-align:right">Tokens</th><th style="text-align:right">Size</th></tr></thead>
    <tbody id="s-recent"><tr><td colspan="6" class="empty">store empty</td></tr></tbody>
  </table>
</div>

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

async function load() {
  let d;
  try { d = await (await fetch("/api/stats")).json(); } catch(e) { return; }
  const s = d.store, w = d.window, m = d.metrics, r = d.ram;

  $("s-total").innerHTML = fmtT(s.total_tokens) + " <small>tokens</small>";
  $("s-total-note").textContent =
    `${s.sessions} sessions · ${s.days} days · ${s.projects.length} projects`;

  $("s-today").innerHTML = fmtT(m.today_tokens) + " <small>tokens</small>";
  $("s-today-note").textContent =
    `${m.requests} requests · ${fmtT(m.total_prompt)} in / ${fmtT(m.total_completion)} out all-time`;

  const pct = Math.min(100, (w.tokens / w.limit) * 100);
  $("s-window").innerHTML = fmtT(w.tokens) + " <small>/ " + fmtT(w.limit) + "</small>";
  $("s-window-bar").style.width = pct + "%";
  $("s-window-note").textContent =
    `${w.messages} messages · ${fmtB(r.text_bytes)} of text · ${pct.toFixed(1)}% of window`;

  $("s-rent").innerHTML = fmtB(r.store_kv_bytes) + " <small>in attention</small>";
  $("s-rent-note").textContent =
    `the whole store, as KV cache — it actually costs ${fmtB(s.total_bytes)} of text`;

  $("s-tps").textContent = m.tps_last != null ? m.tps_last.toFixed(1) : "—";
  $("s-tps-note").textContent =
    (m.tps_avg != null ? `avg ${m.tps_avg.toFixed(1)} / msg (last 50)` : "no completions yet");
  spark(m.tps_series || []);

  $("s-storage").innerHTML = fmtB(s.total_bytes + s.extra_bytes) + " <small>on disk</small>";
  $("s-storage-note").textContent =
    `store ${fmtB(s.total_bytes)} · index+state ${fmtB(s.extra_bytes)}`;

  // daily chart
  const days = Object.keys(s.by_day).sort();
  const max = Math.max(1, ...days.map(k => s.by_day[k].tokens));
  const today = new Date().toISOString().slice(0,10);
  $("s-chart").innerHTML = days.map(k => {
    const v = s.by_day[k].tokens;
    const h = Math.max(3, Math.round((v / max) * 100));
    return `<div class="col ${k===today?'today':''}"><b>${v?fmtT(v):''}</b>
      <i style="height:${h}%"></i><span>${k.slice(5)}</span></div>`;
  }).join("") || '<div class="empty">no data yet</div>';

  // recent sessions
  $("s-recent").innerHTML = (s.recent.length ? s.recent : []).map(r => {
    const parts = r.name.slice(0,-3).split("_");
    return `<tr><td>${r.day}</td><td>${parts[0]}</td>
      <td><span class="tag">${parts[1]||"?"}</span></td>
      <td>${parts.slice(2).join("_")||"—"}</td>
      <td class="num">${fmtT(r.tokens)}</td><td class="num">${fmtB(r.bytes)}</td></tr>`;
  }).join("") || '<tr><td colspan="6" class="empty">store empty — start a session</td></tr>';

  $("f-store").textContent = d.paths.store;
  $("f-state").textContent = d.paths.state;
  $("health").textContent = (d.health.ollama ? "Ollama connected" : "Ollama offline");
  $("hdot").className = "dot" + (d.health.ollama ? "" : " off");
}

function spark(series) {
  const el = $("s-spark");
  if (!series.length) { el.innerHTML = ""; return; }
  const max = Math.max(...series), min = Math.min(...series);
  const range = Math.max(1, max - min);
  const pts = series.map((v,i) => {
    const x = series.length > 1 ? (i/(series.length-1))*300 : 150;
    const y = 66 - ((v-min)/range)*60;
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  }).join(" ");
  el.innerHTML = `<polyline points="${pts}" fill="none" stroke="var(--warm)"
    stroke-width="2" stroke-linejoin="round"/>`;
}

async function doSearch() {
  const q = $("q").value.trim();
  if (!q) return;
  $("results").innerHTML = "searching…";
  try {
    const hits = await (await fetch("/api/search?q=" + encodeURIComponent(q))).json();
    $("results").innerHTML = hits.length ? hits.map(h => `
      <div class="hit"><div class="meta"><b>${h.day}</b> · ${h.role} · ${h.project} · ${h.model}</div>
      <div class="txt">${escapeHtml(h.text).slice(0,240)}${h.text.length>240?'…':''}</div></div>`).join("")
      : '<div class="empty">no match — this one needs research.</div>';
  } catch(e) { $("results").textContent = "search failed"; }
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

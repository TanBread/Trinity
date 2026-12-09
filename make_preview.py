"""
One-shot: generate trinity-preview.html - the real dashboard HTML with an
embedded MOCK payload, so it runs by double-click (file:// has no API).
Run: python make_preview.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dashboard  # noqa: E402

MOCK = r"""
const MOCK = {
  store: {
    total_tokens: 1284500, total_bytes: 5242880, extra_bytes: 4980736,
    sessions: 47, days: 30, projects: ["trinity", "spyder", "voila"],
    by_day: __BY_DAY__,
    by_project: {"trinity": 812000, "spyder": 340500, "voila": 132000},
    by_model: {"qwen3-8b": 702000, "claude-sonnet-4-5": 380500, "glm-4.5-air": 202000},
    recent: [
      {"day": "2026-12-08", "name": "143022_qwen3-8b_trinity.md", "tokens": 18400, "bytes": 74200},
      {"day": "2026-12-08", "name": "111500_claude-sonnet-4-5_spyder.md", "tokens": 24100, "bytes": 96300},
      {"day": "2026-12-07", "name": "201208_qwen3-8b_voila.md", "tokens": 9800, "bytes": 40100},
      {"day": "2026-12-07", "name": "163045_glm-4.5-air_trinity.md", "tokens": 31200, "bytes": 124000},
      {"day": "2026-12-07", "name": "094512_qwen3-8b_spyder.md", "tokens": 27600, "bytes": 109000},
      {"day": "2026-12-06", "name": "220311_qwen3-8b_trinity.md", "tokens": 15300, "bytes": 61800}
    ]
  },
  window: {
    tokens: 18400, messages: 42, limit: 65536, words: 2760,
    summaries: { count: 3, tokens: 1840 },
    series: [3100,4200,5600,6900,8100,9400,10600,11900,4100,5300,6800,8200,
      9700,11200,12600,5100,6400,7900,9300,10800,12100,4700,6100,7600,9100,
      10500,12000,13400,5200,6700,8300,9900,11400,12900,6200,7800,9500,
      11100,12700,14300,5600,7100,8700,10300,11900,13500,15100,6800,
      8400,10100,11800,13600,15400,17200,18400],
    preview: [
      { role: "system", text: "You are an expert coding assistant working in the Trinity repo." },
      { role: "user", text: "Refactor plan_eviction so tool pairs stay atomic across migration" },
      { role: "assistant", text: "Done — plan_eviction now extends the boundary past consecutive tool results..." },
      { role: "tool", text: "5 passed, 0 failed in test_migrate.py" },
      { role: "user", text: "Great, run the full suite" },
      { role: "assistant", text: "[tool calls]" }
    ]
  },
  metrics: {
    requests: 312, today_tokens: 67400, total_tokens: 1240500,
    tps_last: 42.7, tps_avg: 39.8, tps_avg_24h: 40.6,
    tps_series: [36.2,38.9,41.5,37.4,44.1,40.8,35.6,39.9,43.2,41.0,38.1,42.5,
      39.4,36.8,44.6,40.2,37.9,41.8,43.9,38.4,35.1,40.5,42.2,39.7,37.2,41.3,
      44.8,40.9,38.6,42.0,39.1,36.4,43.5,41.7,38.8,40.1,42.9,37.6,41.1,42.7],
    total_prompt: 980500, total_completion: 260000,
    today_hourly: {"08": 4100, "09": 8900, "10": 12400, "11": 7600,
      "12": 5200, "13": 14800, "14": 9400, "15": 5000},
    last_hour: { "tokens": 14800, "tps_avg": 41.3, "records": 18 },
    usage: { days: 23, avg_day: 53935, avg_week: 377545, avg_month: 1618050,
      tokens_24h: 67400, tok_per_hour: 8900, active_hours_24h: 8 },
    by_model_usage: {"qwen3-8b": 702000, "claude-sonnet-4-5": 380500,
      "glm-4.5-air": 158000},
    user_words_avg: 84,
    hourly_24h: __HOURLY24__
  },
  health: { ollama: true },
  paths: {
    store: "C:\\Users\\you\\AppData\\Roaming\\Trinity\\store",
    state: "C:\\Users\\you\\AppData\\Roaming\\Trinity"
  },
  ram: { text_bytes: 73600, kv_bytes: 2405314560, store_kv_bytes: 168237568000 }
};
"""

OLD_FETCH = 'try { d = await (await fetch("/api/stats")).json(); } catch(e) { return; }'
NEW_FETCH = 'try { d = await (await fetch("/api/stats")).json(); } catch(e) { d = MOCK; }'

# 30 days of plausible per-day data for the chart
import random
from datetime import date, timedelta
random.seed(7)
_by_day = {}
_end = date(2026, 12, 8)
for _i in range(30):
    _d = _end - timedelta(days=29 - _i)
    _by_day[_d.isoformat()] = {
        "tokens": random.randint(18000, 120000),
        "bytes": random.randint(72000, 470000),
        "sessions": random.randint(1, 7),
    }

import json as _json
MOCK = MOCK.replace("__BY_DAY__", _json.dumps(_by_day))

# rolling24h hourly buckets (tokens + avg tps) for the two hourly graphs
from datetime import datetime as _dt
_hourly24 = []
_base = _dt(2026, 12, 8, 15, 0, 0)
for _i in range(23, -1, -1):
    _k = _base - timedelta(hours=_i)
    _busy = random.random() > 0.18
    _hourly24.append({
        "h": _k.strftime("%H"),
        "label": _k.strftime("%m-%d %H"),
        "tok": random.randint(2500, 16500) if _busy else 0,
        "tps": round(random.uniform(33.0, 46.0), 1) if _busy else None,
    })
MOCK = MOCK.replace("__HOURLY24__", _json.dumps(_hourly24))

html = dashboard.HTML
assert OLD_FETCH in html, "fetch line changed - update make_preview.py"
html = html.replace(OLD_FETCH, NEW_FETCH)
html = html.replace("<script>", "<script>" + MOCK, 1)

out = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "trinity-preview.html")
with open(out, "w", encoding="utf-8", newline="\n") as f:
    f.write(html)
print(f"preview written: {out} ({len(html):,} bytes)")

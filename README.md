# Trinity

### Three tiers. One memory.
*Eavesdropping with a filing cabinet and a typewriter.*

**Trinity** is an OpenAI-compatible memory proxy that sits between your coding
agent (OpenCode, Continue, anything that speaks the OpenAI API) and a model
backend (Ollama locally, cloud via relay). Your model's history stops dying
with the process: at 99% of the context window, old turns are migrated
**verbatim** — not summarized, not lossy, not destroyed — into a day-sharded
text store, and pulled back on demand.

## The problem

Local models keep history in **KV cache**: ~128 KB *per token* of VRAM. At 128k
context that's ~16 GB holding nothing but conversation — model-specific,
unsearchable, and it dies with the process. The same history as **text** costs
~4 bytes/token.

| | KV cache | Trinity store |
|---|---|---|
| 960M letters of history | **~31 TB** | **~1 GB** |
| Who can read it | only that model, that GPU | anything that reads text |
| Survives restart / model switch | no | **yes** |

**Intelligence is rented. Memory is owned.**

## How it works

```
OpenCode ──► Trinity proxy (:11435) ──┬──► Ollama (:11434)   [local models]
                   │                   └──► cloud endpoints  [passthrough, next]
                   ├─ write-through → store/YYYY-MM-DD/<model>/day.md (the moment it appears)
                   ├─ every request → inject store overview (~200 tokens)
                   └─ trinity_recall(query) → BM25 (SQLite FTS5) → day → model → file
```

- **Files are the truth** — append-only, human-readable, sync-safe (Drive/Samba
  mounts work: point `TRINITY_STORE` at any folder)
- **Tool-call safe** — an assistant `tool_calls` block never separates from its
  results, even mid-migration
- **The window is ours** — clients resend full history every request; the proxy
  reconciles so nothing is ever migrated twice
- **Never blocks an answer** — recall miss → the model researches, as usual

## Quick start

```
python proxy.py [context_limit] [desktop|server]
```

Then point OpenCode (or any OpenAI client) at `http://localhost:11435`.

**Background mode (recommended):** run `trinity-tray.ps1` — tray icon with
watchdog (respawns the proxy within 60s), autostart via the Startup
shortcut, silent by default. The GUI (`Trinity GUI.bat`) attaches on
demand; closing it changes nothing — the work is all background.
"Close tray" keeps Trinity running; "Stop Trinity" ends it.

**Environment:**

| Var | Default | Meaning |
|---|---|---|
| `TRINITY_STORE` | `%APPDATA%\Trinity\store` | store root — any local/mounted folder |
| `TRINITY_MEMORY` | `1` | `0` disables migration (legacy summarization) |
| `TRINITY_PROJECT` | `default` | project tag written into container names |
| `TRINITY_DASHBOARD` | `1` | `0` disables the stats API server |
| `TRINITY_DASHBOARD_PORT` | `11436` | stats API port (the GUI's data source) |
| `TRINITY_AUTO_UPDATE` | `0` | `1` = check + pull on startup |

## GUI

**`Trinity GUI.bat`** (or the desktop shortcut) launches a small native
window — no browser, no startup, nothing in the tray you didn't ask for.
It **connects to the headless Trinity** running behind the tray and shows:

- tokens in RAM · tokens in storage · live window · avg tps (24h)
- avg tokens/hour · avg tokens/day · tokens today · storage used
- recent sessions table

Close it whenever — the background keeps capturing. Tabs (search, KV,
RAM, storage — the old web layout) come later. The stats API itself
(`http://127.0.0.1:11436/api/*`) stays headless; the browser UI was
purged.

## The store

```
store/
└── 2026-12-13/
    └── mimo-v2.6-latest/
        ├── day.md                 ← raw stream: ## HHMMSS [project] role
        └── compacts.md            ← the quick-grab layer
```

Day first (sorts free), model folder inside, raw vs compacts split. The
index (`trinity_index.db`, SQLite FTS5/BM25) is **derived and rebuildable**
— the files remain the source of truth.

## Files

**Memory core (new):**
- `store.py` — day/model containers (write-through, compacts, legacy reader)
- `migrate.py` — window eviction + reconcile (tool-pair-safe)
- `index.py` — SQLite FTS5/BM25 index, incremental
- `recall.py` — store overview (Layer 1) + coarse-to-fine recall (Layer 2)
- `dashboard.py` — stats API (:11436, headless — the GUI's data source)
- `gui.py` + `Trinity GUI.bat` — the native window (no browser, on demand)
- `updater.py` — GitHub update check + one-click pull
- `routes.json` — model-id routing (Ollama local / cloud passthrough)

**Tuner (from TinyTuner):**
- `proxy.py` — the OpenAI-compatible proxy (the memory substrate)
- `main.py` — interactive CLI
- `hardware.py` / `optimizer.py` — GPU detection + rules engine
- `script_generator.py` / `refresh_config.py` — conversion + OpenCode config

**Tests:** `test_store.py` · `test_index.py` · `test_migrate.py` · `test_e2e.py` ·
`test_dashboard.py` (run all five — the e2e drives the real proxy against a fake
Ollama; the dashboard suite spins the server on an ephemeral port)

## Status

Dev version — the memory core works end-to-end (write-through, recall,
reconcile, overview injection, per-message tps metrics), the **native GUI
and tray are live**, and the web UI was purged in favor of the window.
Next: cloud passthrough (routes.json is scaffolded), GUI tabs, Trinity
Journal (day manifests), per-session keying. See the strategy doc (§14)
for the roadmap.

## License

MIT

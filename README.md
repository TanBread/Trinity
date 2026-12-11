# Trinity

### Three tiers. One memory.
*Eavesdropping with a filing cabinet and a typewriter.*

**Trinity** is an OpenAI-compatible memory proxy that sits between your coding
agent (OpenCode, Continue, anything that speaks the OpenAI API) and Ollama.
Your model's history stops dying with the process: at 99% of the context
window, old turns are migrated **verbatim** — not summarized, not lossy, not
destroyed — into a day-sharded text store, and pulled back on demand.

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
OpenCode ──► Trinity proxy (:11435) ──► Ollama (:11434)
                   │
                   ├─ 99% of window → migrate oldest turns VERBATIM
                   │      → store/2026-12-08/143022_<model>_<project>.md
                   ├─ every request → inject store overview (~200 tokens)
                   └─ trinity_recall(query) → BM25 (SQLite FTS5) → day → session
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
shortcut, silent by default. The dashboard attaches on demand at
`http://127.0.0.1:11436`; closing it changes nothing — the work is all
background. "Close tray" keeps Trinity running; "Stop Trinity" ends it.

**Environment:**

| Var | Default | Meaning |
|---|---|---|
| `TRINITY_STORE` | `%APPDATA%\Trinity\store` | store root — any local/mounted folder |
| `TRINITY_MEMORY` | `1` | `0` disables migration (legacy summarization) |
| `TRINITY_PROJECT` | `default` | project tag written into container names |
| `TRINITY_DASHBOARD` | `1` | `0` disables the web dashboard |
| `TRINITY_DASHBOARD_OPEN` | `1` | `0` don't auto-open the browser |
| `TRINITY_DASHBOARD_PORT` | `11436` | dashboard port |
| `TRINITY_AUTO_UPDATE` | `0` | `1` = check + pull on startup |

## Dashboard

Starting the proxy also starts **the dashboard** (`http://127.0.0.1:11436`,
auto-opens) — a fully offline web UI (no CDN, stdlib only):

- **Memory recorded** · **tokens today** · **live window** with a % bar
- **KV rent avoided** — what your history *would* cost as attention vs. what it costs as text
- **Tokens/sec** per message (last + 50-msg average + sparkline)
- **Storage used**, 14-day tokens/day chart, recent sessions
- **Search the store** — BM25 recall over every message you've ever sent
- **Update banner** — checks GitHub, one click to pull the latest

Want to see it populated before using it for real? `python demo.py` seeds a
throwaway store (your real one is never touched) and opens the tour.

Standalone: `python dashboard.py` works even when the proxy is off.

## The store

```
store/
└── 2026-12-08/
    ├── 091533_claude-sonnet-4-5_voila.md    ← HHMMSS_model_project
    └── 143022_qwen3-8b-q4_K_M_voila.md
```

Zero-padded 24h timestamps sort chronologically; filter by wildcard for a
model, a project, or a day. The index (`trinity_index.db`, SQLite FTS5/BM25)
is **derived and rebuildable** — the files remain the source of truth.

## Files

**Memory core (new):**
- `store.py` — day-sharded verbatim containers (naming, append, parse-back)
- `migrate.py` — the 99% handoff + reconcile (tool-pair-safe eviction)
- `index.py` — SQLite FTS5/BM25 index, incremental
- `recall.py` — store overview (Layer 1) + coarse-to-fine recall (Layer 2)
- `dashboard.py` — the web dashboard (:11436, offline, read-only)
- `updater.py` — GitHub update check + one-click pull
- `demo.py` — seeds a throwaway store for the UI tour

**Tuner (from TinyTuner):**
- `proxy.py` — the OpenAI-compatible proxy (the memory substrate)
- `main.py` — interactive CLI
- `hardware.py` / `optimizer.py` — GPU detection + rules engine
- `script_generator.py` / `refresh_config.py` — conversion + OpenCode config

**Tests:** `test_store.py` · `test_index.py` · `test_migrate.py` · `test_e2e.py` ·
`test_dashboard.py` (run all five — the e2e drives the real proxy against a fake
Ollama; the dashboard suite spins the server on an ephemeral port)

## Status

Dev version — the memory core works end-to-end (migration, recall, reconcile,
overview injection, per-message tps metrics) **and the dashboard + auto-update
are live**. Next: recall-as-a-tool face, Trinity Journal (day manifests),
Drive/Samba validation, per-session keying. See the strategy doc (§14) for the
roadmap and parked dashboard ideas.

## License

MIT

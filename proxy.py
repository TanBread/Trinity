#!/usr/bin/env python3
"""
Trinity Memory Proxy
Sits between OpenCode and Ollama. Eavesdropping with a filing cabinet and
a typewriter: migrates history VERBATIM to a day-sharded store at 99% of the
window, injects the store overview, never summarizes unless asked to fall back.
OpenCode connects to this on port 11435, this forwards to Ollama on 11434.
"""

import json
import sys
import os
import time
import urllib.request
import urllib.error
from http.server import HTTPServer, BaseHTTPRequestHandler
from threading import Lock, Thread, Timer

import migrate
import recall
import index
import store

PROXY_PORT = 11435
OLLAMA_URL = "http://localhost:11434"
MAX_SUMMARY_RAM_PCT = {"desktop": 0.30, "server": 0.75}
MAX_SUMMARIES = 50
MAX_STATE_FILE_MB = 32 * 1024
BYTES_PER_TOKEN = 150
IDLE_TIMEOUT_SEC = 30 * 60
NO_TOOLS_MODELS = ["gemma2", "codellama", "phi3", "mixtral"]
MEMORY_ENABLED = os.environ.get("TRINITY_MEMORY", "1") != "0"
MEMORY_PROJECT = os.environ.get("TRINITY_PROJECT", "default")
STATE_DIR = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "Trinity")
STATE_FILE = os.path.join(STATE_DIR, "proxy_state.json")
SUMMARY_DIR = os.path.join(STATE_DIR, "summaries")


def detect_total_ram_gb():
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]
        mem = MEMORYSTATUSEX()
        mem.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        kernel32.GlobalMemoryStatusEx(ctypes.byref(mem))
        return round(mem.ullTotalPhys / (1024 ** 3))
    except Exception:
        return 16


def get_max_summary_ram_gb(mode="desktop"):
    total = detect_total_ram_gb()
    pct = MAX_SUMMARY_RAM_PCT.get(mode, 0.30)
    return max(int(total * pct), 4)

conversation_lock = Lock()
conversation_state = {
    "messages": [],
    "summaries": [],
    "total_approx_tokens": 0,
    "total_prompt_tokens": 0,
    "total_completion_tokens": 0,
    "request_count": 0,
    "compaction_count": 0,
    "context_limit": 65536,
    "mode": "desktop",
    "last_activity": time.time(),
    "on_disk": False,
}


def save_state():
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        data = json.dumps({
            "messages": conversation_state["messages"],
            "summaries": conversation_state["summaries"],
            "total_approx_tokens": conversation_state["total_approx_tokens"],
            "context_limit": conversation_state["context_limit"],
        })
        if len(data.encode()) > MAX_STATE_FILE_MB * 1024 * 1024:
            print("  State too large, trimming old messages...")
            conversation_state["messages"] = conversation_state["messages"][-20:]
            data = json.dumps({
                "messages": conversation_state["messages"],
                "summaries": conversation_state["summaries"],
                "total_approx_tokens": conversation_state["total_approx_tokens"],
                "context_limit": conversation_state["context_limit"],
            })
        with open(STATE_FILE, "w") as f:
            f.write(data)
    except OSError:
        pass


def load_state():
    try:
        with open(STATE_FILE, "r") as f:
            data = json.load(f)
        conversation_state["messages"] = data.get("messages", [])
        conversation_state["summaries"] = data.get("summaries", [])
        conversation_state["total_approx_tokens"] = data.get("total_approx_tokens", 0)
        if data.get("context_limit"):
            conversation_state["context_limit"] = data["context_limit"]
        if conversation_state["summaries"]:
            print(f"  Loaded {len(conversation_state['summaries'])} summaries from disk")
    except (OSError, json.JSONDecodeError):
        pass


def save_summaries_to_disk():
    try:
        os.makedirs(SUMMARY_DIR, exist_ok=True)
        path = os.path.join(SUMMARY_DIR, "summaries.txt")
        with open(path, "a") as f:
            f.write(f"\n======= {time.strftime('%m/%d/%Y %H:%M')} =======\n")
            for s in conversation_state["summaries"]:
                f.write(f"\n{s}\n")
        conversation_state["summaries"] = []
        conversation_state["on_disk"] = True
        print("  Summaries written to disk (idle)")
    except OSError:
        pass


def load_summaries_from_disk():
    try:
        path = os.path.join(SUMMARY_DIR, "summaries.txt")
        with open(path, "r") as f:
            content = f.read()
        summaries = []
        for block in content.split("\n======="):
            block = block.strip()
            if block:
                parts = block.split("\n", 1)
                if len(parts) > 1:
                    summaries.append(parts[1].strip())
        if summaries:
            conversation_state["summaries"] = summaries
        conversation_state["on_disk"] = False
        print(f"  Loaded {len(conversation_state['summaries'])} summaries from disk")
    except (OSError, json.JSONDecodeError):
        pass


def idle_checker():
    while True:
        time.sleep(60)
        with conversation_lock:
            idle = time.time() - conversation_state["last_activity"]
            if idle >= IDLE_TIMEOUT_SEC and conversation_state["summaries"] and not conversation_state["on_disk"]:
                save_summaries_to_disk()
            elif idle < IDLE_TIMEOUT_SEC and conversation_state["on_disk"]:
                load_summaries_from_disk()


def record_metric(prompt_tokens, completion_tokens, tps=None,
                  window_tokens=0, window_messages=0, model="",
                  session="", kind="", user_words=0):
    """Append one line to metrics.jsonl (append-only, like everything else).
    Feeds the dashboard: per-message tps, daily totals, window size."""
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        rec = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "model": model,
            "prompt": prompt_tokens,
            "completion": completion_tokens,
            "tps": round(tps, 1) if tps else None,
            "window_tokens": window_tokens,
            "window_messages": window_messages,
            "session": session,
            "kind": kind,
            "user_words": user_words,
        }
        with open(os.path.join(STATE_DIR, "metrics.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
    except OSError:
        pass


def index_loop():
    """Background indexer: keeps FTS5 current as containers land (quiet)."""
    while True:
        time.sleep(60)
        try:
            index.index_new(quiet=True)
        except Exception as e:
            print(f"  index loop: {e}")


def approx_tokens(text):
    return len(text) // 4


def estimate_summary_ram(summaries):
    tokens = sum(approx_tokens(s) for s in summaries)
    return (tokens * BYTES_PER_TOKEN) / (1024 ** 3)


def call_ollama_chat(model, messages, stream=False):
    data = json.dumps({
        "model": model,
        "messages": messages,
        "stream": stream,
    }).encode()

    req = urllib.request.Request(
        f"{OLLAMA_URL}/api/chat",
        data=data,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            if stream:
                return resp
            return json.loads(resp.read())
    except (urllib.error.URLError, OSError) as e:
        print(f"  Ollama error: {e}", file=sys.stderr)
        return None


def merge_summaries(model, summaries):
    if len(summaries) <= 1:
        return summaries
    combined = "\n\n".join(summaries)
    print("  Merging old summaries...", end="", flush=True)
    result = call_ollama_chat(model, [
        {"role": "system", "content": "Merge these summaries into one compact summary, keeping all key facts, decisions, and important details. Be very compact."},
        {"role": "user", "content": f"Merge:\n\n{combined}"},
    ])
    if result:
        merged = result["message"]["content"]
        print(" done.")
        return [merged]
    print(" failed.")
    return summaries


def maybe_summarize(messages, model, context_limit, project=""):
    state = conversation_state
    keep_recent = min(context_limit // 4, 8192)
    keep_count = max(keep_recent // 4, 2)

    if len(messages) <= keep_count + 2:
        return messages, False

    system_msg = messages[0] if messages[0]["role"] == "system" else None
    chat_messages = messages[1:] if system_msg else messages

    if len(chat_messages) <= keep_count + 2:
        return messages, False

    old_messages = chat_messages[:-keep_count]
    recent_messages = chat_messages[-keep_count:]

    conversation = ""
    for msg in old_messages:
        role = msg["role"].upper()
        conversation += f"{role}: {msg['content']}\n\n"

    print("  Summarizing context...", end="", flush=True)
    result = call_ollama_chat(model, [
        {"role": "system", "content": "Summarize this conversation comprehensively, preserving ALL key facts, decisions, code snippets, file paths, error messages, and important context. Include enough detail that someone reading the summary would have a complete understanding of the full conversation history. Do not skip or abbreviate any important information. Be thorough and detailed."},
        {"role": "user", "content": f"Summarize:\n\n{conversation}"},
    ])
    if not result:
        print(" failed.")
        return messages, False

    summary = result["message"]["content"]
    print(" done.")

    # v5: capture every compact into compacts.md (the quick-grab layer)
    try:
        store.append_compact(model, summary, project=project)
    except Exception as e:
        print(f"  compact capture error: {e}")

    state["summaries"].append(summary)
    state["compaction_count"] += 1

    if state["compaction_count"] % 10 == 0 and state["summaries"]:
        save_summaries_to_disk()

    while len(state["summaries"]) > MAX_SUMMARIES:
        state["summaries"] = merge_summaries(model, state["summaries"])

    while estimate_summary_ram(state["summaries"]) > get_max_summary_ram_gb(state.get("mode", "desktop")) and len(state["summaries"]) > 1:
        state["summaries"] = merge_summaries(model, state["summaries"])

    new_messages = []
    if system_msg:
        new_messages.append(system_msg)

    if state["summaries"]:
        all_summaries = "\n\n".join(state["summaries"])
        new_messages.append({
            "role": "system",
            "content": f"[Previous conversation summaries]\n{all_summaries}",
        })

    new_messages.extend(recent_messages)
    return new_messages, True


class ProxyHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_GET(self):
        if self.path in ("/v1/models", "/v1/model"):
            resp_body = json.dumps({
                "object": "list",
                "data": [{"id": "local-model", "object": "model", "owned_by": "ollama"}],
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(resp_body)
        elif self.path == "/":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"Trinity proxy running")
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length)

        try:
            data = json.loads(body)
        except json.JSONDecodeError:
            self.send_response(400)
            self.end_headers()
            return

        if self.path == "/v1/chat/completions":
            self.handle_chat(data)
        elif self.path == "/api/chat":
            self.handle_chat(data)
        else:
            print(f"  404: {self.path}")
            self.send_response(404)
            self.end_headers()

    def handle_chat(self, data):
        with conversation_lock:
            conversation_state["last_activity"] = time.time()
            if conversation_state["on_disk"]:
                load_summaries_from_disk()

        messages = data.get("messages", [])
        model = data.get("model", "")
        stream = data.get("stream", False)

        # Identity headers from the OpenCode plugin (optional - standalone
        # clients just fall back to the defaults)
        self._trinity = {
            "session": self.headers.get("X-Trinity-Session") or "",
            "project": self.headers.get("X-Trinity-Project") or "",
            "kind": self.headers.get("X-Trinity-Kind") or "",
        }
        project = self._trinity["project"] or MEMORY_PROJECT

        model_lower = model.lower()
        needs_tools_strip = any(n in model_lower for n in NO_TOOLS_MODELS)
        if needs_tools_strip:
            data.pop("tools", None)
            data.pop("tool_choice", None)
            for msg in messages:
                msg.pop("tool_calls", None)
                if msg.get("role") == "tool":
                    msg["role"] = "user"
                    msg["content"] = f"[Tool result: {msg.get('content', '')}]"
        else:
            for msg in messages:
                if msg.get("role") == "assistant" and "tool_calls" in msg:
                    msg["tool_calls"] = [
                        {
                            "function": {
                                "name": tc.get("function", {}).get("name", ""),
                                "arguments": json.loads(tc["function"]["arguments"]) if isinstance(tc.get("function", {}).get("arguments"), str) else tc.get("function", {}).get("arguments", {})
                            }
                        }
                        for tc in msg["tool_calls"]
                    ]
                if msg.get("role") == "tool":
                    msg.pop("tool_call_id", None)

        with conversation_lock:
            state = conversation_state
            context_limit = state.get("context_limit", 32768)
            summarized = False

            if MEMORY_ENABLED:
                # v5: our window is the truth. Fresh messages are written
                # through to day.md the moment they appear; eviction at 99%
                # only shrinks the window (storage already has everything).
                messages, fresh = migrate.reconcile(messages, state.get("messages") or [])
                if fresh:
                    try:
                        store.append_fresh(model or "unknown", project, fresh)
                    except Exception as e:
                        print(f"  write-through error: {e}")
                token_count = sum(approx_tokens(m.get("content", "")) for m in messages)
                messages, migrated, _ = migrate.maybe_migrate(
                    messages, context_limit, model or "unknown", project,
                    session=self._trinity["session"],
                )
                if migrated:
                    token_count = sum(approx_tokens(m.get("content", "")) for m in messages)
                    summarized = True  # window shrank -> persist it
                elif token_count > context_limit:
                    messages, summarized = maybe_summarize(messages, model, context_limit, project)
                    if summarized:
                        token_count = sum(approx_tokens(m.get("content", "")) for m in messages)
            else:
                token_count = sum(approx_tokens(m.get("content", "")) for m in messages)
                if token_count > context_limit:
                    messages, summarized = maybe_summarize(messages, model, context_limit, project)
                    if summarized:
                        token_count = sum(approx_tokens(m.get("content", "")) for m in messages)

            state["messages"] = messages
            state["total_approx_tokens"] = token_count
            if summarized:
                save_state()

        roles = [m.get("role", "?") for m in messages]
        print(f"  Messages: {roles}")

        # size of the latest user message (dashboard: avg message in words)
        self._user_words = 0
        for msg in reversed(messages):
            if msg.get("role") == "user":
                self._user_words = len(str(msg.get("content") or "").split())
                break

        # Layer 1: always-on store overview - injected per request, never persisted
        outgoing = messages
        if MEMORY_ENABLED:
            try:
                overview = recall.overview()
                if overview and overview != "[Trinity store: empty]":
                    block = {"role": "system", "content": overview}
                    if outgoing and outgoing[0].get("role") == "system":
                        outgoing = [outgoing[0], block] + outgoing[1:]
                    else:
                        outgoing = [block] + outgoing
            except Exception as e:
                print(f"  overview error: {e}")

        if stream:
            self.handle_chat_stream(data, outgoing, needs_tools_strip)
        else:
            self.handle_chat_sync(data, outgoing, needs_tools_strip)

    def handle_chat_sync(self, data, messages, strip_tools=False):
        data["messages"] = messages
        if "tools" in data:
            print(f"  Tools: {len(data['tools'])} definitions sent to Ollama")
        ollama_data = json.dumps(data).encode()

        req = urllib.request.Request(
            f"{OLLAMA_URL}/api/chat",
            data=ollama_data,
            headers={"Content-Type": "application/json"},
        )

        try:
            with urllib.request.urlopen(req, timeout=300) as resp:
                ollama_resp = json.loads(resp.read())
        except (urllib.error.URLError, OSError) as e:
            self.send_response(502)
            self.end_headers()
            self.wfile.write(json.dumps({"error": str(e)}).encode())
            return

        message = ollama_resp.get("message", {})
        if strip_tools:
            message.pop("tool_calls", None)
        elif "tool_calls" in message:
            for tc in message["tool_calls"]:
                if "function" in tc and "arguments" in tc["function"]:
                    if not isinstance(tc["function"]["arguments"], str):
                        tc["function"]["arguments"] = json.dumps(tc["function"]["arguments"])

        has_tool_calls = "tool_calls" in message and message["tool_calls"]
        finish_reason = "tool_calls" if has_tool_calls else "stop"

        if has_tool_calls:
            print(f"  Model returned {len(message['tool_calls'])} tool call(s)")

        openai_resp = {
            "id": "chatcmpl-trinity",
            "object": "chat.completion",
            "model": data.get("model", ""),
            "choices": [{
                "index": 0,
                "message": message,
                "finish_reason": finish_reason,
            }],
            "usage": {
                "prompt_tokens": conversation_state["total_approx_tokens"],
                "completion_tokens": approx_tokens(ollama_resp.get("message", {}).get("content", "")),
                "total_tokens": 0,
            },
        }
        openai_resp["usage"]["total_tokens"] = (
            openai_resp["usage"]["prompt_tokens"] + openai_resp["usage"]["completion_tokens"]
        )

        state = conversation_state
        state["total_prompt_tokens"] += openai_resp["usage"]["prompt_tokens"]
        state["total_completion_tokens"] += openai_resp["usage"]["completion_tokens"]
        state["request_count"] += 1
        print(f"  [{state['request_count']}] in:{openai_resp['usage']['prompt_tokens']:,} out:{openai_resp['usage']['completion_tokens']:,} | total: {state['total_prompt_tokens']:,} prompt + {state['total_completion_tokens']:,} completion")

        eval_count = ollama_resp.get("eval_count", 0)
        eval_dur = ollama_resp.get("eval_duration", 0)
        tps = (eval_count / (eval_dur / 1e9)) if eval_count and eval_dur else None
        record_metric(
            prompt_tokens=openai_resp["usage"]["prompt_tokens"],
            completion_tokens=openai_resp["usage"]["completion_tokens"],
            tps=tps,
            window_tokens=state["total_approx_tokens"],
            window_messages=len(state["messages"]),
            model=data.get("model", ""),
            session=self._trinity["session"],
            kind=self._trinity["kind"],
            user_words=getattr(self, "_user_words", 0),
        )

        resp_body = json.dumps(openai_resp).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(resp_body)

    def handle_chat_stream(self, data, messages, strip_tools=False):
        data["messages"] = messages
        data["stream"] = True
        if "tools" in data:
            print(f"  Tools: {len(data['tools'])} definitions sent to Ollama")
        ollama_data = json.dumps(data).encode()

        req = urllib.request.Request(
            f"{OLLAMA_URL}/api/chat",
            data=ollama_data,
            headers={"Content-Type": "application/json"},
        )

        try:
            with urllib.request.urlopen(req, timeout=300) as resp:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()

                saw_tool_calls = False
                first_chunk = True
                for line in resp:
                    if line:
                        try:
                            chunk = json.loads(line)
                            if chunk.get("done"):
                                eval_count = chunk.get("eval_count", 0)
                                eval_dur = chunk.get("eval_duration", 0)
                                tps = (eval_count / (eval_dur / 1e9)) if eval_count > 0 and eval_dur > 0 else None
                                if tps:
                                    print(f"  T/S: {tps:.1f} | tokens: {eval_count} | prompt eval: {chunk.get('prompt_eval_count', 0)}")
                                record_metric(
                                    prompt_tokens=chunk.get("prompt_eval_count", 0),
                                    completion_tokens=eval_count,
                                    tps=tps,
                                    window_tokens=conversation_state.get("total_approx_tokens", 0),
                                    window_messages=len(conversation_state.get("messages", [])),
                                    model=data.get("model", ""),
                                    session=getattr(self, "_trinity", {}).get("session", ""),
                                    kind=getattr(self, "_trinity", {}).get("kind", ""),
                                    user_words=getattr(self, "_user_words", 0),
                                )
                                continue
                            delta = chunk.get("message", {})
                            if "tool_calls" in delta:
                                saw_tool_calls = True
                                for tc in delta["tool_calls"]:
                                    if "function" in tc and "arguments" in tc["function"]:
                                        if not isinstance(tc["function"]["arguments"], str):
                                            tc["function"]["arguments"] = json.dumps(tc["function"]["arguments"])
                            if first_chunk:
                                first_chunk = False
                            else:
                                delta.pop("role", None)
                            openai_chunk = {
                                "id": "chatcmpl-trinity",
                                "object": "chat.completion.chunk",
                                "model": data.get("model", ""),
                                "choices": [{
                                    "index": 0,
                                    "delta": delta,
                                    "finish_reason": None,
                                }],
                            }
                            self.wfile.write(f"data: {json.dumps(openai_chunk)}\n\n".encode())
                            self.wfile.flush()
                        except json.JSONDecodeError:
                            pass

                finish = "tool_calls" if saw_tool_calls else "stop"
                if saw_tool_calls:
                    print(f"  Model streamed tool calls")
                done_chunk = {
                    "id": "chatcmpl-trinity",
                    "object": "chat.completion.chunk",
                    "model": data.get("model", ""),
                    "choices": [{
                        "index": 0,
                        "delta": {},
                        "finish_reason": finish,
                    }],
                }
                self.wfile.write(f"data: {json.dumps(done_chunk)}\n\n".encode())
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()

        except (urllib.error.URLError, OSError) as e:
            print(f"  ERROR: {e}")
            try:
                self.send_response(502)
                self.end_headers()
                self.wfile.write(json.dumps({"error": str(e)}).encode())
            except OSError:
                pass


def main():
    context_limit = 65536
    mode = "desktop"

    for arg in sys.argv[1:]:
        if arg in ("desktop", "server"):
            mode = arg
        elif arg.isdigit():
            context_limit = int(arg)

    conversation_state["context_limit"] = context_limit
    conversation_state["mode"] = mode
    load_state()

    max_ram = get_max_summary_ram_gb(mode)
    total_ram = detect_total_ram_gb()
    pct = int(MAX_SUMMARY_RAM_PCT.get(mode, 0.30) * 100)

    server = HTTPServer(("127.0.0.1", PROXY_PORT), ProxyHandler)
    print(f"Trinity proxy running on http://127.0.0.1:{PROXY_PORT}")
    print(f"Forwarding to Ollama at {OLLAMA_URL}")
    print(f"Mode: {mode} | Context: {context_limit:,} tokens")
    print(f"RAM: {max_ram}GB ({pct}% of {total_ram}GB) | Idle timeout: {IDLE_TIMEOUT_SEC // 60}min")

    if os.environ.get("TRINITY_AUTO_UPDATE", "0") == "1":
        try:
            import updater
            res = updater.check(force=True)
            if res.get("update_available"):
                print("  update: newer commit found - pulling...")
                print("  " + str(updater.apply().get("output", "")).strip())
        except Exception as e:
            print(f"  update check failed: {e}")

    if MEMORY_ENABLED:
        Thread(target=index_loop, daemon=True).start()

    if os.environ.get("TRINITY_DASHBOARD", "1") != "0":
        try:
            import dashboard
            Thread(target=dashboard.start_dashboard, daemon=True).start()
            if os.environ.get("TRINITY_DASHBOARD_OPEN", "1") != "0":
                Timer(1.5, lambda: __import__("webbrowser").open(dashboard.url())).start()
            print(f"Dashboard: {dashboard.url()}")
        except Exception as e:
            print(f"  dashboard failed to start: {e}")

    print("Press Ctrl+C to stop\n")

    idle_thread = Thread(target=idle_checker, daemon=True)
    idle_thread.start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nSaving state...")
        save_state()
        print("Stopping proxy...")
        server.shutdown()


if __name__ == "__main__":
    main()

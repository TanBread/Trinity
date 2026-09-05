from hardware import detect_hardware
from optimizer import optimize_model
import subprocess
import json
import sys
import urllib.request
import urllib.error
import time
import os

def ollama_request(endpoint, data=None, timeout=5):
    """Make a request to Ollama API."""
    url = f"http://localhost:11434/{endpoint}"
    if data:
        req = urllib.request.Request(
            url,
            data=json.dumps(data).encode(),
            headers={"Content-Type": "application/json"}
        )
    else:
        req = urllib.request.Request(url)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read())
    except (urllib.error.URLError, OSError):
        return None

def is_ollama_running():
    return ollama_request("api/tags") is not None

def start_ollama():
    try:
        subprocess.Popen(
            ["ollama", "serve"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
        for _ in range(5):
            time.sleep(1)
            if is_ollama_running():
                return True
    except (FileNotFoundError, OSError):
        pass
    return False

def list_models():
    data = ollama_request("api/tags")
    if not data:
        return []
    return [m["name"] for m in data.get("models", [])]

def get_model_size(name):
    n = name.lower()
    for pattern, size in [(":0.5b", 0.5), (":1b", 1), ("-1b", 1), (":3b", 3), ("-3b", 3),
                          (":7b", 7), ("-7b", 7), (":8b", 8), ("-8b", 8), (":9b", 9), ("-9b", 9),
                          (":13b", 13), ("-13b", 13), (":14b", 14), ("-14b", 14),
                          (":30b", 30), (":34b", 34), (":70b", 70)]:
        if pattern in n:
            return size
    return 8

def create_optimized_model(base_model, config, new_name):
    """Create an optimized Ollama model with optimal parameters."""
    lines = [
        f"FROM {base_model}",
        f"PARAMETER num_ctx {config['context_length']}",
        f"PARAMETER num_batch {config['batch_size']}",
    ]

    result = subprocess.run(
        ["ollama", "show", base_model, "--modelfile"],
        capture_output=True, text=True, timeout=30
    )
    if result.returncode == 0:
        in_template = False
        template_lines = []
        for line in result.stdout.split("\n"):
            if line.startswith("TEMPLATE "):
                in_template = True
                template_lines.append(line[len("TEMPLATE "):])
            elif in_template:
                if line.startswith("SYSTEM ") or line.startswith("PARAMETER ") or line.startswith("LICENSE "):
                    in_template = False
                else:
                    template_lines.append(line)
        if template_lines:
            lines.append("TEMPLATE " + "\n".join(template_lines))

    modelfile = "\n".join(lines) + "\n"

    modelfile_path = os.path.join(os.environ.get("TEMP", "."), "TinyTuner_Modelfile")
    with open(modelfile_path, "w") as f:
        f.write(modelfile)

    print(f"  Creating {new_name}...")
    result = subprocess.run(
        ["ollama", "create", new_name, "-f", modelfile_path],
        capture_output=True, text=True, timeout=120
    )
    try:
        os.remove(modelfile_path)
    except OSError:
        pass

    if result.returncode != 0:
        print(f"  Error: {result.stderr.strip()}")
        return False
    return True

def ollama_chat(model, messages, stream=True):
    """Call Ollama chat API."""
    data = {"model": model, "messages": messages, "stream": stream}
    url = "http://localhost:11434/api/chat"
    req = urllib.request.Request(
        url,
        data=json.dumps(data).encode(),
        headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            if stream:
                full_content = ""
                for line in resp:
                    if line:
                        chunk = json.loads(line)
                        token = chunk.get("message", {}).get("content", "")
                        full_content += token
                        print(token, end="", flush=True)
                print()
                return {"message": {"content": full_content}}
            else:
                return json.loads(resp.read())
    except (urllib.error.URLError, OSError) as e:
        print(f"\nError: {e}")
        return None

def count_tokens_approx(text):
    return len(text) // 4

def run_chat(model, context_limit):
    """Run the summarizing chat loop."""
    keep_recent = min(context_limit // 4, 8192)
    max_summary_ram_gb = 4
    bytes_per_token = 150

    def estimate_ram(summaries):
        tokens = sum(count_tokens_approx(s) for s in summaries)
        return (tokens * bytes_per_token) / (1024**3)

    def merge_summaries(summaries):
        if len(summaries) <= 1:
            return summaries
        combined = "\n\n".join(summaries)
        print("  Merging old summaries...", end="", flush=True)
        result = ollama_chat(model, [
            {"role": "system", "content": "Merge these summaries into one compact summary, keeping all key facts, decisions, and important details."},
            {"role": "user", "content": f"Merge these summaries:\n\n{combined}"}
        ], stream=False)
        if result:
            merged = result["message"]["content"]
            print(" done.")
            return [merged]
        print(" failed.")
        return summaries

    def summarize(messages, summaries):
        if len(messages) <= 2:
            return messages, summaries
        system_msg = messages[0] if messages[0]["role"] == "system" else None
        chat_msgs = messages[1:] if system_msg else messages
        if len(chat_msgs) <= 4:
            return messages, summaries

        old = chat_msgs[:-keep_recent // 4]
        recent = chat_msgs[-keep_recent // 4:]
        if not old:
            return messages, summaries

        conversation = "".join(f"{m['role'].upper()}: {m['content']}\n\n" for m in old)
        print("  Summarizing...", end="", flush=True)
        result = ollama_chat(model, [
            {"role": "system", "content": "Summarize this conversation concisely, keeping key facts, decisions, and important details. Be compact but preserve meaning."},
            {"role": "user", "content": f"Summarize:\n\n{conversation}"}
        ], stream=False)
        if not result:
            print(" failed.")
            return messages, summaries

        summaries.append(result["message"]["content"])
        print(" done.")

        while estimate_ram(summaries) > max_summary_ram_gb and len(summaries) > 1:
            summaries = merge_summaries(summaries)

        new_msgs = []
        if system_msg:
            new_msgs.append(system_msg)
        if summaries:
            new_msgs.append({"role": "system", "content": f"[Previous conversation summaries]\n{'\\n\\n'.join(summaries)}"})
        new_msgs.extend(recent)
        return new_msgs, summaries

    print(f"\n=== Chat: {model} ===")
    print(f"Context: {context_limit:,} tokens | Summarizes at {context_limit:,} tokens")
    print(f"Commands: 'quit' to exit, 'clear' to reset, 'stats' to see summary info\n")

    messages = []
    summaries = []

    while True:
        try:
            user_input = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nGoodbye!")
            break

        if user_input.lower() == "quit":
            break
        if user_input.lower() == "clear":
            messages, summaries = [], []
            print("Context cleared.\n")
            continue
        if user_input.lower() == "stats":
            print(f"  Messages: {len(messages)}")
            print(f"  Summaries: {len(summaries)} ({estimate_ram(summaries):.2f} GB)")
            print(f"  Approx tokens: {count_tokens_approx(json.dumps(messages)):,}")
            continue
        if not user_input:
            continue

        messages.append({"role": "user", "content": user_input})

        token_count = count_tokens_approx(json.dumps(messages))
        if token_count > context_limit:
            messages, summaries = summarize(messages, summaries)

        print("Assistant: ", end="", flush=True)
        result = ollama_chat(model, messages)
        if result:
            messages.append({"role": "assistant", "content": result["message"]["content"]})
        print()

def start_proxy(context_limit):
    """Start the summarization proxy for OpenCode."""
    import subprocess
    proxy_script = os.path.join(os.path.dirname(__file__), "proxy.py")
    if not os.path.exists(proxy_script):
        print("  Error: proxy.py not found")
        return
    print(f"\n  Starting proxy on port 11435 (context: {context_limit:,} tokens)...")
    print(f"  OpenCode will auto-connect. Press Ctrl+C to stop.\n")
    try:
        subprocess.run(
            [sys.executable, proxy_script, str(context_limit)],
            cwd=os.path.dirname(__file__) or ".",
        )
    except KeyboardInterrupt:
        print("\n  Proxy stopped.")


def update_opencode_config(model_name, context_limit):
    """Write/update opencode.json with only installed models."""
    config_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "opencode.json")

    installed = list_models()
    models = {}
    for m in installed:
        size = get_model_size(m)
        label = m
        if m == model_name:
            label = f"{m} (TinyTuned)"
        models[m] = {
            "name": label,
            "limit": {
                "context": context_limit if m == model_name else min(int(context_limit / 4), 8192),
                "output": min(context_limit // 4, 8192)
            }
        }

    config = {
        "$schema": "https://opencode.ai/config.json",
        "compaction": {"auto": False},
        "provider": {
            "ollama": {
                "npm": "@ai-sdk/openai-compatible",
                "name": "Ollama (local via TinyTuner)",
                "options": {
                    "baseURL": "http://localhost:11435/v1"
                },
                "models": models
            }
        }
    }
    try:
        with open(config_path, "w") as f:
            json.dump(config, f, indent=2)
        print(f"  Updated {config_path}")
    except OSError as e:
        print(f"  Warning: Could not write opencode.json: {e}")


def main():
    print("=== TinyTuner ===\n")

    hardware = detect_hardware()
    print(f"GPU:  {hardware['gpu_name']} ({hardware['vram_gb']}GB VRAM)")
    print(f"RAM:  {hardware['ram_gb']}GB")
    print(f"CUDA: {'Yes' if hardware['cuda_available'] else 'No'}\n")

    if not is_ollama_running():
        print("Starting Ollama...")
        if not start_ollama():
            print("Error: Cannot start Ollama. Run 'ollama serve' manually.")
            input("\nPress Enter to exit...")
            return
    print("Ollama running.\n")

    models = list_models()
    if not models:
        print("No Ollama models found. Pull one first:")
        print("  ollama pull granite4.1:8b")
        print("  ollama pull qwen3.5:9b")
        input("\nPress Enter to exit...")
        return

    print("Installed models:")
    for i, m in enumerate(models, 1):
        size = get_model_size(m)
        print(f"  {i}. {m} (~{size}B)")
    print()

    while True:
        try:
            choice = input("Select model number: ")
            idx = int(choice) - 1
            if 0 <= idx < len(models):
                model_name = models[idx]
                break
        except (ValueError, IndexError):
            pass
        print("Invalid selection")

    model_size = get_model_size(model_name)
    print(f"\nSelected: {model_name} ({model_size}B)")

    while True:
        goal = input("\nOptimize for (speed/quality/balanced): ").lower().strip()
        if goal in ("speed", "quality", "balanced"):
            break
        print("Enter speed, quality, or balanced")

    config = optimize_model(hardware, model_size, goal)

    print(f"\n--- Optimization ---")
    print(f"Quantization:  {config['quantization']} (~{config['estimated_model_gb']}GB)")
    print(f"GPU layers:    {config['gpu_layers']} ({config['offload_note']})")
    print(f"Context:       {config['context_length']:,} tokens")
    print(f"Batch:         {config['batch_size']}")
    if config.get("use_summarizer"):
        print(f"Summarizer:    Self-summarize | Effective ~{config['effective_context']:,} tokens")

    optimized_name = f"{model_name}-tinytuner"
    print(f"\n--- Applying ---")

    if not create_optimized_model(model_name, config, optimized_name):
        print("Failed to create optimized model.")
        input("\nPress Enter to exit...")
        return

    print(f"  Created: {optimized_name}")

    # Update opencode.json with the correct model and context
    update_opencode_config(optimized_name, config["context_length"])

    print(f"\nWhat next?")
    print(f"  1. Chat here (with auto-summarization)")
    print(f"  2. Start proxy for OpenCode (port 11435)")
    print(f"  3. Both (proxy + chat)")

    while True:
        choice = input("\nChoice (1/2/3): ").strip()
        if choice in ("1", "2", "3"):
            break
        print("Enter 1, 2, or 3")

    if choice in ("2", "3"):
        start_proxy(config["context_length"])
        if choice == "3":
            run_chat(optimized_name, config["context_length"])
    else:
        run_chat(optimized_name, config["context_length"])

if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"\nError: {e}")
        import traceback
        traceback.print_exc()
        input("\nPress Enter to exit...")

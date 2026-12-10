#!/usr/bin/env python3
"""Refresh opencode.json to only list installed Ollama models."""
import json
import subprocess
import os

OLLAMA_URL = "http://localhost:11435/v1"
CONFIG_PATH = os.path.join(os.path.dirname(__file__), "..", "opencode.json")


def list_models():
    try:
        result = subprocess.run(["ollama", "list"], capture_output=True, text=True, timeout=5)
        if result.returncode == 0:
            models = []
            for line in result.stdout.strip().split("\n")[1:]:
                parts = line.split()
                if parts:
                    models.append(parts[0])
            return models
    except Exception:
        pass
    return []


def get_model_size(name):
    n = name.lower()
    for pattern, size in [(":0.5b", 0.5), (":1b", 1), (":3b", 3), (":7b", 7),
                          (":8b", 8), (":9b", 9), (":13b", 13), (":14b", 14),
                          (":30b", 30), (":34b", 34), (":70b", 70)]:
        if pattern in n:
            return size
    return 8


def main():
    models = list_models()
    if not models:
        print("No Ollama models found or Ollama not running.")
        return

    model_dict = {}
    for m in models:
        size = get_model_size(m)
        ctx = 65536 if "trinity" in m or "coder" in m else 8192
        model_dict[m] = {
            "name": m,
            "limit": {"context": ctx, "output": min(ctx // 4, 8192)}
        }

    # NOTE (Dec 2026): compaction.auto:false was removed. It applied
    # project-wide and bricked cloud sessions (stuck at 100% context with
    # nothing to compact them). Re-add ONLY when the real fix ships:
    # proxy reports post-migration usage in stream responses, so OpenCode's
    # meter reflects the evicted window and Trinity owns memory end-to-end.
    config = {
        "$schema": "https://opencode.ai/config.json",
        "provider": {
            "ollama": {
                "npm": "@ai-sdk/openai-compatible",
                "name": "Ollama (local via Trinity)",
                "options": {"baseURL": OLLAMA_URL},
                "models": model_dict
            }
        }
    }

    os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
    with open(CONFIG_PATH, "w") as f:
        json.dump(config, f, indent=2)

    print(f"Updated {CONFIG_PATH}")
    print(f"Models: {', '.join(models)}")


if __name__ == "__main__":
    main()

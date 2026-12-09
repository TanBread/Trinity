"""
Trinity Store - day-sharded verbatim containers.
Files are the truth: append-only, human-readable, sync-safe (never rewrite a closed file).
Naming: store/YYYY-MM-DD/HHMMSS_<model>_<project>.md
Stdlib only. Plain text - no pickle, no serialization limits.
Timezone policy: local time, single policy (never mixed).
"""

import json
import os
import re
import time

# Store root: TRINITY_STORE env var can point at a Drive/Samba mount.
# Falls back to %APPDATA%\Trinity\store.
STATE_DIR = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "Trinity")
STORE_ROOT = os.environ.get("TRINITY_STORE") or os.path.join(STATE_DIR, "store")

ILLEGAL_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
MSG_HEADER = re.compile(r"^## \[(\d{2}:\d{2}:\d{2})\] ([a-z]+)\s*$", re.M)


def sanitize(name):
    """Windows-illegal filename chars -> '-'. Empty -> 'unnamed'."""
    name = ILLEGAL_CHARS.sub("-", str(name)).strip(" .")
    return name or "unnamed"


def approx_tokens(text):
    return len(text) // 4


def day_dirname(dt):
    return time.strftime("%Y-%m-%d", dt)


def container_filename(dt, model, project):
    """HHMMSS_<model>_<project>.md - immutable machine keys, sorts chronologically."""
    return f"{time.strftime('%H%M%S', dt)}_{sanitize(model)}_{sanitize(project)}.md"


def open_container(model, project, now=None, root=None, session=None):
    """Create a NEW session container. Returns its path.
    Always creates a new file - never rewrites an existing one (sync-safe)."""
    root = root or STORE_ROOT
    now = now or time.localtime()
    day_dir = os.path.join(root, day_dirname(now))
    os.makedirs(day_dir, exist_ok=True)
    path = os.path.join(day_dir, container_filename(now, model, project))
    n = 1
    base = path
    while os.path.exists(path):  # same-second collision: suffix
        path = base[:-3] + f"_{n}.md"
        n += 1
    header = (
        "---\n"
        f"created: {time.strftime('%Y-%m-%dT%H:%M:%S', now)}\n"
        f"model: {sanitize(model)}\n"
        f"project: {sanitize(project)}\n"
        + (f"session: {sanitize(session)}\n" if session else "")
        + "---\n\n"
    )
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(header)
    print(f"  store: opened {os.path.relpath(path, root)}")
    return path


def append_message(path, role, content, tool_calls=None, now=None):
    """Append one message verbatim. tool_calls ride along as a fenced JSON block
    (caller migrates call/result pairs atomically - never split them)."""
    ts = time.strftime("%H:%M:%S", now or time.localtime())
    parts = [f"## [{ts}] {role}\n\n"]
    if content:
        parts.append(str(content))
    if tool_calls:
        parts.append("\n\n```json\n" + json.dumps(tool_calls, ensure_ascii=False) + "\n```")
    parts.append("\n\n")
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        f.write("".join(parts))


def close_container(path, message_count=0, token_count=0):
    """Append the footer (counts). Still an append - closed files are immutable."""
    footer = (
        "\n---\n"
        f"closed: {time.strftime('%Y-%m-%dT%H:%M:%S')}\n"
        f"messages: {message_count}\n"
        f"tokens: {token_count}\n"
        "---\n"
    )
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        f.write(footer)
    print(f"  store: closed ({message_count} msgs, ~{token_count} tokens)")


def read_messages(path):
    """Parse a container back into message dicts (for recall display / replay)."""
    with open(path, "r", encoding="utf-8") as f:
        text = f.read()
    # strip frontmatter + footer
    text = re.sub(r"^---\n.*?\n---\n", "", text, count=1, flags=re.S)
    text = re.split(r"\n---\n(closed|messages|tokens)", text)[0]
    matches = list(MSG_HEADER.finditer(text))
    messages = []
    for i, m in enumerate(matches):
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        body = text[start:end].strip()
        tool_calls = None
        fence = re.search(r"```json\n(.*?)\n```", body, re.S)
        if fence:
            try:
                tool_calls = json.loads(fence.group(1))
            except json.JSONDecodeError:
                tool_calls = None
            body = body[: fence.start()].strip()
        messages.append({
            "time": m.group(1),
            "role": m.group(2),
            "content": body,
            "tool_calls": tool_calls,
        })
    return messages


def list_days(root=None):
    """Sorted day directories (chronological)."""
    root = root or STORE_ROOT
    if not os.path.isdir(root):
        return []
    return sorted(
        d for d in os.listdir(root)
        if re.match(r"^\d{4}-\d{2}-\d{2}$", d)
        and os.path.isdir(os.path.join(root, d))
    )


def list_sessions(day, root=None):
    """Sorted session containers within a day."""
    root = root or STORE_ROOT
    day_dir = os.path.join(root, day)
    if not os.path.isdir(day_dir):
        return []
    return sorted(f for f in os.listdir(day_dir) if f.endswith(".md"))


def read_session(day, name, root=None):
    """Raw text of one container."""
    root = root or STORE_ROOT
    with open(os.path.join(root, day, name), "r", encoding="utf-8") as f:
        return f.read()


if __name__ == "__main__":
    # smoke run: python store.py
    p = open_container("demo-model", "smoke-test")
    append_message(p, "user", "Hello, Trinity.")
    append_message(p, "assistant", "Filed away.")
    close_container(p, message_count=2, token_count=8)
    for msg in read_messages(p):
        print(msg)

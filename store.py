"""
Trinity Store - day-first, model-inside-day, split raw vs compacts.

New scheme (v5):
    store/
    └── 2026-12-10/                    day (sortable, newest sorts top)
        └── mimo-v2.6-latest/          sanitized model folder
            ├── day.md                 raw stream, entries: ## HHMMSS [project] role
            └── compacts.md            compacts: ## HHMMSS [project] compact

Legacy scheme (v1, still readable/indexable, never written):
    store/2026-12-08/143022_model_project.md

Philosophy: Trinity sorts and stores, it does not analyze. Compacts are the
quick-grab layer (search them first); raw days are for when you are close.
Stdlib only. Append-only. Local-time policy (never mixed).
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
# legacy entry:  ## [14:30:22] user
LEGACY_HEADER = re.compile(r"^## \[(\d{2}:\d{2}:\d{2})\] ([a-z]+)\s*$", re.M)
# new entry:     ## 143022 [voila] user   (role may be "compact")
NEW_HEADER = re.compile(r"^## (\d{6}) \[([^\]]*)\] ([a-z]+)\s*$", re.M)
FRONTMATTER = re.compile(r"^---\n.*?\n---\n", re.S)


def sanitize(name):
    """Windows-illegal filename chars -> '-'. Empty -> 'unnamed'."""
    name = ILLEGAL_CHARS.sub("-", str(name)).strip(" .")
    return name or "unnamed"


def approx_tokens(text):
    return len(text) // 4


# --------------------------------------------------------------------------
# new scheme (v5)
# --------------------------------------------------------------------------

def day_dirname(dt):
    return time.strftime("%Y-%m-%d", dt)


def model_dirname(model):
    """Folder per model: sanitized, size lives in the name if the model has it."""
    return sanitize(model)


def session_file(dt, model, root=None):
    """Path to day.md for (day, model). Creates dirs + file header if new.
    Append-only: an existing file is returned untouched."""
    root = root or STORE_ROOT
    model_dir = os.path.join(root, day_dirname(dt), model_dirname(model))
    os.makedirs(model_dir, exist_ok=True)
    path = os.path.join(model_dir, "day.md")
    if not os.path.exists(path):
        header = (
            "---\n"
            f"model: {sanitize(model)}\n"
            f"day: {day_dirname(dt)}\n"
            f"created: {time.strftime('%Y-%m-%dT%H:%M:%S', dt)}\n"
            "---\n\n"
        )
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(header)
    return path


def compact_file(dt, model, root=None):
    """Path to compacts.md for (day, model). Same append-only rules."""
    root = root or STORE_ROOT
    model_dir = os.path.join(root, day_dirname(dt), model_dirname(model))
    os.makedirs(model_dir, exist_ok=True)
    path = os.path.join(model_dir, "compacts.md")
    if not os.path.exists(path):
        header = (
            "---\n"
            f"model: {sanitize(model)}\n"
            f"day: {day_dirname(dt)}\n"
            "kind: compacts\n"
            "---\n\n"
        )
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(header)
    return path


def append_entry(path, role, content, tool_calls=None, project="", now=None):
    """Append one raw message to day.md: ## HHMMSS [project] role (military time)."""
    stamp = time.strftime("%H%M%S", now or time.localtime())
    parts = [f"## {stamp} [{sanitize(project) if project else '-'}] {role}\n\n"]
    if content:
        parts.append(str(content))
    if tool_calls:
        parts.append("\n\n```json\n" + json.dumps(tool_calls, ensure_ascii=False) + "\n```")
    parts.append("\n\n")
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        f.write("".join(parts))


def append_fresh(model, project, messages, root=None, now=None):
    """Write-through: file every NEW message the moment it is seen.
    Returns the path written (or None if nothing to write)."""
    if not messages:
        return None
    now = now or time.localtime()
    path = session_file(now, model, root=root)
    for m in messages:
        append_entry(path, m.get("role", "?"), str(m.get("content") or ""),
                     tool_calls=m.get("tool_calls"), project=project, now=now)
    return path


def append_compact(model, text, project="", root=None, now=None):
    """Capture a compaction summary into compacts.md (the quick-grab layer)."""
    now = now or time.localtime()
    path = compact_file(now, model, root=root)
    stamp = time.strftime("%H%M%S", now)
    tag = sanitize(project) if project else "-"
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        f.write(f"## {stamp} [{tag}] compact\n\n{text}\n\n")
    return path


# --------------------------------------------------------------------------
# parsing (both schemes)
# --------------------------------------------------------------------------

def read_messages(path):
    """Parse a container (legacy or new) into message dicts.
    New format carries project in the stamp; legacy carries none."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return []
    text = FRONTMATTER.sub("", text, count=1)
    text = re.split(r"\n---\n(closed|messages|tokens)", text)[0]

    matches = []
    for rx, kind in ((NEW_HEADER, "new"), (LEGACY_HEADER, "legacy")):
        for m in rx.finditer(text):
            matches.append((m.start(), m.end(), m, kind))
    matches.sort(key=lambda t: t[0])

    messages = []
    for i, (start, end, m, kind) in enumerate(matches):
        stop = matches[i + 1][0] if i + 1 < len(matches) else len(text)
        body = text[end:stop].strip()
        tool_calls = None
        fence = re.search(r"```json\n(.*?)\n```", body, re.S)
        if fence:
            try:
                tool_calls = json.loads(fence.group(1))
            except json.JSONDecodeError:
                tool_calls = None
            body = body[: fence.start()].strip()
        if kind == "new":
            stamp, project, role = m.group(1), m.group(2), m.group(3)
        else:
            stamp, project, role = m.group(1).replace(":", ""), "-", m.group(2)
        messages.append({
            "stamp": stamp,
            "project": project,
            "role": role,
            "content": body,
            "tool_calls": tool_calls,
        })
    return messages


def file_tokens(path):
    """Token count for either scheme: legacy footer if present, else parse."""
    try:
        with open(path, "rb") as f:
            f.seek(max(0, os.path.getsize(path) - 256))
            tail = f.read().decode("utf-8", "ignore")
        m = re.search(r"tokens:\s*(\d+)", tail)
        if m:
            return int(m.group(1))
    except OSError:
        return 0
    return sum(approx_tokens(m["content"]) for m in read_messages(path))


# --------------------------------------------------------------------------
# listing
# --------------------------------------------------------------------------

def list_days(root=None):
    """Sorted day directories (chronological - ISO names sort free)."""
    root = root or STORE_ROOT
    if not os.path.isdir(root):
        return []
    return sorted(
        d for d in os.listdir(root)
        if re.match(r"^\d{4}-\d{2}-\d{2}$", d)
        and os.path.isdir(os.path.join(root, d))
    )


def list_models(day, root=None):
    """Model folders inside a day (new scheme)."""
    root = root or STORE_ROOT
    day_dir = os.path.join(root, day)
    if not os.path.isdir(day_dir):
        return []
    return sorted(
        d for d in os.listdir(day_dir)
        if os.path.isdir(os.path.join(day_dir, d))
    )


def list_legacy(day, root=None):
    """Legacy flat containers at the day root (v1 scheme)."""
    root = root or STORE_ROOT
    day_dir = os.path.join(root, day)
    if not os.path.isdir(day_dir):
        return []
    return sorted(
        f for f in os.listdir(day_dir)
        if f.endswith(".md") and re.match(r"^\d{6}_", f)
    )


def list_day_files(day, model, root=None):
    """day.md + compacts.md for a (day, model) pair (existing only)."""
    root = root or STORE_ROOT
    model_dir = os.path.join(root, day, model)
    if not os.path.isdir(model_dir):
        return []
    return sorted(f for f in os.listdir(model_dir) if f.endswith(".md"))


def iter_store_files(root=None):
    """Yield (day, model_or_'', path) for every file in both schemes.
    model_or_'' = '' for legacy flat files."""
    root = root or STORE_ROOT
    for day in list_days(root):
        for name in list_legacy(day, root):
            yield day, "", os.path.join(root, day, name)
        for model in list_models(day, root):
            for fname in list_day_files(day, model, root):
                yield day, model, os.path.join(root, day, model, fname)


if __name__ == "__main__":
    # smoke run: python store.py
    import tempfile
    tmp = tempfile.mkdtemp(prefix="store_smoke_")
    now = time.localtime()
    p = append_fresh("mimo-v2.6:latest", "voila", [
        {"role": "user", "content": "Hello, Trinity."},
        {"role": "assistant", "content": "Filed away."},
    ], root=tmp, now=now)
    print("wrote:", p)
    append_compact("mimo-v2.6:latest", "Session summary: built the store v5.",
                   project="voila", root=tmp, now=now)
    for day, model, path in iter_store_files(tmp):
        print(f"  {day} / {model or '(legacy)'} / {os.path.basename(path)}")
    print("messages:", [(m["stamp"], m["project"], m["role"]) for m in read_messages(p)])

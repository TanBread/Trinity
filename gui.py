#!/usr/bin/env python3
"""
Trinity-GUI - a quick native window that CONNECTS to headless Trinity.
Not a service: launch it when you want to look, close it when you don't.
The background (tray + proxy) keeps running either way.
Data source: the running proxy's dashboard API (localhost:11436).
Stdlib only (tkinter ships with Python on Windows).
"""

import json
import tkinter as tk
from tkinter import ttk
import urllib.request

API = "http://127.0.0.1:11436/api/stats"
REFRESH_MS = 2000


def fetch_stats():
    with urllib.request.urlopen(API, timeout=3) as resp:
        return json.loads(resp.read())


def fmt_t(n):
    n = n or 0
    if n >= 1_000_000_000:
        return f"{n / 1e9:.2f}B"
    if n >= 1_000_000:
        return f"{n / 1e6:.1f}M"
    if n >= 1_000:
        return f"{n / 1e3:.1f}k"
    return str(n)


def fmt_b(b):
    b = b or 0
    if b >= 1024 ** 3:
        return f"{b / 1024 ** 3:.2f} GB"
    if b >= 1024 ** 2:
        return f"{b / 1024 ** 2:.1f} MB"
    if b >= 1024:
        return f"{b / 1024:.1f} KB"
    return f"{b} B"


class TrinityGUI(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Trinity")
        self.resizable(False, False)

        self.status = tk.Label(self, text="connecting to headless Trinity...",
                               anchor="w", padx=10, pady=8)
        self.status.pack(fill="x")

        frame = ttk.Frame(self, padding=(10, 4, 10, 8))
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(1, weight=1)

        rows = [
            ("tokens_ram", "Tokens in RAM"),
            ("tokens_store", "Tokens in storage"),
            ("window", "Live window"),
            ("tps", "Avg tps (24h)"),
            ("tok_hr", "Avg tokens/hour"),
            ("tok_day", "Avg tokens/day"),
            ("today", "Tokens today"),
            ("storage", "Storage used"),
        ]
        self.vars = {}
        for i, (key, label) in enumerate(rows):
            ttk.Label(frame, text=label + ":").grid(row=i, column=0, sticky="w", pady=1)
            var = tk.StringVar(value="—")
            ttk.Label(frame, textvariable=var, width=28, anchor="e").grid(
                row=i, column=1, sticky="e", padx=(16, 0), pady=1)
            self.vars[key] = var

        ttk.Label(self, text="Recent sessions").pack(fill="x", padx=10)
        self.tree = ttk.Treeview(
            self, columns=("day", "model", "tokens"), show="headings", height=6)
        self.tree.heading("day", text="Day")
        self.tree.heading("model", text="Model")
        self.tree.heading("tokens", text="Tokens")
        self.tree.column("day", width=110, anchor="w")
        self.tree.column("model", width=180, anchor="w")
        self.tree.column("tokens", width=90, anchor="e")
        self.tree.pack(fill="both", expand=True, padx=10, pady=(2, 10))

        self._disconnected()
        self.after(300, self.poll)

    def _disconnected(self):
        self.status.config(
            text="Trinity is not running — start it from the tray")
        for var in self.vars.values():
            var.set("—")
        for item in self.tree.get_children():
            self.tree.delete(item)

    def poll(self):
        try:
            d = fetch_stats()
        except Exception:
            self._disconnected()
            self.after(REFRESH_MS, self.poll)
            return

        s, m, w = d["store"], d["metrics"], d["window"]
        u = m.get("usage", {})
        self.status.config(text="connected — headless Trinity (:11436)")

        self.vars["tokens_ram"].set(fmt_t(w.get("tokens")))
        self.vars["tokens_store"].set(fmt_t(s.get("total_tokens")))
        self.vars["window"].set(
            f"{fmt_t(w.get('tokens'))} / {fmt_t(w.get('limit'))} "
            f"({w.get('messages', 0)} msgs)")
        tps = m.get("tps_avg_24h")
        self.vars["tps"].set(f"{tps:.1f}" if tps else "—")
        self.vars["tok_hr"].set(fmt_t(u.get("tok_per_hour")))
        self.vars["tok_day"].set(fmt_t(u.get("avg_day")))
        self.vars["today"].set(fmt_t(m.get("today_tokens")))
        self.vars["storage"].set(
            fmt_b(s.get("total_bytes", 0) + s.get("extra_bytes", 0)))

        self.tree.delete(*self.tree.get_children())
        for row in (s.get("recent") or [])[:6]:
            self.tree.insert("", "end", values=(
                row.get("day", ""), row.get("model", "?"),
                fmt_t(row.get("tokens"))))

        self.after(REFRESH_MS, self.poll)


if __name__ == "__main__":
    TrinityGUI().mainloop()

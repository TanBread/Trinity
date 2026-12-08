"""
Trinity Updater - checks GitHub for newer commits, applies via git pull.
Stdlib only. The dashboard shows the banner; the proxy can auto-check on
start (TRINITY_AUTO_UPDATE=1). Results are cached 10 minutes.
"""

import json
import os
import subprocess
import time
import urllib.request

REPO = "TanBread/Trinity"
REPO_DIR = os.path.dirname(os.path.abspath(__file__))
CACHE_SEC = 600
_cache = {"ts": 0.0, "data": None}


def _git(*args, timeout=20):
    try:
        r = subprocess.run(["git", *args], cwd=REPO_DIR, capture_output=True,
                           text=True, timeout=timeout)
        return r.returncode == 0, (r.stdout + r.stderr).strip()
    except Exception as e:
        return False, str(e)


def local_sha():
    ok, out = _git("rev-parse", "HEAD")
    return out if ok else None


def remote_info():
    """Latest commit on origin/master via the GitHub API (no auth needed)."""
    req = urllib.request.Request(
        f"https://api.github.com/repos/{REPO}/commits?per_page=1",
        headers={"User-Agent": "trinity-updater", "Accept": "application/vnd.github+json"},
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.loads(resp.read())
    c = data[0]
    return {
        "sha": c["sha"],
        "message": c["commit"]["message"].splitlines()[0],
        "date": c["commit"]["committer"]["date"],
    }


def check(force=False):
    """mode: git | no-git | offline. update_available only in git mode."""
    now = time.time()
    if not force and _cache["data"] and now - _cache["ts"] < CACHE_SEC:
        return _cache["data"]

    local = local_sha()
    if not local:
        result = {
            "mode": "no-git",
            "update_available": False,
            "local": None,
            "remote": None,
            "note": "not a git checkout - download the latest from GitHub",
            "url": f"https://github.com/{REPO}",
        }
    else:
        try:
            remote = remote_info()
            behind = remote["sha"] != local
            result = {
                "mode": "git",
                "update_available": behind,
                "local": local[:7],
                "remote": remote["sha"][:7],
                "message": remote["message"],
                "date": remote["date"],
                "url": f"https://github.com/{REPO}/compare/{local[:7]}...{remote['sha'][:7]}",
            }
        except Exception:
            result = {
                "mode": "offline",
                "update_available": False,
                "local": local[:7],
                "remote": None,
                "note": "could not reach GitHub",
            }

    _cache["data"] = result
    _cache["ts"] = now
    return result


def apply():
    """Fast-forward pull. Safe only for tracked files; the dashboard tells the
    user to restart the proxy after applying (running code stays in memory)."""
    if not local_sha():
        return {"ok": False, "output": "not a git checkout"}
    ok, out = _git("pull", "--ff-only", "origin", "master", timeout=60)
    _cache["ts"] = 0.0  # invalidate cache
    return {"ok": ok, "output": out}


if __name__ == "__main__":
    res = check(force=True)
    print(json.dumps(res, indent=2))
    if res.get("update_available"):
        print("applying:", apply())

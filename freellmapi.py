"""
🆓 FreeLLMAPI bridge for Nanban.

FreeLLMAPI (github.com/tashfeenahmed/freellmapi, MIT) is a self-hosted, OpenAI-
compatible router: run it locally and it unifies 80+ free LLM providers (Google
AI Studio, Groq, Cerebras, Mistral, OpenRouter, NVIDIA, Z.ai, Cohere …) behind one
`http://localhost:3001/v1` endpoint, using each provider's own free tier with keys
you add in its dashboard. Nanban already speaks OpenAI-compatible, so once the
router runs and you paste its unified `freellmapi-…` key, EVERY model it exposes
shows up in Nanban's model list.

This module clones, starts and health-checks that router so it is one button in the
Admin panel instead of a manual setup. Two run paths:
  • Docker (recommended) — pulls the prebuilt image, no compiling. Needs Docker Desktop running.
  • Node/npm (fallback)  — `npm install && npm run build && npm start`, if Node is present.

Nanban never contacts a provider directly; it only manages the local router and reads
its `/v1/models`. You still add your own free provider keys in the router dashboard
(http://localhost:3001). Personal use only — never expose it to the internet.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

REPO = "https://github.com/tashfeenahmed/freellmapi"
PORT = 3001
BASE_URL = f"http://localhost:{PORT}/v1"
DASHBOARD = f"http://localhost:{PORT}"
KEY_PREFIX = "freellmapi-"
IS_WIN = os.name == "nt"
_FLAGS = (subprocess.CREATE_NO_WINDOW if IS_WIN else 0)
_DETACH = (0x00000008 if IS_WIN else 0)       # DETACHED_PROCESS


def _default_dir() -> Path:
    env = os.environ.get("FREELLMAPI_DIR")
    if env:
        return Path(env)
    for cand in (Path(r"D:\ollama\Nanban\freellmapi"),
                 Path.home() / "Nanban" / "freellmapi",
                 Path.home() / ".nanban" / "freellmapi"):
        if (cand / ".git").exists():
            return cand
    return Path(r"D:\ollama\Nanban\freellmapi") if IS_WIN else (Path.home() / ".nanban" / "freellmapi")


DIR = _default_dir()
INSTALL_LOG = "nanban-install.log"
RUN_LOG = "nanban-server.log"
DONE_MARK = ".nanban_ready"
_lock = threading.Lock()
_node_proc = None


# ───────────────────────────────────────────── tool discovery

def _which(name: str) -> str | None:
    return shutil.which(name) or (shutil.which(name + ".cmd") if IS_WIN else None)


def have_node() -> bool:
    return bool(_which("node") and _which("npm"))


def have_git() -> bool:
    return bool(_which("git"))


def _docker() -> str | None:
    return _which("docker")


def docker_running() -> bool:
    d = _docker()
    if not d:
        return False
    try:
        r = subprocess.run([d, "info", "--format", "{{.ServerVersion}}"],
                           capture_output=True, timeout=8, creationflags=_FLAGS)
        return r.returncode == 0 and bool(r.stdout.strip())
    except Exception:
        return False


def _compose() -> list[str] | None:
    """`docker compose` (v2) if available, else `docker-compose`, else None."""
    d = _docker()
    if d:
        try:
            r = subprocess.run([d, "compose", "version"], capture_output=True, timeout=8, creationflags=_FLAGS)
            if r.returncode == 0:
                return [d, "compose"]
        except Exception:
            pass
    legacy = _which("docker-compose")
    return [legacy] if legacy else None


# ───────────────────────────────────────────── state

def cloned() -> bool:
    return (DIR / ".git").exists()


def built() -> bool:
    return (DIR / "server" / "dist" / "index.js").exists()


def router_up(timeout: float = 1.5) -> bool:
    for path in ("/health", "/"):
        try:
            req = urllib.request.Request(DASHBOARD + path, headers={"User-Agent": "Nanban"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                if r.status in (200, 401, 403):
                    return True
        except Exception:
            continue
    return False


def models(key: str = "", limit: int = 2000) -> list[str]:
    """All model ids the running router exposes (its `/v1/models`)."""
    try:
        req = urllib.request.Request(BASE_URL + "/models", headers={"User-Agent": "Nanban"})
        if key:
            req.add_header("Authorization", f"Bearer {key}")
        with urllib.request.urlopen(req, timeout=15) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
        return sorted(m.get("id", "") for m in (data.get("data") or []) if m.get("id"))[:limit]
    except Exception:
        return []


def _tail(path: Path, n: int) -> str:
    try:
        return "\n".join(path.read_text("utf-8", "replace").splitlines()[-n:])
    except OSError:
        return ""


# ───────────────────────────────────────────── clone

def _ensure_env() -> None:
    """Make sure `.env` exists and carries the keys the server needs in production:
      • PORT / NODE_ENV           — basic config (docker-compose reads env_file: .env)
      • ENCRYPTION_KEY (64-hex)   — REQUIRED in production to encrypt stored provider keys;
                                    generated once and kept stable (re-generating would make
                                    previously-saved provider keys undecryptable).
    Safe to call repeatedly: only adds what's missing, never rewrites an existing key."""
    import secrets
    if not cloned():
        return
    env = DIR / ".env"
    try:
        lines = env.read_text("utf-8").splitlines() if env.exists() else []
    except OSError:
        lines = []
    have = {ln.split("=", 1)[0].strip() for ln in lines if "=" in ln and not ln.strip().startswith("#")}
    add = []
    if "PORT" not in have:
        add.append("PORT=3001")
    if "NODE_ENV" not in have:
        add.append("NODE_ENV=production")
    if "ENCRYPTION_KEY" not in have:
        add.append("ENCRYPTION_KEY=" + secrets.token_hex(32))   # 64 hex chars
    if add:
        try:
            env.write_text("\n".join(lines + add) + "\n", "utf-8")
        except OSError:
            pass


def clone() -> tuple[bool, str]:
    if cloned():
        _ensure_env()
        return True, "already cloned"
    if not have_git():
        return False, "git is not installed"
    DIR.parent.mkdir(parents=True, exist_ok=True)
    r = subprocess.run([_which("git"), "clone", "--depth", "1", REPO, str(DIR)],
                       capture_output=True, text=True, timeout=600, creationflags=_FLAGS)
    if r.returncode == 0:
        _ensure_env()
    return (r.returncode == 0), (r.stderr or r.stdout or "").strip()[-300:]


# ───────────────────────────────────────────── install (background)

def _run_logged(cmd: list[str], log: Path, timeout: int) -> int:
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(f"\n$ {' '.join(cmd)}\n"); fh.flush()
        p = subprocess.Popen(cmd, cwd=str(DIR), stdout=fh, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, creationflags=_FLAGS)
        try:
            return p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            p.kill(); return 124


def _clean_node_modules() -> None:
    """Robustly remove any half-installed node_modules so a fresh `npm install` relinks the
    bin shims (tsc/vite). Handles the Windows read-only/ENOTEMPTY trap that breaks `npm ci`."""
    import stat
    def _onerr(func, path, exc):
        try:
            os.chmod(path, stat.S_IWRITE)
            func(path)
        except Exception:
            pass
    for sub in ("", "server", "client", "cli", "shared"):
        nm = (DIR / sub / "node_modules") if sub else (DIR / "node_modules")
        if nm.exists():
            for _ in range(3):
                shutil.rmtree(nm, onerror=_onerr)
                if not nm.exists():
                    break
                time.sleep(1)


def install_background() -> tuple[bool, str]:
    """Clone, then prepare the chosen run path in the background. Docker = pull image; else npm install+build."""
    ok, msg = clone()
    if not ok:
        return False, f"clone failed: {msg}"
    log = DIR / INSTALL_LOG
    (DIR / DONE_MARK).unlink(missing_ok=True)
    comp = _compose() if docker_running() else None
    use_docker = bool(comp)
    if not use_docker and not have_node():
        return False, ("Start Docker Desktop (recommended), then press Install — or install Node.js 20–24 "
                       "from nodejs.org for the no-Docker path.")

    def worker():
        try:
            log.write_text("=== FreeLLMAPI install ===\n", "utf-8")
            if use_docker:
                rc = _run_logged(comp + ["pull"], log, timeout=1800)   # prebuilt ghcr image, no compile
                good = (rc == 0)
            else:
                # Self-heal: clear any half-installed node_modules first (Windows npm leaves it
                # without .bin shims, and `npm ci` then fails with ENOTEMPTY). A fresh install into
                # an empty tree always relinks tsc/vite correctly.
                if not built():
                    with open(log, "a", encoding="utf-8") as fh:
                        fh.write("\n[nanban] cleaning node_modules for a fresh install…\n")
                    _clean_node_modules()
                npm = _which("npm")
                rc = _run_logged([npm, "install"], log, timeout=3600)
                if rc == 0:
                    # the client (dashboard) build needs react-is for recharts; it isn't pulled
                    # transitively on this toolchain, so add it before building to avoid a vite fail.
                    _run_logged([npm, "install", "react-is", "-w", "client"], log, timeout=600)
                    rc = _run_logged([npm, "run", "build"], log, timeout=3600)
                good = (rc == 0 and built())
            with open(log, "a", encoding="utf-8") as fh:
                fh.write(f"\n=== {'DONE' if good else 'FAILED rc=%s' % rc} ===\n")
            if good:
                (DIR / DONE_MARK).write_text("docker" if use_docker else "node", "utf-8")
        except Exception as e:  # pragma: no cover
            with open(log, "a", encoding="utf-8") as fh:
                fh.write(f"\n=== ERROR: {e} ===\n")

    threading.Thread(target=worker, daemon=True).start()
    return True, ("Docker image pull" if use_docker else "Node build") + " started in the background…"


def install_running() -> bool:
    log = DIR / INSTALL_LOG
    if not log.exists() or (DIR / DONE_MARK).exists():
        return False
    t = _tail(log, 4)
    return not any(m in t for m in ("=== DONE", "=== FAILED", "=== ERROR"))


def install_status() -> str:
    log = DIR / INSTALL_LOG
    if (DIR / DONE_MARK).exists() or router_up() or built():
        return "✅ Ready."
    return _tail(log, 14) if log.exists() else "Not installed yet."


# ───────────────────────────────────────────── start / stop

def start() -> tuple[bool, str]:
    """Start the router (Docker first, else Node). Idempotent."""
    global _node_proc
    with _lock:
        if router_up():
            return True, f"Already running — dashboard: {DASHBOARD}"
        comp = _compose() if docker_running() else None
        if comp:
            r = subprocess.run(comp + ["up", "-d", "--no-build"], cwd=str(DIR),
                               capture_output=True, text=True, timeout=600, creationflags=_FLAGS)
            if r.returncode != 0:
                # image not pulled yet → pull then up
                subprocess.run(comp + ["pull"], cwd=str(DIR), capture_output=True, timeout=1800, creationflags=_FLAGS)
                r = subprocess.run(comp + ["up", "-d", "--no-build"], cwd=str(DIR),
                                   capture_output=True, text=True, timeout=600, creationflags=_FLAGS)
                if r.returncode != 0:
                    return False, f"docker compose failed: {(r.stderr or r.stdout)[-300:]}"
        elif built():
            _ensure_env()                         # ENCRYPTION_KEY etc. must be present
            try:
                fh = open(DIR / RUN_LOG, "w", encoding="utf-8")
                # spawn node directly (not npm.cmd) — cleaner detach, faster, no shell wrapper
                _node_proc = subprocess.Popen([_which("node"), "dist/index.js"],
                                              cwd=str(DIR / "server"),
                                              stdout=fh, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                              creationflags=_FLAGS | _DETACH)
            except Exception as e:
                return False, f"could not start node: {e}"
        else:
            if _docker() and not docker_running():
                return False, "Start Docker Desktop, then press Start (the prebuilt image needs no build)."
            return False, "Not installed yet — press Install first."
    for _ in range(60):
        if router_up():
            return True, f"Router is running. Open the dashboard: {DASHBOARD}"
        time.sleep(1)
    return False, f"Started, but it didn't answer in time. Log: {DIR / RUN_LOG}"


def start_background() -> None:
    # auto-start on app launch if the router is ready (built for the Node path, or a
    # finished Docker pull) and not already running.
    if (built() or (DIR / DONE_MARK).exists()) and not router_up():
        threading.Thread(target=start, daemon=True).start()


def stop() -> str:
    global _node_proc
    comp = _compose() if docker_running() else None
    if comp:
        subprocess.run(comp + ["down"], cwd=str(DIR), capture_output=True, timeout=120, creationflags=_FLAGS)
    with _lock:
        if _node_proc and _node_proc.poll() is None:
            _node_proc.terminate(); _node_proc = None
    return "stopped"


def status_line() -> str:
    if router_up():
        n = len(models())
        return f"🟢 Running at {DASHBOARD}" + (f" · {n} models reachable" if n else " · add provider keys in the dashboard")
    if install_running():
        return "⏳ Installing…"
    if (DIR / DONE_MARK).exists() or built():
        return "🟡 Installed, not running — press Start."
    if cloned():
        return "🟡 Cloned. Press Install (Docker image pull, or Node build)."
    return "⚪ Not installed — press Install."


def run_path() -> str:
    """Which path will be used, for the UI hint."""
    if docker_running():
        return "docker"
    if have_node():
        return "node"
    return "none"

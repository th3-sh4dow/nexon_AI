#!/usr/bin/env python3
"""
Hermes-on-Render wrapper (stdlib only, ~15MB RAM).

Jobs:
1. Bind $PORT with /health + /status so Render sees a web service and
   keep-alive pings count as inbound traffic (free tier spins down after
   15 min without inbound traffic; 750 free hrs/month covers ONE service
   pinged 24/7 = max 744h).
2. Generate Hermes config.yaml from env vars (LLM provider selection).
3. Restore Hermes state (~/.hermes == $HERMES_HOME) from Google Drive via
   rclone on boot; sync back every SYNC_INTERVAL seconds and on SIGTERM.
   Render free disk is ephemeral — without Drive sync, memory/skills/
   sessions are lost on every spin-down/restart/redeploy.
4. Run `hermes gateway run` as a subprocess; restart with backoff on crash.
   If the gateway cannot start (e.g. no LLM key yet), keep the health
   server up and report the reason on /status instead of crash-looping
   the whole service.
"""
import gc
import json
import os
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERMES_HOME = os.environ.get("HERMES_HOME", "/opt/data")
PORT = int(os.environ.get("PORT", "10000"))
SYNC_INTERVAL = int(os.environ.get("SYNC_INTERVAL", "300"))  # 5 min
DRIVE_REMOTE = "gdrive:hermes-state"
STATE = {"gateway_pid": None, "gateway_restarts": 0, "last_sync": None,
         "last_error": None, "started_at": time.time()}

# ---------------------------------------------------------------- config ---
def write_config():
    """Write $HERMES_HOME/config.yaml from env. Never overwrite user edits
    after first boot unless FORCE_CONFIG=1."""
    os.makedirs(HERMES_HOME, exist_ok=True)
    path = os.path.join(HERMES_HOME, "config.yaml")
    if os.path.exists(path) and os.environ.get("FORCE_CONFIG") != "1":
        return
    provider = os.environ.get("LLM_PROVIDER", "gemini").lower()
    if provider == "custom":
        model_block = (
            'model:\n'
            f'  default: "{os.environ.get("CUSTOM_MODEL", "hermes-4-14b")}"\n'
            '  provider: "custom"\n'
            f'  base_url: "{os.environ.get("CUSTOM_BASE_URL", "")}"\n'
            '  api_key: "${CUSTOM_API_KEY}"\n'
        )
    elif provider == "openrouter":
        model_block = (
            'model:\n'
            f'  default: "{os.environ.get("OPENROUTER_MODEL", "openrouter/free")}"\n'
            '  provider: "openrouter"\n'
            '  base_url: "https://openrouter.ai/api/v1"\n'
        )
    else:  # gemini (free AI Studio key: GEMINI_API_KEY / GOOGLE_API_KEY)
        model_block = (
            'model:\n'
            f'  default: "{os.environ.get("GEMINI_MODEL", "gemini-2.5-flash-lite")}"\n'
            '  provider: "gemini"\n'
        )
    # Lean toolsets: no browser (needs >=2GB), no image/tts on 512MB.
    lean = (
        "\n# --- Render free-tier (512MB) lean profile ---\n"
        "platform_toolsets:\n"
        "  telegram: [terminal, file, web, skills, todo, cronjob, messaging]\n"
        "  api_server: [terminal, file, web, skills, todo, cronjob]\n"
    )
    api_key = os.environ.get("API_SERVER_KEY", "")
    api_block = ""
    if api_key:
        api_block = (
            "\nplatforms:\n  api_server:\n    enabled: true\n"
            '    extra:\n      key: "${API_SERVER_KEY}"\n'
        )
    with open(path, "w") as f:
        f.write(model_block + lean + api_block)
    print(f"[wrapper] config written (provider={provider})", flush=True)

# ------------------------------------------------------------- drive sync ---
def rclone_env():
    """Build rclone config from env token; returns env dict or None."""
    token = os.environ.get("RCLONE_DRIVE_TOKEN", "").strip()
    if not token:
        return None
    env = dict(os.environ)
    env.update({
        "RCLONE_CONFIG_GDRIVE_TYPE": "drive",
        "RCLONE_CONFIG_GDRIVE_SCOPE": "drive.file",
        "RCLONE_CONFIG_GDRIVE_TOKEN": token,
    })
    return env

def drive_sync(direction):
    env = rclone_env()
    if env is None:
        return False
    src, dst = ((DRIVE_REMOTE, HERMES_HOME) if direction == "restore"
                else (HERMES_HOME, DRIVE_REMOTE))
    # Exclude caches/logs that bloat sync and churn; keep memory, skills,
    # sessions DB, config, cron.
    cmd = ["rclone", "sync", src, dst, "--transfers", "2",
           "--exclude", "logs/**", "--exclude", "cache/**",
           "--exclude", "*.log", "--exclude", "__pycache__/**"]
    try:
        r = subprocess.run(cmd, env=env, capture_output=True, text=True,
                           timeout=600)
        ok = r.returncode == 0
        STATE["last_sync"] = {"direction": direction, "ok": ok,
                              "at": time.time()}
        if not ok:
            STATE["last_error"] = f"rclone {direction}: {r.stderr[-500:]}"
        print(f"[wrapper] drive {direction}: {'ok' if ok else 'FAILED'}",
              flush=True)
        return ok
    except Exception as e:  # noqa: BLE001
        STATE["last_error"] = f"rclone {direction}: {e}"
        return False

def sync_loop():
    while True:
        time.sleep(SYNC_INTERVAL)
        drive_sync("backup")
        gc.collect()

# ---------------------------------------------------------------- gateway ---
def gateway_loop():
    backoff = 5
    while True:
        print("[wrapper] starting hermes gateway run", flush=True)
        try:
            proc = subprocess.Popen(
                ["hermes", "gateway", "run"],
                stdout=sys.stdout, stderr=subprocess.STDOUT,
                env=dict(os.environ))
            STATE["gateway_pid"] = proc.pid
            rc = proc.wait()
            STATE["gateway_pid"] = None
            STATE["gateway_restarts"] += 1
            STATE["last_error"] = f"gateway exited rc={rc}"
            print(f"[wrapper] gateway exited rc={rc}; restart in {backoff}s",
                  flush=True)
        except Exception as e:  # noqa: BLE001
            STATE["last_error"] = f"gateway spawn: {e}"
            print(f"[wrapper] gateway spawn failed: {e}", flush=True)
        time.sleep(backoff)
        backoff = min(backoff * 2, 300)

# ------------------------------------------------------------------- http ---
def mem_mb():
    try:
        with open("/proc/self/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return round(int(line.split()[1]) / 1024)
    except OSError:
        pass
    return None

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path in ("/", "/health"):
            body, code = b"ok", 200
        elif self.path == "/status":
            body = json.dumps({
                "service": "hermes-render",
                "uptime_s": round(time.time() - STATE["started_at"]),
                "wrapper_rss_mb": mem_mb(),
                "gateway_pid": STATE["gateway_pid"],
                "gateway_restarts": STATE["gateway_restarts"],
                "drive_sync_configured": bool(
                    os.environ.get("RCLONE_DRIVE_TOKEN")),
                "last_sync": STATE["last_sync"],
                "last_error": STATE["last_error"],
                "llm_provider": os.environ.get("LLM_PROVIDER", "gemini"),
                "llm_key_present": bool(
                    os.environ.get("GEMINI_API_KEY")
                    or os.environ.get("GOOGLE_API_KEY")
                    or os.environ.get("OPENROUTER_API_KEY")
                    or os.environ.get("CUSTOM_API_KEY")),
                "telegram_configured": bool(
                    os.environ.get("TELEGRAM_BOT_TOKEN")),
            }).encode()
            code = 200
        else:
            body, code = b"not found", 404
        self.send_response(code)
        self.send_header("Content-Type", "application/json"
                         if self.path == "/status" else "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # keep logs (and RAM) lean
        pass

def main():
    gc.freeze()
    write_config()
    if rclone_env():
        drive_sync("restore")
        # Config may have been restored over ours; regenerate only if forced.
        write_config()
        threading.Thread(target=sync_loop, daemon=True).start()
    else:
        print("[wrapper] WARNING: RCLONE_DRIVE_TOKEN not set — Hermes state "
              "will NOT survive spin-down/restart. See README.", flush=True)

    def on_sigterm(signum, frame):
        print("[wrapper] SIGTERM: final drive backup", flush=True)
        drive_sync("backup")
        sys.exit(0)
    signal.signal(signal.SIGTERM, on_sigterm)
    signal.signal(signal.SIGINT, on_sigterm)

    threading.Thread(target=gateway_loop, daemon=True).start()
    print(f"[wrapper] health server on :{PORT}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()

if __name__ == "__main__":
    main()

"""PowerGrid OS Local Companion Agent & Firebase Relay Worker.

Runs silently on any Windows PC with EVNCPC VPN:
1. Exposes CORS + Private-Network-Access HTTP bridge at http://127.0.0.1:18120
   so https://tuyan-powergrid-os.vercel.app/ can trigger local Chrome 2FA TTHT
   login and Doxa2/TTHT sync directly on the user's current PC.
2. Polls Firebase RTDB `sync_queue/latest` every 10s so the user can also trigger
   remote Doxa2/TTHT syncs from any phone or external PC without VPN.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

# Load .env before importing app modules
try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(BASE_DIR, ".env"))
except Exception:
    pass

from app.db.database import get_conn, init_db
from app.db.firebase_sync import fb_get_json, fb_is_enabled, fb_put_json, fb_put_record
from app.services.ttht_sync import interactive_ttht_login, sync_ttht_grid

COMPANION_PORT = 18120
CLOUD_BASE_URL = os.getenv("CLOUD_BASE_URL", "https://tuyan-powergrid-os.vercel.app").rstrip("/")
ADMIN_PIN = os.getenv("ADMIN_PIN", "811912").strip()
_JOB_LOCK = threading.Lock()
_JOB_STATE: Dict[str, Any] = {
    "running": False,
    "status": "idle",
    "message": "Sẵn sàng đồng bộ Doxa2 & TTHT",
    "updated_at": "",
}


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _cloud_api_get(path: str) -> Any:
    try:
        req = urllib.request.Request(f"{CLOUD_BASE_URL}{path}", method="GET")
        with urllib.request.urlopen(req, timeout=8.0) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None


def _cloud_api_post(path: str, payload: Dict[str, Any]) -> bool:
    try:
        req = urllib.request.Request(
            f"{CLOUD_BASE_URL}{path}",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Admin-Pin": ADMIN_PIN},
            method="POST",
        )
        urllib.request.urlopen(req, timeout=10.0).read()
        return True
    except Exception:
        return False


def _push_job_state(fb_job: Dict[str, Any]) -> None:
    if fb_is_enabled():
        fb_put_json("sync_queue/latest", fb_job)
    else:
        _cloud_api_post("/api/cloud/worker-job", fb_job)


def _push_db_to_vercel_release() -> None:
    prep = os.path.join(BASE_DIR, "prepare_firebase_db.py")
    subprocess.run([sys.executable, prep], cwd=BASE_DIR, check=True)
    gh_candidates = [
        r"C:\Program Files\GitHub CLI\gh.exe",
        "gh",
    ]
    gh_bin = next((p for p in gh_candidates if p == "gh" or os.path.exists(p)), "gh")
    db_gz = os.path.join(BASE_DIR, "data", "sieu_web_app.db.gz")
    subprocess.run(
        [gh_bin, "release", "upload", "v1.0-db", db_gz, "--clobber", "-R", "dienluctuyan2025-pixel/tuyan-powergrid-os"],
        cwd=BASE_DIR,
        check=True,
    )


def _execute_sync(mode: str, fb_job: Dict[str, Any] | None = None) -> None:
    if not _JOB_LOCK.acquire(blocking=False):
        return
    try:
        _JOB_STATE.update({"running": True, "status": "running", "message": f"Đang chạy đồng bộ ({mode.upper()})...", "updated_at": _now_str()})
        if fb_job:
            fb_job.update({"status": "running", "message": f"Máy {socket.gethostname()} đang kéo dữ liệu ({mode.upper()})...", "updated_at": _now_str()})
            _push_job_state(fb_job)

        init_db()
        msgs = []
        if mode in ("ttht", "all"):
            _JOB_STATE.update({"message": "Đang đồng bộ lưới GIS & cột 0.4kV từ ttht.cpc.vn...", "updated_at": _now_str()})
            res_ttht = sync_ttht_grid("PC08EE")
            st_cnt = res_ttht.get("matched_stations", res_ttht.get("gis_count", 0))
            ln_cnt = res_ttht.get("lines", res_ttht.get("line_count", 0))
            poles_cnt = res_ttht.get("poles_scanned", 0)
            msgs.append(f"TTHT: {st_cnt} trạm, {ln_cnt} đường dây, {poles_cnt} cột")

        if mode in ("doxa2", "all"):
            _JOB_STATE.update({"message": "Đang tải số liệu công tơ & TBA từ Doxa2...", "updated_at": _now_str()})
            from app.main import _run_pipeline_bg, compute_smart_quick_range
            s_dt, e_dt = compute_smart_quick_range(90)
            _run_pipeline_bg(s_dt, e_dt, None, True)
            msgs.append(f"Doxa2: {s_dt}→{e_dt}")

        _JOB_STATE.update({"message": "Đang nén & đẩy CSDL mới lên Cloud Vercel...", "updated_at": _now_str()})
        _push_db_to_vercel_release()
        done_msg = "Hoàn tất đồng bộ lên Cloud! (" + " | ".join(msgs) + ")"
        _JOB_STATE.update({"running": False, "status": "done", "message": done_msg, "updated_at": _now_str()})
        if fb_job:
            fb_job.update({"status": "done", "message": done_msg, "updated_at": _now_str()})
            _push_job_state(fb_job)
    except Exception as exc:
        err_msg = f"Lỗi đồng bộ trên {socket.gethostname()}: {exc}"
        _JOB_STATE.update({"running": False, "status": "error", "message": err_msg, "updated_at": _now_str()})
        if fb_job:
            fb_job.update({"status": "error", "message": err_msg, "updated_at": _now_str()})
            _push_job_state(fb_job)
    finally:
        _JOB_LOCK.release()


def _relay_poller_loop() -> None:
    last_hb = 0.0
    while True:
        try:
            now_ts = time.time()
            hb_payload = {
                "host": socket.gethostname(),
                "online": True,
                "updated_at": _now_str(),
            }
            if fb_is_enabled():
                if now_ts - last_hb >= 30.0:
                    fb_put_json("sync_queue/worker_heartbeat", hb_payload)
                    last_hb = now_ts
                job = fb_get_json("sync_queue/latest")
            else:
                if now_ts - last_hb >= 30.0:
                    if _cloud_api_post("/api/cloud/worker-heartbeat", hb_payload):
                        last_hb = now_ts
                st = _cloud_api_get("/api/cloud/sync-status") or {}
                job = st.get("job")
            if isinstance(job, dict) and job.get("status") == "pending" and not _JOB_STATE["running"]:
                # Peer-to-peer Claim-and-Verify across all 3 PCs so only 1 PC executes a job
                import random
                my_host = socket.gethostname()
                time.sleep(random.uniform(0.15, 1.2))
                chk_job = fb_get_json("sync_queue/latest") if fb_is_enabled() else (_cloud_api_get("/api/cloud/sync-status") or {}).get("job")
                if isinstance(chk_job, dict) and chk_job.get("status") == "pending":
                    mode = str(chk_job.get("mode") or "all").lower()
                    claimed = dict(chk_job)
                    claimed.update({"status": "running", "worker_host": my_host, "message": f"Máy {my_host} đang nhận lệnh ({mode.upper()})...", "updated_at": _now_str()})
                    _push_job_state(claimed)
                    time.sleep(0.6)
                    verify = fb_get_json("sync_queue/latest") if fb_is_enabled() else (_cloud_api_get("/api/cloud/sync-status") or {}).get("job")
                    if isinstance(verify, dict) and verify.get("worker_host") == my_host:
                        threading.Thread(target=_execute_sync, args=(mode, claimed), daemon=True).start()
        except Exception:
            pass
        time.sleep(10)


class CompanionHandler(BaseHTTPRequestHandler):
    def _send_cors_headers(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.send_header("Access-Control-Allow-Private-Network", "true")

    def _send_json(self, code: int, data: Any) -> None:
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self._send_cors_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self._send_cors_headers()
        self.end_headers()

    def do_GET(self) -> None:
        if self.path.startswith("/ping"):
            self._send_json(200, {"ok": True, "host": socket.gethostname(), "port": COMPANION_PORT, "time": _now_str()})
        elif self.path.startswith("/sync/status"):
            self._send_json(200, _JOB_STATE)
        else:
            self._send_json(404, {"detail": "Not found"})

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length > 0 else b"{}"
        try:
            payload = json.loads(body.decode("utf-8") or "{}")
        except Exception:
            payload = {}

        if self.path.startswith("/ttht/auto-login"):
            try:
                init_db()
                res = interactive_ttht_login(timeout_sec=180)
                # Sync new cookie directly to Firebase RTDB so Vercel gets it immediately
                conn = get_conn()
                try:
                    c_row = conn.execute("SELECT value_json FROM app_settings WHERE key='ttht_cookie'").fetchone()
                    u_row = conn.execute("SELECT value_json FROM app_settings WHERE key='ttht_user_info'").fetchone()
                    c_val = c_row[0] if c_row else ""
                    u_val = u_row[0] if u_row else "{}"
                    if fb_is_enabled():
                        fb_put_record("ttht_session", "current", {
                            "ttht_cookie": c_val,
                            "ttht_user_info": u_val,
                            "updated_at": _now_str(),
                        })
                    elif c_val:
                        _cloud_api_post("/api/ttht/cookie", {"cookie": c_val})
                finally:
                    conn.close()
                self._send_json(200, res)
            except Exception as exc:
                self._send_json(400, {"detail": str(exc)})
        elif self.path.startswith("/sync/run"):
            mode = str(payload.get("mode") or "all").lower()
            if _JOB_STATE["running"]:
                self._send_json(200, {"ok": True, "already_running": True, "state": _JOB_STATE})
                return
            threading.Thread(target=_execute_sync, args=(mode, None), daemon=True).start()
            self._send_json(200, {"ok": True, "started": True, "mode": mode})
        else:
            self._send_json(404, {"detail": "Not found"})

    def log_message(self, format: str, *args: Any) -> None:
        pass


if __name__ == "__main__":
    init_db()
    threading.Thread(target=_relay_poller_loop, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", COMPANION_PORT), CompanionHandler)
    print(f"PowerGrid Companion Agent listening at http://127.0.0.1:{COMPANION_PORT} (Host: {socket.gethostname()})")
    srv.serve_forever()

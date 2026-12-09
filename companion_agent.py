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

# Under pythonw.exe on Windows, sys.stdout/sys.stderr are None; libraries writing
# directly to them can crash silently unless bound to a writable file stream.
if sys.stdout is None or sys.stderr is None:
    try:
        _log_file_path = os.path.join(BASE_DIR, "data", "companion.log")
        os.makedirs(os.path.dirname(_log_file_path), exist_ok=True)
        _log_fh = open(_log_file_path, "a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = _log_fh
        if sys.stderr is None:
            sys.stderr = _log_fh
    except Exception:
        pass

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
    try:
        from app.db.database import get_conn
        from app.db.firebase_sync import fb_hydrate_sqlite
        if fb_is_enabled():
            c_rev = get_conn()
            try:
                fb_hydrate_sqlite(c_rev)
            finally:
                c_rev.close()
    except Exception:
        pass
    prep = os.path.join(BASE_DIR, "prepare_firebase_db.py")
    subprocess.run([sys.executable, prep], cwd=BASE_DIR, check=True)
    gh_candidates = [
        r"C:\Program Files\GitHub CLI\gh.exe",
        "gh",
    ]
    gh_bin = next((p for p in gh_candidates if p == "gh" or os.path.exists(p)), "gh")
    db_gz = os.path.join(BASE_DIR, "data", "sieu_web_app.db.gz")
    last_err = ""
    for attempt in range(2):
        res = subprocess.run(
            [gh_bin, "release", "upload", "v1.0-db", db_gz, "--clobber", "-R", "dienluctuyan2025-pixel/tuyan-powergrid-os"],
            cwd=BASE_DIR,
            capture_output=True,
            text=True,
            timeout=180,
        )
        if res.returncode == 0:
            return
        last_err = (res.stderr or res.stdout or f"exit {res.returncode}").strip().splitlines()[-1]
        if attempt == 0:
            time.sleep(3)
    raise RuntimeError(f"Đẩy CSDL lên Cloud tạm lỗi: {last_err[:140]}")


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
        step_errors = []
        if mode in ("ttht", "all"):
            skip_ttht_now = False
            if fb_job and fb_job.get("source") == "auto_watchdog":
                # If TTHT already synced today, skip slow full TTHT re-pull in auto_watchdog so Doxa2 runs immediately
                try:
                    from datetime import datetime
                    from app.db.database import get_conn
                    c_chk = get_conn()
                    try:
                        r_ls = c_chk.execute("SELECT value_json FROM app_settings WHERE key='ttht_last_sync'").fetchone()
                        if r_ls and str(r_ls[0] or "").startswith(datetime.now().strftime("%Y-%m-%d")):
                            skip_ttht_now = True
                    finally:
                        c_chk.close()
                except Exception:
                    pass
            if not skip_ttht_now:
                try:
                    _JOB_STATE.update({"message": "Đang đồng bộ lưới GIS & cột 0.4kV từ ttht.cpc.vn...", "updated_at": _now_str()})
                    res_ttht = sync_ttht_grid("PC08EE")
                    st_cnt = res_ttht.get("matched_stations", res_ttht.get("gis_count", 0))
                    ln_cnt = res_ttht.get("lines", res_ttht.get("line_count", 0))
                    poles_cnt = res_ttht.get("poles_scanned", 0)
                    msgs.append(f"TTHT: {st_cnt} trạm, {ln_cnt} dây, {poles_cnt} cột")
                except Exception as ex_tt:
                    step_errors.append(f"TTHT: {ex_tt}")
                    msgs.append("TTHT: lỗi timeout (bỏ qua sang Doxa2)")
            else:
                msgs.append("TTHT: đã có hôm nay")

        if mode in ("doxa2", "all"):
            try:
                _JOB_STATE.update({"message": "Đang tải số liệu công tơ & TBA từ Doxa2...", "updated_at": _now_str()})
                from app.main import _run_pipeline_bg, compute_smart_quick_range
                s_dt, e_dt = compute_smart_quick_range(90)
                _run_pipeline_bg(s_dt, e_dt, None, True)
                msgs.append(f"Doxa2 TBA: {s_dt}→{e_dt}")
            except Exception as ex_dx:
                step_errors.append(f"Doxa2 TBA: {ex_dx}")
                msgs.append("Doxa2 TBA: lỗi")

        if mode in ("doxa2", "all", "lv_doxa2"):
            try:
                _JOB_STATE.update({"message": "Đang kéo đo đếm công tơ KH 0.4kV từ Doxa2...", "updated_at": _now_str()})
                from app.services.lv_doxa_loader import sync_all_lv_doxa2_customers

                def _lv_prog(done: int, total: int, ok_c: int, fail_c: int) -> None:
                    pmsg = f"Đang kéo công tơ KH 0.4kV: {done}/{total} trạm (OK {ok_c}, lỗi {fail_c})..."
                    _JOB_STATE.update({"message": pmsg, "updated_at": _now_str()})
                    if fb_job:
                        fb_job.update({"status": "running", "message": pmsg, "updated_at": _now_str()})
                        _push_job_state(fb_job)

                stale_h = 3.5 if mode == "all" else 0.0
                lv_res = sync_all_lv_doxa2_customers(madviqly="PC08EE", max_workers=4, only_stale_hours=stale_h, progress_cb=_lv_prog)
                msgs.append(f"KH 0.4kV: {lv_res.get('synced', 0)}/{lv_res.get('attempted', 0)} trạm (lỗi {lv_res.get('failed_count', 0)})")
                if lv_res.get("failed_count", 0) > 0:
                    step_errors.append(f"{lv_res['failed_count']} trạm KH 0.4kV lỗi Doxa2")
            except Exception as ex_lv:
                step_errors.append(f"KH 0.4kV: {ex_lv}")
                msgs.append("KH 0.4kV: lỗi")

        _JOB_STATE["last_error"] = " | ".join(step_errors)[:200] if step_errors else ""

        _JOB_STATE.update({"message": "Đang nén & đẩy CSDL mới lên Cloud Vercel...", "updated_at": _now_str()})
        _push_db_to_vercel_release()
        _cloud_api_post("/api/cloud/reload-db", {})
        done_msg = "Hoàn tất đồng bộ lên Cloud! (" + " | ".join(msgs) + ")"
        _JOB_STATE.update({"running": False, "status": "done", "message": done_msg, "updated_at": _now_str()})
        if fb_job:
            fb_job.update({"status": "done", "message": done_msg, "updated_at": _now_str()})
            _push_job_state(fb_job)
    except Exception as exc:
        err_msg = f"Lỗi đồng bộ trên {socket.gethostname()}: {exc}"
        _JOB_STATE.update({"running": False, "status": "error", "message": err_msg, "last_error": str(exc)[:200], "updated_at": _now_str()})
        if fb_job:
            fb_job.update({"status": "error", "message": err_msg, "updated_at": _now_str()})
            _push_job_state(fb_job)
    finally:
        _JOB_LOCK.release()


def _check_vpn_online() -> bool:
    try:
        with socket.create_connection(("doxa2.cpc.vn", 443), timeout=2.5):
            return True
    except Exception:
        return False


def _get_db_freshness() -> Dict[str, Any]:
    from datetime import datetime
    from app.services.lv_doxa_loader import CURRENT_LV_SYNC_VER
    today_str = datetime.now().strftime("%Y-%m-%d")
    info: Dict[str, Any] = {
        "doxa2_last_date": "",
        "lv_pole_tbas": 0,
        "lv_doxa_tbas": 0,
        "lv_sync_ver_tbas": 0,
        "lv_doxa_last_at": "",
        "needs_auto_sync": False,
    }
    try:
        from app.db.database import get_conn
        conn = get_conn()
        try:
            r1 = conn.execute("SELECT MAX(stat_date) FROM tba_daily_stats").fetchone()
            info["doxa2_last_date"] = str(r1[0] or "") if r1 else ""
            r2 = conn.execute("SELECT COUNT(DISTINCT ma_diem_do) FROM ttht_lv_poles").fetchone()
            info["lv_pole_tbas"] = int(r2[0] or 0) if r2 else 0
            r3 = conn.execute("SELECT COUNT(DISTINCT ma_diem_do), MAX(updated_at) FROM lv_customer_loads WHERE is_actual=1").fetchone()
            info["lv_doxa_tbas"] = int(r3[0] or 0) if r3 else 0
            r4 = conn.execute(
                """
                SELECT COUNT(DISTINCT p.ma_diem_do), COALESCE(MAX(s.updated_at), '')
                FROM ttht_lv_poles p
                JOIN lv_doxa_sync_log s ON s.ma_diem_do = p.ma_diem_do
                WHERE s.sync_ver >= ?
                """,
                (CURRENT_LV_SYNC_VER,),
            ).fetchone()
            info["lv_sync_ver_tbas"] = int(r4[0] or 0) if r4 else 0
            info["lv_doxa_last_at"] = str((r4[1] if r4 and r4[1] else (r3[1] if r3 else "")) or "")
        finally:
            conn.close()
    except Exception:
        return info

    stale = False
    if info["doxa2_last_date"] and info["doxa2_last_date"] < today_str:
        stale = True
    if info["lv_pole_tbas"] > 0 and info["lv_sync_ver_tbas"] < info["lv_pole_tbas"]:
        stale = True
    if info["lv_doxa_last_at"]:
        try:
            dt_lv = datetime.strptime(info["lv_doxa_last_at"][:19], "%Y-%m-%dT%H:%M:%S")
            if (datetime.now() - dt_lv).total_seconds() >= 4.0 * 3600.0:
                stale = True
        except Exception:
            stale = True
    else:
        stale = True
    info["needs_auto_sync"] = stale
    return info


def _relay_poller_loop() -> None:
    last_hb = 0.0
    last_vpn_chk = 0.0
    last_auto_trigger = 0.0
    vpn_ok = False
    fresh: Dict[str, Any] = {}
    while True:
        try:
            now_ts = time.time()
            if now_ts - last_vpn_chk >= 180.0 or last_vpn_chk == 0.0:
                vpn_ok = _check_vpn_online()
                fresh = _get_db_freshness()
                last_vpn_chk = now_ts

                # Auto-Watchdog: whenever VPN is online & data is stale (>4h or behind today), sync automatically
                if vpn_ok and fresh.get("needs_auto_sync") and not _JOB_STATE["running"] and (now_ts - last_auto_trigger >= 1800.0):
                    last_auto_trigger = now_ts
                    auto_job = {
                        "status": "running",
                        "mode": "all",
                        "source": "auto_watchdog",
                        "worker_host": socket.gethostname(),
                        "message": f"Watchdog ({socket.gethostname()}): Phát hiện VPN online & dữ liệu cũ — tự động đồng bộ bù...",
                        "updated_at": _now_str(),
                    }
                    _push_job_state(auto_job)
                    threading.Thread(target=_execute_sync, args=("all", auto_job), daemon=True).start()

            hb_payload = {
                "host": socket.gethostname(),
                "online": True,
                "vpn_online": vpn_ok,
                "doxa2_last_date": fresh.get("doxa2_last_date", ""),
                "lv_pole_tbas": fresh.get("lv_pole_tbas", 0),
                "lv_doxa_tbas": fresh.get("lv_doxa_tbas", 0),
                "lv_doxa_last_at": fresh.get("lv_doxa_last_at", ""),
                "last_error": _JOB_STATE.get("last_error", ""),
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
    log_path = os.path.join(BASE_DIR, "data", "companion.log")
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    for _try in range(3):
        try:
            init_db()
            break
        except Exception as _exc:
            try:
                with open(log_path, "a", encoding="utf-8") as _lf:
                    _lf.write(f"[{_now_str()}] init_db retry {_try + 1} error: {_exc}\n")
            except Exception:
                pass
            time.sleep(3)
    threading.Thread(target=_relay_poller_loop, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", COMPANION_PORT), CompanionHandler)
    try:
        with open(log_path, "a", encoding="utf-8") as _lf:
            _lf.write(f"[{_now_str()}] PowerGrid Companion Agent listening at http://127.0.0.1:{COMPANION_PORT} (Host: {socket.gethostname()})\n")
    except Exception:
        pass
    print(f"PowerGrid Companion Agent listening at http://127.0.0.1:{COMPANION_PORT} (Host: {socket.gethostname()})")
    srv.serve_forever()

import json
import threading
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, Optional

from app.db.database import get_conn, log_audit

_SETTING_KEY = "daily_scheduler"
_DEFAULT_CFG = {
    "enabled": True,
    "hour": 6,
    "minute": 0,
    "intraday_interval_hours": 4,
    "last_run_date": None,
    "last_success_at": None,
    "last_status": "waiting",
    "last_attempt_at": None,
}
_RETRY_COOLDOWN_SECONDS = 900  # Self-heal retry every 15 min when 06:00 failed (e.g. VPN off)

_stop_evt = threading.Event()
_sched_thread: Optional[threading.Thread] = None
_trigger_fn: Optional[Callable[[Callable[[bool, str], None]], bool]] = None


def get_scheduler_config() -> Dict[str, Any]:
    conn = get_conn()
    try:
        row = conn.execute("SELECT value_json, updated_at FROM app_settings WHERE key=?", (_SETTING_KEY,)).fetchone()
        if row:
            try:
                cfg = {**_DEFAULT_CFG, **json.loads(row["value_json"])}
                cfg["updated_at"] = row["updated_at"]
                return cfg
            except Exception:
                pass
        return dict(_DEFAULT_CFG)
    finally:
        conn.close()


def save_scheduler_config(cfg: Dict[str, Any]) -> Dict[str, Any]:
    merged = {
        "enabled": bool(cfg.get("enabled", True)),
        "hour": max(0, min(23, int(cfg.get("hour", 6)))),
        "minute": max(0, min(59, int(cfg.get("minute", 0)))),
        "intraday_interval_hours": max(1, min(24, int(cfg.get("intraday_interval_hours", 4)))),
        "last_run_date": cfg.get("last_run_date"),
        "last_success_at": cfg.get("last_success_at"),
        "last_status": cfg.get("last_status", "waiting"),
        "last_attempt_at": cfg.get("last_attempt_at"),
    }
    now_iso = datetime.now().isoformat(timespec="seconds")
    conn = get_conn()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO app_settings (key, value_json, updated_at) VALUES (?, ?, ?)",
            (_SETTING_KEY, json.dumps(merged, ensure_ascii=False), now_iso),
        )
        conn.commit()
    finally:
        conn.close()
    return {**merged, "updated_at": now_iso}


def _on_job_complete(ok: bool, msg: str) -> None:
    """Confirm completion ONLY after pipeline succeeds; on error keep today open for automatic retry."""
    now = datetime.now()
    today_str = now.strftime("%Y-%m-%d")
    cfg = get_scheduler_config()
    if ok:
        cfg["last_run_date"] = today_str
        cfg["last_success_at"] = now.isoformat(timespec="seconds")
        cfg["last_status"] = f"success@{now.strftime('%H:%M')}"
    else:
        cfg["last_status"] = f"retry_wait: {msg[:80]}"
    save_scheduler_config(cfg)
    log_audit(
        "SCHEDULER_RESULT",
        today_str,
        {"success": ok, "status": cfg["last_status"]},
        actor="scheduler",
    )


def compute_smart_quick_range(max_gap_days: int = 90) -> tuple[str, str]:
    """Compute [start_date, end_date] bridging any gap from warehouse max_d up to today."""
    now = datetime.now()
    today_dt = now.replace(hour=0, minute=0, second=0, microsecond=0)
    yesterday_dt = today_dt - timedelta(days=1)
    min_floor = today_dt - timedelta(days=max_gap_days)
    start_dt = yesterday_dt

    conn = get_conn()
    try:
        row = conn.execute("SELECT MAX(stat_date) FROM tba_daily_stats").fetchone()
        max_d = row[0] if row and row[0] else None
    finally:
        conn.close()

    if max_d:
        try:
            max_dt = datetime.strptime(max_d[:10], "%Y-%m-%d")
            # Re-fetch from max_d itself so partial day / missing evening hours are seamlessly filled
            if max_dt < yesterday_dt:
                start_dt = max(min_floor, max_dt)
        except ValueError:
            pass
    return start_dt.strftime("%Y-%m-%d"), today_dt.strftime("%Y-%m-%d")


def _should_trigger(cfg: Dict[str, Any], now: datetime) -> bool:
    today_str = now.strftime("%Y-%m-%d")
    if not cfg.get("enabled"):
        return False
    past_due = now.hour > cfg["hour"] or (now.hour == cfg["hour"] and now.minute >= cfg["minute"])
    if not past_due:
        return False
    if cfg.get("last_run_date") == today_str:
        # Intraday refresh every N hours (default 4h) so noon/afternoon/evening peaks stay fresh
        interval_sec = max(1, int(cfg.get("intraday_interval_hours", 4))) * 3600
        last_ok = cfg.get("last_success_at")
        if not last_ok:
            return False
        try:
            if (now - datetime.fromisoformat(last_ok)).total_seconds() < interval_sec:
                return False
        except ValueError:
            return False
    last_attempt = cfg.get("last_attempt_at")
    if last_attempt:
        try:
            elapsed = (now - datetime.fromisoformat(last_attempt)).total_seconds()
            if elapsed < _RETRY_COOLDOWN_SECONDS:
                return False
        except ValueError:
            pass
    return True


_last_ttht_check_ts: float = 0.0


def _maybe_sync_ttht(now: datetime) -> None:
    """Automatically sync TTHT grid every 6 hours while the session cookie is valid."""
    global _last_ttht_check_ts
    import time
    now_ts = time.time()
    if now_ts - _last_ttht_check_ts < 300.0:
        return
    _last_ttht_check_ts = now_ts
    try:
        from app.services.ttht_sync import TthtAuthError, get_ttht_status, sync_ttht_grid
        st = get_ttht_status()
        if not st.get("has_cookie") or st.get("expired"):
            return
        last_sync = st.get("last_sync") or ""
        if last_sync:
            try:
                dt_last = datetime.fromisoformat(last_sync)
                if (now - dt_last).total_seconds() < 6 * 3600:
                    return
            except ValueError:
                pass
        sync_ttht_grid(madviqly="PC08EE")
    except Exception:
        pass


def _loop() -> None:
    while not _stop_evt.is_set():
        try:
            cfg = get_scheduler_config()
            now = datetime.now()
            if _should_trigger(cfg, now) and _trigger_fn is not None:
                cfg["last_attempt_at"] = now.isoformat(timespec="seconds")
                cfg["last_status"] = f"running@{now.strftime('%H:%M')}"
                save_scheduler_config(cfg)
                started = _trigger_fn(_on_job_complete)
                if not started:
                    cfg["last_status"] = "busy_retry_wait"
                    save_scheduler_config(cfg)
            _maybe_sync_ttht(now)
        except Exception:
            pass
        _stop_evt.wait(30.0)


def start_scheduler(trigger_smart_sync_fn: Callable[[Callable[[bool, str], None]], bool]) -> None:
    global _sched_thread, _trigger_fn
    _trigger_fn = trigger_smart_sync_fn
    if get_scheduler_config().get("last_run_date") is None and not get_conn_exists_setting():
        save_scheduler_config(_DEFAULT_CFG)
    if _sched_thread is not None and _sched_thread.is_alive():
        return
    _stop_evt.clear()
    _sched_thread = threading.Thread(target=_loop, name="evn-daily-scheduler", daemon=True)
    _sched_thread.start()


def get_conn_exists_setting() -> bool:
    conn = get_conn()
    try:
        r = conn.execute("SELECT 1 FROM app_settings WHERE key=?", (_SETTING_KEY,)).fetchone()
        return r is not None
    finally:
        conn.close()


def stop_scheduler() -> None:
    _stop_evt.set()

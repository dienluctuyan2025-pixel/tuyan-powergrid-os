import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    import pandas as pd
except ImportError:  # Lightweight cloud/Vercel runtime without local Parquet
    pd = None

from app.core.config import settings
from app.services.grid_math import parse_ts

_STREAM_DIRS = {
    "tsvh_dspm": "tsvh_dspm",
    "a30_dspm": "a30_dspm",
    "tsvh_rf": "tsvh_rf",
}


def _stream_dir(stream: str) -> Path:
    d = settings.BRONZE_DIR / _STREAM_DIRS[stream]
    d.mkdir(parents=True, exist_ok=True)
    return d


def _month_key_for_tsvh(row: Dict[str, Any]) -> Tuple[str, str]:
    dt = parse_ts(row.get("NGAYGIO") or row.get("TIME"))
    ts_str = str(row.get("NGAYGIO") or row.get("TIME") or "")
    if dt:
        return dt.strftime("%Y-%m"), dt.strftime("%Y-%m-%d %H:%M:%S")
    if len(ts_str) >= 10:
        return ts_str[:7], ts_str
    return "", ""


def _month_key_for_a30(row: Dict[str, Any]) -> Tuple[str, str]:
    d = str(row.get("NGAY") or row.get("STARTDATE") or "")[:10]
    if len(d) != 10:
        return "", ""
    t = str(row.get("THOIGIAN") or row.get("GIO") or row.get("NGAYGIO") or row.get("ID") or "")
    return d[:7], f"{d}|{t}"


def _write_month_parquet(path: Path, new_df: Any, key_cols: List[str]) -> int:
    if pd is None or new_df is None or new_df.empty:
        return 0
    if path.exists():
        try:
            old_df = pd.read_parquet(path)
            combined = pd.concat([old_df, new_df], ignore_index=True)
        except Exception:
            combined = new_df
    else:
        combined = new_df
    combined = combined.drop_duplicates(subset=key_cols, keep="last")
    combined.to_parquet(path, index=False, compression="snappy")
    return len(combined)


def _save_stream(
    stream: str,
    payload_map: Dict[str, List[Dict[str, Any]]],
    is_a30: bool = False,
) -> Dict[str, Any]:
    if pd is None:
        return {"stream": stream, "rows_in": 0, "files": {}}
    by_month: Dict[str, List[Dict[str, Any]]] = {}
    raw_rows = 0
    for code, rows in (payload_map or {}).items():
        for idx, r in enumerate(rows or []):
            if is_a30:
                ym, sig = _month_key_for_a30(r)
                if not ym:
                    continue
                stat_date = sig[:10]
                if sig.endswith("|"):
                    sig = f"{stat_date}#{idx}"
            else:
                ym, sig = _month_key_for_tsvh(r)
                if not ym:
                    continue
                stat_date = sig[:10]
            raw_rows += 1
            by_month.setdefault(ym, []).append(
                {
                    "ma_diem_do": code,
                    "stat_date": stat_date,
                    "ts_key": sig,
                    "payload_json": json.dumps(r, ensure_ascii=False, separators=(",", ":")),
                }
            )

    sdir = _stream_dir(stream)
    for ym, recs in by_month.items():
        df = pd.DataFrame(recs)
        _write_month_parquet(sdir / f"{ym}.parquet", df, ["ma_diem_do", "ts_key"])
    return {"rows": raw_rows, "months": sorted(by_month.keys())}


def save_bronze_batch(
    dspm_op: Dict[str, List[Dict[str, Any]]],
    dspm_a30: Dict[str, List[Dict[str, Any]]],
    spider_tsvh: Dict[str, List[Dict[str, Any]]],
) -> Dict[str, Any]:
    """Persist raw EVN payloads losslessly into monthly Snappy Parquet partitions."""
    r1 = _save_stream("tsvh_dspm", dspm_op, is_a30=False)
    r2 = _save_stream("a30_dspm", dspm_a30, is_a30=True)
    r3 = _save_stream("tsvh_rf", spider_tsvh, is_a30=False)
    months = sorted(set(r1["months"]) | set(r2["months"]) | set(r3["months"]))
    return {
        "tsvh_dspm_rows": r1["rows"],
        "a30_dspm_rows": r2["rows"],
        "tsvh_rf_rows": r3["rows"],
        "months": months,
    }


def _months_in_range(start_date: str, end_date: str) -> List[str]:
    s_dt = datetime.strptime(start_date[:10], "%Y-%m-%d")
    e_dt = datetime.strptime(end_date[:10], "%Y-%m-%d")
    months = []
    cur = s_dt.replace(day=1)
    end_m = e_dt.replace(day=1)
    while cur <= end_m:
        months.append(cur.strftime("%Y-%m"))
        if cur.month == 12:
            cur = cur.replace(year=cur.year + 1, month=1)
        else:
            cur = cur.replace(month=cur.month + 1)
    return months


def read_bronze_range(
    stream: str,
    start_date: str,
    end_date: str,
    codes: Optional[List[str]] = None,
) -> Dict[str, List[Dict[str, Any]]]:
    """Load lossless Bronze rows back into stream dicts keyed by ma_diem_do."""
    if pd is None:
        return {}
    sdir = _stream_dir(stream)
    code_set = set(codes) if codes else None
    out: Dict[str, List[Dict[str, Any]]] = {}
    for ym in _months_in_range(start_date, end_date):
        p = sdir / f"{ym}.parquet"
        if not p.exists():
            continue
        filters = [("stat_date", ">=", start_date[:10]), ("stat_date", "<=", end_date[:10])]
        if code_set is not None and len(code_set) <= 50:
            filters.append(("ma_diem_do", "in", list(code_set)))
        try:
            df = pd.read_parquet(p, filters=filters)
        except Exception:
            df = pd.read_parquet(p)
        if df.empty:
            continue
        df = df[(df["stat_date"] >= start_date[:10]) & (df["stat_date"] <= end_date[:10])]
        if code_set is not None:
            df = df[df["ma_diem_do"].isin(code_set)]
        for code, pjson in zip(df["ma_diem_do"].tolist(), df["payload_json"].tolist()):
            out.setdefault(code, []).append(json.loads(pjson))
    return out


def get_bronze_stats() -> Dict[str, Any]:
    """Summarize stored Bronze Parquet partitions, file sizes, and row counts."""
    summary: Dict[str, Any] = {"streams": {}, "total_rows": 0, "total_size_mb": 0.0, "months": []}
    all_months = set()
    total_bytes = 0
    for s in _STREAM_DIRS:
        sdir = _stream_dir(s)
        files = sorted(sdir.glob("*.parquet"))
        s_rows = 0
        s_bytes = 0
        for f in files:
            all_months.add(f.stem)
            s_bytes += f.stat().st_size
            try:
                import pyarrow.parquet as pq
                s_rows += pq.read_metadata(f).num_rows
            except Exception:
                pass
        summary["streams"][s] = {
            "files": len(files),
            "rows": s_rows,
            "size_mb": round(s_bytes / (1024 * 1024), 2),
        }
        summary["total_rows"] += s_rows
        total_bytes += s_bytes
    summary["total_size_mb"] = round(total_bytes / (1024 * 1024), 2)
    summary["months"] = sorted(all_months)
    return summary

"""EVNCPC TTHT (ttht.cpc.vn) GIS, GPS Coordinates, Lines & Equipment Sync Service."""

from __future__ import annotations

import base64
import json
import math
import os
import re
import ssl
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from app.db.database import get_conn, log_audit

TTHT_BASE_URL = "https://ttht.cpc.vn"


class TthtAuthError(Exception):
    """Raised when TTHT session cookies are missing or expired."""


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Calculate great-circle distance in kilometers between two GPS coordinates."""
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return round(2.0 * r * math.asin(min(1.0, math.sqrt(a))), 3)


def format_distance_label(km: Optional[float]) -> str:
    if km is None:
        return ""
    if km < 1.0:
        return f"{int(round(km * 1000))} m"
    return f"{km:.2f} km"


def _norm_txt(s: str) -> str:
    txt = unicodedata.normalize("NFKD", (s or "").replace("Đ", "D").replace("đ", "d"))
    txt = "".join(ch for ch in txt if not unicodedata.combining(ch)).lower()
    return re.sub(r"[^a-z0-9]+", " ", txt).strip()


def _extract_t_e_tokens(s: str) -> List[str]:
    """Extract normalized T.xxx / E.xxx substation numbers from strings like 'E266 - DN...' or 'T.266'."""
    return re.findall(r"\b[et]\.?(\d{2,4})\b", (s or "").lower())


def _decode_ttht_user(cookie_str: str) -> Dict[str, Any]:
    m = re.search(r"ttht_keycookies=([^;\s]+)", cookie_str or "")
    if not m:
        return {}
    try:
        jwt_tok = urllib.parse.unquote(m.group(1))
        parts = jwt_tok.split(".")
        if len(parts) < 2:
            return {}
        pad = parts[1] + "=" * (-len(parts[1]) % 4)
        payload = json.loads(base64.urlsafe_b64decode(pad).decode("utf-8", errors="ignore"))
        user = payload.get("user") or {}
        exp = payload.get("exp")
        return {
            "username": user.get("TEN_DANGNHAP") or "",
            "madviqly": user.get("MA_DVIQLY") or "PC08EE",
            "exp": exp,
            "expired": bool(exp and datetime.now().timestamp() > float(exp)),
        }
    except Exception:
        return {}


def _get_setting(conn: Any, key: str) -> str:
    row = conn.execute("SELECT value_json FROM app_settings WHERE key=?", (key,)).fetchone()
    return (row["value_json"] or "") if row else ""


def _set_setting(conn: Any, key: str, value: str) -> None:
    now = datetime.now().isoformat(timespec="seconds")
    conn.execute(
        """
        INSERT INTO app_settings(key, value_json, updated_at) VALUES(?, ?, ?)
        ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at
        """,
        (key, value, now),
    )


def _ttht_get_json(path: str, cookie_str: str) -> Any:
    if not (cookie_str or "").strip():
        raise TthtAuthError("Chưa cấu hình Cookie phiên đăng nhập TTHT.")
    url = f"{TTHT_BASE_URL}{path}"
    req = urllib.request.Request(
        url,
        headers={
            "Cookie": cookie_str.strip(),
            "x-requested-with": "XMLHttpRequest",
            "Accept": "application/json, text/plain, */*",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        },
    )
    ctx = ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, timeout=45, context=ctx) as resp:
            final_url = resp.geturl()
            if "sso" in final_url.lower() and "login" in final_url.lower():
                raise TthtAuthError("Phiên đăng nhập TTHT đã hết hạn (chuyển hướng về SSO). Vui lòng cập nhật lại Cookie.")
            raw = resp.read().decode("utf-8", errors="ignore")
            try:
                return json.loads(raw)
            except json.JSONDecodeError as exc:
                raise TthtAuthError("TTHT không trả về JSON (có thể phiên Cookie đã hết hạn).") from exc
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise TthtAuthError(f"TTHT từ chối truy cập (HTTP {exc.code}). Vui lòng đăng nhập lại và cập nhật Cookie.") from exc
        raise RuntimeError(f"Lỗi gọi API TTHT ({path}): HTTP {exc.code}") from exc


def save_ttht_cookie(cookie_str: str) -> Dict[str, Any]:
    cleaned = (cookie_str or "").strip()
    if not cleaned:
        raise ValueError("Vui lòng dán chuỗi Cookie từ trình duyệt đang đăng nhập ttht.cpc.vn")
    if cleaned.startswith("["):
        try:
            arr = json.loads(cleaned)
            if isinstance(arr, list):
                cleaned = "; ".join(f"{c['name']}={c['value']}" for c in arr if isinstance(c, dict) and c.get("name") and c.get("value") is not None)
        except Exception:
            pass
    if cleaned.lower().startswith("cookie:"):
        cleaned = cleaned[7:].strip()
    if cleaned.startswith("eyJ") and "=" not in cleaned.split(";")[0]:
        cleaned = f"ttht_keycookies={cleaned}"

    user_info = _decode_ttht_user(cleaned)
    madvi = user_info.get("madviqly") or "PC08EE"
    if os.getenv("VERCEL") or os.getenv("DISABLE_SCHEDULER"):
        if user_info.get("expired"):
            raise TthtAuthError("Cookie TTHT đã hết hạn! Vui lòng đăng nhập lại ttht.cpc.vn rồi copy Cookie mới.")
        feeder_cnt = 10
    else:
        # Verify live connectivity before saving, but don't discard a freshly-captured valid JWT if VPN read times out
        try:
            feeders = _ttht_get_json(f"/api/TRUNGTHE_getDMXuattuyen_byListDviqly?MA_DVIQLY={urllib.parse.quote(madvi)}", cleaned)
            feeder_cnt = len(feeders) if isinstance(feeders, list) else len((feeders or {}).get("result") or [])
        except TthtAuthError:
            raise
        except Exception:
            if user_info.get("exp") and not user_info.get("expired"):
                feeder_cnt = 10
            else:
                raise

    conn = get_conn()
    try:
        _set_setting(conn, "ttht_cookie", cleaned)
        _set_setting(conn, "ttht_user_info", json.dumps(user_info, ensure_ascii=False))
        log_audit("TTHT_COOKIE_SAVE", madvi, {"username": user_info.get("username"), "feeders": feeder_cnt}, conn=conn)
        conn.commit()
    finally:
        conn.close()
    from app.db.firebase_sync import fb_put_record
    fb_put_record("ttht_session", "current", {
        "ttht_cookie": cleaned,
        "ttht_user_info": json.dumps(user_info, ensure_ascii=False),
    })
    return {"success": True, "user": user_info, "feeder_count": feeder_cnt}


def get_ttht_status() -> Dict[str, Any]:
    conn = get_conn()
    try:
        cookie = _get_setting(conn, "ttht_cookie")
        last_sync = _get_setting(conn, "ttht_last_sync")
        gis_cnt = conn.execute("SELECT COUNT(*) FROM ttht_tba_gis").fetchone()[0]
        line_cnt = conn.execute("SELECT COUNT(*) FROM ttht_lines").fetchone()[0]
        user_info = _decode_ttht_user(cookie) if cookie else {}
        return {
            "has_cookie": bool(cookie),
            "expired": bool(user_info.get("expired")) if cookie else True,
            "user": user_info,
            "last_sync": last_sync,
            "gis_count": int(gis_cnt or 0),
            "line_count": int(line_cnt or 0),
        }
    finally:
        conn.close()


_COMMUNE_SUFFIX_RE = re.compile(
    r"\s*[-–_,]\s*(?:an my|an chan|an hiep|an linh|an ninh(?:\s+(?:tay|dong))?|an dan|an thach|an hai|an cu|an hoa(?:\s+hai)?|an tho|chi thanh|tuy an(?:\s+(?:tay|dong|nam|bac))?)\s*$"
)


def _norm_station_base(raw: str) -> str:
    s = re.sub(r"\([^)]*\)", "", str(raw or "")).strip()
    s = re.sub(r"^(?:trạm|tram|tba)?\s*[et]\.?\d+[^ ]*\s*[-–:/]+\s*", "", s, flags=re.IGNORECASE).strip()
    # Collapse abbreviation dots (e.g. "N.V.H" -> "NVH", "T.Đ.C" -> "TĐC") before accent stripping
    s = re.sub(r"(?<=\w)\.(?=\w)", "", s)
    n = _norm_txt(s)
    n = re.sub(r"\bqui\b", "quy", n)
    n = re.sub(r"\btt\b", "thi tran", n)
    n = re.sub(r"\bnha van hoa\b", "nvh", n)
    n = re.sub(r"\btai dinh cu\b", "tdc", n)
    n = re.sub(r"\bcong ty\b", "cty", n)
    return re.sub(r"\s+", " ", n).strip()


def _build_master_lookup(master_rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    by_num: Dict[str, List[str]] = {}
    by_norm: Dict[str, str] = {}
    by_code: Dict[str, Dict[str, str]] = {}
    sdnl_by_name: Dict[str, List[str]] = {}
    try:
        from app.services.sdnl_parser import get_cached_sdnl_catalog
        for s_item in (get_cached_sdnl_catalog() or []):
            s_nm = _norm_station_base(s_item.get("ten_tba") or "")
            if s_nm:
                sdnl_by_name[s_nm] = _extract_t_e_tokens(s_item.get("ma_phu") or s_item.get("ten_tba") or "")
    except Exception:
        pass

    for m in master_rows:
        code = m["ma_diem_do"]
        raw_name = m.get("ten_tba") or ""
        nm = _norm_station_base(raw_name)
        nm_short = _COMMUNE_SUFFIX_RE.sub("", nm).strip() or nm
        xt_norm = re.sub(r"[^0-9A-Z]", "", (m.get("xt") or "").upper())
        by_code[code] = {"norm": nm, "short": nm_short, "xt": xt_norm}
        toks = _extract_t_e_tokens(m.get("ma_phu") or "") + _extract_t_e_tokens(raw_name)
        for s_tok in sdnl_by_name.get(nm_short, []) + sdnl_by_name.get(nm, []):
            if s_tok not in toks:
                toks.append(s_tok)
        for tok in toks:
            by_num.setdefault(tok, []).append(code)
        if nm and nm not in by_norm:
            by_norm[nm] = code
        if nm_short and nm_short not in by_norm:
            by_norm[nm_short] = code
    return {"by_num": by_num, "by_norm": by_norm, "by_code": by_code}


def _match_pole_to_master(
    pole: Dict[str, Any],
    lookup: Dict[str, Any],
    hard_map: Optional[Dict[str, str]] = None,
) -> Optional[str]:
    ma_tram = (pole.get("MA_TRAM") or "").strip()
    if hard_map and ma_tram and ma_tram in hard_map:
        return hard_map[ma_tram]

    ten_tram = pole.get("TEN_TRAM") or ""
    so_cot = pole.get("SO_COT") or ""
    xt_pole = re.sub(r"[^0-9A-Z]", "", f"{ten_tram} {so_cot}".upper())
    cleaned = re.sub(r"^(trạm|tba)?\s*[et]\.?\d+[^ ]*\s*[-–:/]?\s*", "", ten_tram, flags=re.IGNORECASE).strip()
    nm = _norm_station_base(cleaned)
    nm_short = _COMMUNE_SUFFIX_RE.sub("", nm).strip() or nm
    nm_nums = re.findall(r"\b\d+\b", nm_short)

    # 1. Exact normalized station name match
    for cand_nm in (nm, nm_short):
        if cand_nm and cand_nm in lookup["by_norm"]:
            return lookup["by_norm"][cand_nm]

    # 2. Candidate scoring by E/T token + station name + feeder code (prevents 472/482 or 474/484 collisions)
    by_code = lookup.get("by_code") or {}
    best_code: Optional[str] = None
    best_score = -1
    for src in (ten_tram, so_cot):
        for tok in _extract_t_e_tokens(src):
            for code in lookup["by_num"].get(tok, []):
                meta = by_code.get(code, {})
                c_nm = meta.get("short") or meta.get("norm") or ""
                c_xt = meta.get("xt") or ""
                c_nums = re.findall(r"\b\d+\b", c_nm)
                score = 10
                if nm_short and c_nm:
                    w_pole = {w for w in nm_short.split() if len(w) >= 2}
                    w_cand = {w for w in c_nm.split() if len(w) >= 2}
                    shared_w = w_pole & w_cand
                    if nm_short == c_nm:
                        score += 100
                    elif (nm_short in c_nm or c_nm in nm_short) and nm_nums == c_nums:
                        score += 60
                    elif nm_short.startswith(c_nm) or c_nm.startswith(nm_short):
                        score += 40
                    elif len(shared_w) >= 2 or (len(shared_w) == 1 and len(w_cand) <= 2):
                        score += 30 + 10 * len(shared_w)
                    elif ma_tram.upper().startswith(("EH", "ED")) and len(lookup["by_num"].get(tok, [])) == 1:
                        score += 20
                    else:
                        score -= 30  # penalize explicit name mismatch (e.g. Tuy Dương 2 vs Hà Yến)
                elif ma_tram.upper().startswith(("EH", "ED")) and len(lookup["by_num"].get(tok, [])) == 1:
                    score += 20
                if c_xt and c_xt in xt_pole:
                    score += 40
                if score > best_score:
                    best_score = score
                    best_code = code
    if best_code and best_score >= 20:
        return best_code

    # 3. Feeder + base-name match (e.g. "Giai Sơn (T.632)" <-> "Giai Sơn - An Mỹ" on same feeder 479AMY)
    if nm_short and len(nm_short) >= 4:
        best_fb_code: Optional[str] = None
        best_fb_score = -1
        for code, meta in by_code.items():
            c_nm = meta.get("short") or meta.get("norm") or ""
            c_xt = meta.get("xt") or ""
            c_nums = re.findall(r"\b\d+\b", c_nm)
            if not c_nm or nm_nums != c_nums:
                continue
            if not (c_nm == nm_short or c_nm.startswith(nm_short + " ") or nm_short.startswith(c_nm + " ")):
                continue
            sc_fb = 40 + (30 if (c_xt and c_xt in xt_pole) else 0) - abs(len(c_nm) - len(nm_short))
            if sc_fb > best_fb_score:
                best_fb_score = sc_fb
                best_fb_code = code
        if best_fb_code and best_fb_score >= 20:
            return best_fb_code
    return None


def sync_ttht_grid(madviqly: str = "PC08EE") -> Dict[str, Any]:
    """Sync all feeders, lines, TBA GPS coordinates, and pole equipment from ttht.cpc.vn into SQLite."""
    conn = get_conn()
    try:
        cookie = _get_setting(conn, "ttht_cookie")
        if not cookie:
            raise TthtAuthError("Chưa nạp Cookie phiên TTHT. Vui lòng dán Cookie từ trình duyệt trước.")
        master_rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT * FROM master_tba
                WHERE status IN ('active', 'auto_new')
                  AND COALESCE(ma_diem_do, '') != ''
                ORDER BY CASE WHEN status='active' THEN 0 ELSE 1 END
                """
            ).fetchall()
            if "chuyên" not in (dict(r).get("doi_tuong") or "").lower()
            and "khách hàng" not in (dict(r).get("doi_tuong") or "").lower()
        ]
        hard_map: Dict[str, str] = {}
        try:
            for mr in conn.execute("SELECT ttht_ma_tram, ma_diem_do FROM ttht_station_mapping").fetchall():
                if mr["ttht_ma_tram"] and mr["ma_diem_do"]:
                    hard_map[mr["ttht_ma_tram"]] = mr["ma_diem_do"]
        except Exception:
            pass
    finally:
        conn.close()

    # 1. Equipment catalog
    eq_raw = _ttht_get_json("/api/trung-the/danh-muc-thiet-bi", cookie)
    eq_list = eq_raw if isinstance(eq_raw, list) else (eq_raw.get("result") or [])
    eq_map = {
        (e.get("MA_LOAITHIETBI") or "").strip(): (e.get("TEN_LOAITHIETBI") or e.get("MA_LOAITHIETBI") or "").strip()
        for e in eq_list
        if e.get("MA_LOAITHIETBI")
    }

    # 2. Feeders list
    fd_raw = _ttht_get_json(f"/api/TRUNGTHE_getDMXuattuyen_byListDviqly?MA_DVIQLY={urllib.parse.quote(madviqly)}", cookie)
    fd_list = fd_raw if isinstance(fd_raw, list) else (fd_raw.get("result") or [])
    feeder_codes = sorted({(f.get("MA_XUATTUYEN") or "").strip() for f in fd_list if f.get("MA_XUATTUYEN")})

    # 3. Lines catalog
    dz_raw = _ttht_get_json(f"/api/cao-the/danh-muc-dz?orgid={urllib.parse.quote(madviqly)}", cookie)
    dz_list = dz_raw if isinstance(dz_raw, list) else (dz_raw.get("result") or [])

    # 4. Poles & Substations per feeder
    lookup = _build_master_lookup(master_rows)
    now = datetime.now().isoformat(timespec="seconds")
    gis_records: Dict[str, Tuple[Any, ...]] = {}
    all_subs_records: Dict[str, Tuple[Any, ...]] = {}
    total_poles_scanned = 0
    total_tba_poles = 0

    for xt in feeder_codes:
        res_p = _ttht_get_json(
            f"/api/cao-the/danhsachcot?madviqly={urllib.parse.quote(madviqly)}&maxuattuyen={urllib.parse.quote(xt)}",
            cookie,
        )
        poles = res_p if isinstance(res_p, list) else (res_p.get("result") or [])
        total_poles_scanned += len(poles)
        for p in poles:
            lk2 = (p.get("LK_COT2") or "").strip().upper()
            ma_tram = (p.get("MA_TRAM") or "").strip()
            ten_tram = (p.get("TEN_TRAM") or "").strip()
            if lk2 == "SPRIVATE":
                continue
            if lk2 != "SPUBLIC" and not ma_tram:
                continue
            total_tba_poles += 1
            try:
                lat = float(p.get("X_COT")) if p.get("X_COT") not in (None, "") else None
                lon = float(p.get("Y_COT")) if p.get("Y_COT") not in (None, "") else None
            except (TypeError, ValueError):
                lat, lon = None, None
            if lat is None or lon is None:
                continue

            matched_code = _match_pole_to_master(p, lookup, hard_map=hard_map)
            if ma_tram:
                all_subs_records[ma_tram] = (
                    ma_tram,
                    ten_tram,
                    lk2 or "SPUBLIC",
                    xt,
                    (p.get("SO_COT") or "").strip(),
                    lat,
                    lon,
                    matched_code or "",
                    now,
                )
            if not matched_code:
                continue

            raw_eq_codes = [c.strip() for c in str(p.get("MA_LOAITHIETBI") or "").split(",") if c.strip()]
            eq_names = [eq_map.get(c, c) for c in raw_eq_codes]

            gis_records[matched_code] = (
                matched_code,
                ma_tram,
                ten_tram,
                lk2 or "SPUBLIC",
                xt,
                (p.get("MA_DUONGDAY") or "").strip(),
                (p.get("TEN_DUONGDAY") or "").strip(),
                (p.get("SO_COT") or "").strip(),
                lat,
                lon,
                (p.get("LOAI_COT") or "").strip(),
                str(p.get("CHIEU_CAO") or "").strip(),
                (p.get("NHA_SANXUAT") or "").strip(),
                json.dumps(eq_names, ensure_ascii=False),
                (p.get("LK_COT3") or "").strip(),
                (p.get("LK_COT1") or "").strip(),
                now,
            )

    # 4b. Low-voltage substation catalog recovery (/api/HATHE_getDMTram_byMadviqly)
    # Catches newer/renamed stations whose MV pole lacks MA_TRAM/TEN_TRAM in TRUNGTHE.
    try:
        hathe_raw = _ttht_get_json(f"/api/HATHE_getDMTram_byMadviqly/{urllib.parse.quote(madviqly)}", cookie)
    except Exception:
        hathe_raw = []
    hathe_trams = (
        hathe_raw
        if isinstance(hathe_raw, list)
        else (hathe_raw.get("result") or [] if isinstance(hathe_raw, dict) else [])
    )
    for ht in hathe_trams:
        ma_tram = (ht.get("MA_TRAM") or "").strip()
        ten_tram = (ht.get("TEN_TRAM") or "").strip()
        loai_tram = (ht.get("LOAI_TRAM") or "").strip().upper()
        if not ma_tram:
            continue
        pseudo_pole = {"MA_TRAM": ma_tram, "TEN_TRAM": ten_tram, "SO_COT": ""}
        matched_code = _match_pole_to_master(pseudo_pole, lookup, hard_map=hard_map)
        if not matched_code:
            continue
        existing = gis_records.get(matched_code)
        if existing and (existing[1] or "").strip():
            continue
        lat = existing[8] if existing else None
        lon = existing[9] if existing else None
        so_cot = existing[7] if existing else ""
        if lat is None or lon is None:
            try:
                lv_raw = _ttht_get_json(
                    f"/api/HATHE_getDSCot_byTramhathe/{urllib.parse.quote(madviqly)}/%20/HA_THE/{urllib.parse.quote(ma_tram)}",
                    cookie,
                )
                lv_poles = (
                    lv_raw
                    if isinstance(lv_raw, list)
                    else (lv_raw.get("result") or [] if isinstance(lv_raw, dict) else [])
                )
            except Exception:
                lv_poles = []
            for lp in lv_poles:
                try:
                    lx = float(lp.get("X_COT")) if lp.get("X_COT") not in (None, "") else None
                    ly = float(lp.get("Y_COT")) if lp.get("Y_COT") not in (None, "") else None
                except (TypeError, ValueError):
                    lx, ly = None, None
                if lx is None or ly is None:
                    continue
                lp_cot = (lp.get("SO_COT") or "").strip()
                if lat is None or lon is None:
                    lat, lon, so_cot = lx, ly, lp_cot
                if lp_cot.upper() in ("0", "TBA") or lp_cot.upper().startswith("TBA"):
                    lat, lon, so_cot = lx, ly, lp_cot
                    break
        if lat is None or lon is None:
            continue
        tram_type = loai_tram or (existing[3] if existing else "SPUBLIC") or "SPUBLIC"
        xt = existing[4] if existing else ""
        all_subs_records[ma_tram] = (
            ma_tram,
            ten_tram,
            tram_type,
            xt,
            so_cot,
            lat,
            lon,
            matched_code,
            now,
        )
        gis_records[matched_code] = (
            matched_code,
            ma_tram,
            ten_tram,
            tram_type,
            xt,
            existing[5] if existing else "",
            existing[6] if existing else "",
            so_cot,
            lat,
            lon,
            existing[10] if existing else "",
            existing[11] if existing else "",
            existing[12] if existing else "",
            existing[13] if existing else "[]",
            existing[14] if existing else "",
            existing[15] if existing else "",
            now,
        )

    conn = get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        for dz in dz_list:
            m_dz = (dz.get("MA_DUONGDAY") or "").strip()
            if not m_dz:
                continue
            conn.execute(
                """
                INSERT INTO ttht_lines(ma_duongday, ma_xuattuyen, ma_tramnguon, ten_duongday, hieu_dien_the, ma_duongday_cha, updated_at)
                VALUES(?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(ma_duongday) DO UPDATE SET
                    ma_xuattuyen=excluded.ma_xuattuyen,
                    ma_tramnguon=excluded.ma_tramnguon,
                    ten_duongday=excluded.ten_duongday,
                    hieu_dien_the=excluded.hieu_dien_the,
                    ma_duongday_cha=excluded.ma_duongday_cha,
                    updated_at=excluded.updated_at
                """,
                (
                    m_dz,
                    (dz.get("MA_XUATTUYEN") or "").strip(),
                    (dz.get("MA_TRAMNGUON") or "").strip(),
                    (dz.get("TEN_DUONGDAY") or "").strip(),
                    (dz.get("HIEUDIENTHE") or "").strip(),
                    (dz.get("MA_DUONGDAY_CHA") or "").strip(),
                    now,
                ),
            )

        old_gis = {
            r["ma_diem_do"]: (r["ttht_ma_tram"] or "").strip()
            for r in conn.execute("SELECT ma_diem_do, ttht_ma_tram FROM ttht_tba_gis").fetchall()
        }
        for rec in gis_records.values():
            old_tram = old_gis.get(rec[0], "")
            new_tram = (rec[1] or "").strip()
            if old_tram and new_tram and old_tram != new_tram:
                conn.execute("DELETE FROM ttht_lv_poles WHERE ma_diem_do=?", (rec[0],))
                conn.execute("DELETE FROM ttht_lv_pole_loads WHERE ma_diem_do=?", (rec[0],))
            conn.execute(
                """
                INSERT INTO ttht_tba_gis (
                    ma_diem_do, ttht_ma_tram, ttht_ten_tram, tram_type, xuattuyen,
                    ma_duongday, ten_duongday, so_cot, lat, lon, loai_cot, chieu_cao,
                    nha_san_xuat, thiet_bi_json, lk_cot_truoc, lk_cot_sau, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(ma_diem_do) DO UPDATE SET
                    ttht_ma_tram=excluded.ttht_ma_tram,
                    ttht_ten_tram=excluded.ttht_ten_tram,
                    tram_type=excluded.tram_type,
                    xuattuyen=excluded.xuattuyen,
                    ma_duongday=excluded.ma_duongday,
                    ten_duongday=excluded.ten_duongday,
                    so_cot=excluded.so_cot,
                    lat=excluded.lat,
                    lon=excluded.lon,
                    loai_cot=excluded.loai_cot,
                    chieu_cao=excluded.chieu_cao,
                    nha_san_xuat=excluded.nha_san_xuat,
                    thiet_bi_json=excluded.thiet_bi_json,
                    lk_cot_truoc=excluded.lk_cot_truoc,
                    lk_cot_sau=excluded.lk_cot_sau,
                    updated_at=excluded.updated_at
                """,
                rec,
            )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS ttht_all_substations (
                ttht_ma_tram TEXT PRIMARY KEY,
                ttht_ten_tram TEXT DEFAULT '',
                tram_type TEXT DEFAULT '',
                xuattuyen TEXT DEFAULT '',
                so_cot TEXT DEFAULT '',
                lat REAL,
                lon REAL,
                matched_ma_diem_do TEXT DEFAULT '',
                updated_at TEXT DEFAULT ''
            )
            """
        )
        for srec in all_subs_records.values():
            conn.execute(
                """
                INSERT INTO ttht_all_substations (
                    ttht_ma_tram, ttht_ten_tram, tram_type, xuattuyen, so_cot,
                    lat, lon, matched_ma_diem_do, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(ttht_ma_tram) DO UPDATE SET
                    ttht_ten_tram=excluded.ttht_ten_tram,
                    tram_type=excluded.tram_type,
                    xuattuyen=excluded.xuattuyen,
                    so_cot=excluded.so_cot,
                    lat=excluded.lat,
                    lon=excluded.lon,
                    matched_ma_diem_do=CASE
                        WHEN excluded.matched_ma_diem_do!='' THEN excluded.matched_ma_diem_do
                        ELSE ttht_all_substations.matched_ma_diem_do
                    END,
                    updated_at=excluded.updated_at
                """,
                srec,
            )

        try:
            from app.services.lv_transfer import reconcile_tba_gis_from_04kv
            reconcile_tba_gis_from_04kv(conn)
        except Exception:
            pass
        _set_setting(conn, "ttht_last_sync", now)
        log_audit(
            "TTHT_GRID_SYNC",
            madviqly,
            {
                "feeders": len(feeder_codes),
                "lines": len(dz_list),
                "poles_scanned": total_poles_scanned,
                "tba_poles": total_tba_poles,
                "matched_stations": len(gis_records),
            },
            conn=conn,
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    from app.services.capacity_planner import _CAP_MEM_CACHE
    from app.services.mba_lifecycle import invalidate_lifecycle_cache

    _CAP_MEM_CACHE.clear()
    invalidate_lifecycle_cache()

    return {
        "success": True,
        "feeders": len(feeder_codes),
        "lines": len(dz_list),
        "poles_scanned": total_poles_scanned,
        "tba_poles": total_tba_poles,
        "matched_stations": len(gis_records),
        "all_substations": len(all_subs_records),
        "synced_at": now,
    }


def bind_ttht_station_mapping(ttht_ma_tram: str, ma_diem_do: str, note: str = "", source: str = "manual") -> Dict[str, Any]:
    """Permanently bind a TTHT GIS substation (MA_TRAM) to a Doxa2/Master ma_diem_do."""
    t_code = (ttht_ma_tram or "").strip()
    m_code = (ma_diem_do or "").strip()
    src = (source or "manual").strip() or "manual"
    if not t_code or not m_code:
        raise ValueError("Thiếu mã TTHT hoặc mã điểm đo Doxa2")
    now = datetime.now().isoformat(timespec="seconds")
    conn = get_conn()
    try:
        sub = conn.execute("SELECT * FROM ttht_all_substations WHERE ttht_ma_tram=?", (t_code,)).fetchone()
        conn.execute(
            """
            INSERT INTO ttht_station_mapping (ttht_ma_tram, ma_diem_do, source, note, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(ttht_ma_tram) DO UPDATE SET
                ma_diem_do=excluded.ma_diem_do, source=excluded.source, note=excluded.note, updated_at=excluded.updated_at
            """,
            (t_code, m_code, src, note, now),
        )
        if sub:
            conn.execute(
                "UPDATE ttht_all_substations SET matched_ma_diem_do=?, updated_at=? WHERE ttht_ma_tram=?",
                (m_code, now, t_code),
            )
            conn.execute(
                """
                INSERT INTO ttht_tba_gis (ma_diem_do, ttht_ma_tram, ttht_ten_tram, tram_type, xuattuyen, so_cot, lat, lon, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(ma_diem_do) DO UPDATE SET
                    ttht_ma_tram=excluded.ttht_ma_tram, ttht_ten_tram=excluded.ttht_ten_tram,
                    tram_type=excluded.tram_type, xuattuyen=excluded.xuattuyen,
                    so_cot=excluded.so_cot, lat=excluded.lat, lon=excluded.lon, updated_at=excluded.updated_at
                """,
                (m_code, t_code, sub["ttht_ten_tram"], sub["tram_type"], sub["xuattuyen"], sub["so_cot"], sub["lat"], sub["lon"], now),
            )
        try:
            from app.services.lv_repair_engine import refresh_lv_diagnostic_index
            refresh_lv_diagnostic_index(conn, m_code, commit=False)
        except Exception:
            pass
        conn.commit()
    finally:
        conn.close()
    try:
        from app.db.firebase_sync import fb_put_json, fb_put_record
        fb_put_record("ttht_station_mapping", t_code, {
            "ttht_ma_tram": t_code,
            "ma_diem_do": m_code,
            "source": src,
            "note": note,
            "updated_at": now,
        })
        fb_put_json("ops_state/_meta/rev", {"rev": now, "last_code": m_code})
    except Exception:
        pass
    return {"success": True, "ttht_ma_tram": t_code, "ma_diem_do": m_code, "source": src}


def auto_match_spublic_substations(madviqly: str = "PC08EE", use_khang: bool = True) -> Dict[str, Any]:
    """Auto-match remaining unmatched SPUBLIC TTHT substations using upgraded normalization,
    auto_new master aliases, and (when TTHT cookie is present) cross-matching MA_KHANG."""
    conn = get_conn()
    try:
        cookie = _get_setting(conn, "ttht_cookie") if use_khang else ""
        master_rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT * FROM master_tba
                WHERE status IN ('active', 'auto_new')
                  AND COALESCE(ma_diem_do, '') != ''
                ORDER BY CASE WHEN status='active' THEN 0 ELSE 1 END
                """
            ).fetchall()
            if "chuyên" not in (dict(r).get("doi_tuong") or "").lower()
            and "khách hàng" not in (dict(r).get("doi_tuong") or "").lower()
        ]
        lookup = _build_master_lookup(master_rows)
        hard_map = {
            r["ttht_ma_tram"]: r["ma_diem_do"]
            for r in conn.execute("SELECT ttht_ma_tram, ma_diem_do FROM ttht_station_mapping").fetchall()
            if r["ttht_ma_tram"] and r["ma_diem_do"]
        }
        unmatched = [
            dict(r)
            for r in conn.execute(
                """
                SELECT ttht_ma_tram, ttht_ten_tram, xuattuyen, so_cot, tram_type
                FROM ttht_all_substations
                WHERE COALESCE(matched_ma_diem_do, '') = ''
                  AND UPPER(COALESCE(tram_type, 'SPUBLIC')) = 'SPUBLIC'
                """
            ).fetchall()
        ]
        khang_to_tram: Dict[str, str] = {}
        try:
            for r in conn.execute("SELECT ma_khang, ma_diem_do FROM lv_customer_loads WHERE COALESCE(ma_khang,'')!='' AND COALESCE(ma_diem_do,'')!=''").fetchall():
                khang_to_tram[r["ma_khang"].strip()] = r["ma_diem_do"].strip()
        except Exception:
            pass
    finally:
        conn.close()

    matched_by_name: List[Dict[str, str]] = []
    matched_by_khang: List[Dict[str, str]] = []
    still_unmatched: List[str] = []

    for sub in unmatched:
        t_code = sub["ttht_ma_tram"]
        fake_pole = {
            "MA_TRAM": t_code,
            "TEN_TRAM": sub.get("ttht_ten_tram") or "",
            "SO_COT": sub.get("so_cot") or "",
        }
        m_code = _match_pole_to_master(fake_pole, lookup, hard_map=hard_map)
        if m_code:
            bind_ttht_station_mapping(t_code, m_code, note="auto_norm", source="auto_norm")
            matched_by_name.append({"ttht_ma_tram": t_code, "ma_diem_do": m_code, "ten": sub.get("ttht_ten_tram") or ""})
            continue

        if cookie and khang_to_tram:
            try:
                c_raw = _ttht_get_json(
                    f"/api/HATHE_getDSThongtinkhachhang_byTram/{urllib.parse.quote(madviqly)}/{urllib.parse.quote(t_code)}",
                    cookie,
                )
                custs = c_raw if isinstance(c_raw, list) else (c_raw.get("result") or [])
                votes: Dict[str, int] = {}
                for cu in custs:
                    mk = (cu.get("MA_KHANG") or "").strip()
                    if mk and mk in khang_to_tram:
                        mc = khang_to_tram[mk]
                        votes[mc] = votes.get(mc, 0) + 1
                if votes:
                    best_mc, best_cnt = max(votes.items(), key=lambda x: x[1])
                    if best_cnt >= 2:
                        bind_ttht_station_mapping(t_code, best_mc, note=f"auto_khang:{best_cnt}", source="auto_khang")
                        matched_by_khang.append({"ttht_ma_tram": t_code, "ma_diem_do": best_mc, "votes": str(best_cnt)})
                        continue
            except Exception:
                pass
        still_unmatched.append(t_code)

    return {
        "checked_spublic": len(unmatched),
        "matched_by_name": matched_by_name,
        "matched_by_khang": matched_by_khang,
        "remaining_unmatched": still_unmatched,
    }


def _cdp_get_cookies(ws_url: str, target_urls: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """Minimal RFC 6455 WebSocket client over localhost CDP to call Network.getAllCookies."""
    import hashlib
    import os
    import socket
    import struct

    parsed = urllib.parse.urlparse(ws_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 9222
    path = parsed.path + (f"?{parsed.query}" if parsed.query else "")
    key = base64.b64encode(os.urandom(16)).decode("ascii")

    sock = socket.create_connection((host, port), timeout=10)
    try:
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        sock.sendall(req.encode("ascii"))
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                raise RuntimeError("CDP WebSocket handshake closed")
            buf += chunk

        payload_dict = {
            "id": 1,
            "method": "Network.getCookies",
            "params": {"urls": target_urls or [TTHT_BASE_URL]},
        }
        msg = json.dumps(payload_dict).encode("utf-8")
        mask = os.urandom(4)
        header = bytearray([0x81])
        n = len(msg)
        if n <= 125:
            header.append(0x80 | n)
        elif n <= 65535:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", n))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", n))
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(msg))
        sock.sendall(bytes(header) + masked)

        def _recv_exact(cnt: int) -> bytes:
            out = bytearray()
            while len(out) < cnt:
                c = sock.recv(cnt - len(out))
                if not c:
                    raise RuntimeError("CDP WebSocket closed")
                out.extend(c)
            return bytes(out)

        for _ in range(20):
            b1, b2 = _recv_exact(2)
            opcode = b1 & 0x0F
            plen = b2 & 0x7F
            if plen == 126:
                plen = struct.unpack("!H", _recv_exact(2))[0]
            elif plen == 127:
                plen = struct.unpack("!Q", _recv_exact(8))[0]
            if b2 & 0x80:
                _ = _recv_exact(4)
            data = _recv_exact(plen)
            if opcode == 0x8:
                break
            if opcode == 0x1:
                resp_obj = json.loads(data.decode("utf-8", errors="ignore"))
                if resp_obj.get("id") == 1:
                    return (resp_obj.get("result") or {}).get("cookies") or []
        return []
    finally:
        try:
            sock.close()
        except Exception:
            pass


def interactive_ttht_login(timeout_sec: int = 180) -> Dict[str, Any]:
    """Open a persistent local Edge/Chrome window for TTHT SSO+2FA and auto-capture cookies."""
    import os
    import socket
    import subprocess
    import time
    from app.core.config import settings

    browser_candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]
    browser_exe = next((p for p in browser_candidates if os.path.exists(p)), None)
    if not browser_exe:
        raise RuntimeError("Không tìm thấy Google Chrome hoặc Microsoft Edge trên máy.")

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        cdp_port = s.getsockname()[1]

    profile_dir = settings.DATA_DIR / "ttht_browser_profile"
    profile_dir.mkdir(parents=True, exist_ok=True)
    for lock_name in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
        try:
            (profile_dir / lock_name).unlink(missing_ok=True)
        except Exception:
            pass

    # Kill any leftover invisible ttht_browser_profile Chrome processes from earlier runs
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process -Filter \"CommandLine LIKE '%ttht_browser_profile%'\" | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        pass

    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 1  # SW_SHOWNORMAL (critical when launched from hidden background agent)

    proc = subprocess.Popen(
        [
            browser_exe,
            f"--app={TTHT_BASE_URL}/",
            "--window-size=1080,780",
            "--window-position=120,60",
            f"--remote-debugging-port={cdp_port}",
            f"--user-data-dir={profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
        ],
        startupinfo=si,
        creationflags=0x00000008,  # DETACHED_PROCESS so GUI window appears normally
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    def _bring_browser_to_front() -> None:
        try:
            import ctypes
            user32 = ctypes.windll.user32
            EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
            pid_c = ctypes.c_ulong()

            def _cb(hwnd, _lparam):
                if not user32.IsWindowVisible(hwnd):
                    return True
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_c))
                buf = ctypes.create_unicode_buffer(256)
                user32.GetWindowTextW(hwnd, buf, 256)
                title_l = (buf.value or "").lower()
                if pid_c.value == proc.pid or "ttht" in title_l or "sso" in title_l or "cpc.vn" in title_l:
                    user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                    # Topmost toggle forces window above background restrictions
                    user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002)
                    user32.SetWindowPos(hwnd, -2, 0, 0, 0, 0, 0x0001 | 0x0002)
                    user32.SetForegroundWindow(hwnd)
                return True

            user32.EnumWindows(EnumWindowsProc(_cb), 0)
        except Exception:
            pass

    brought_front = False
    deadline = time.time() + max(30, int(timeout_sec))
    try:
        while time.time() < deadline:
            time.sleep(0.8)
            if not brought_front:
                _bring_browser_to_front()
                brought_front = True
            pages = None
            try:
                raw = urllib.request.urlopen(f"http://127.0.0.1:{cdp_port}/json", timeout=2).read().decode("utf-8", errors="ignore")
                pages = json.loads(raw)
            except Exception:
                pages = None
            if proc.poll() is not None and pages is None:
                raise TthtAuthError("Cửa sổ đăng nhập TTHT đã bị đóng trước khi hoàn tất.")
            if not pages:
                continue
            target_ws = None
            for pg in pages:
                u = (pg.get("url") or "").lower()
                if u.startswith(TTHT_BASE_URL) and "sso" not in u and "login" not in u:
                    target_ws = pg.get("webSocketDebuggerUrl")
                    break
            if not target_ws:
                continue
            cookies = _cdp_get_cookies(target_ws, [TTHT_BASE_URL])
            cookie_pairs = [
                f"{c['name']}={c['value']}"
                for c in cookies
                if c.get("name") and c.get("value") is not None
            ]
            cookie_str = "; ".join(cookie_pairs)
            if "ttht_keycookies=" in cookie_str and not _decode_ttht_user(cookie_str).get("expired"):
                res = save_ttht_cookie(cookie_str)
                return res
        raise TthtAuthError("Hết thời gian chờ đăng nhập TTHT (180s). Vui lòng thử lại.")
    finally:
        try:
            proc.terminate()
        except Exception:
            pass

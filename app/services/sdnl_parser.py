"""Parser for EVN Tuy An Single-Line Diagram (SĐNL) PDFs with VNI-to-Unicode decoding."""

import os
import re
import unicodedata
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    import fitz
except ImportError:  # Lightweight cloud/Vercel runtime without PyMuPDF
    fitz = None

DEFAULT_SDNL_DIR = Path(__file__).resolve().parents[3] / "Sơ đồ nguyên lý PDF"

# VNI-Windows (VNI-Times) multi-character diacritic sequences -> Unicode
# Ordered longest-first or handled via base+diacritic scan so "Hoøa", "Ñöùc", "Quaûng" decode cleanly.
_VNI_BASE_MAP = {
    "a": {"ù": "á", "ø": "à", "û": "ả", "õ": "ã", "ï": "ạ"},
    "A": {"Ù": "Á", "Ø": "À", "Û": "Ả", "Õ": "Ã", "Ï": "Ạ"},
    "e": {"ù": "é", "ø": "è", "û": "ẻ", "õ": "ẽ", "ï": "ẹ"},
    "E": {"Ù": "É", "Ø": "È", "Û": "Ẻ", "Õ": "Ẽ", "Ï": "Ẹ"},
    "i": {"í": "í", "ì": "ì", "æ": "ỉ", "ó": "ĩ", "ò": "ị"},
    "I": {"Í": "Í", "Ì": "Ì", "Æ": "Ỉ", "Ó": "Ĩ", "Ò": "Ị"},
    "o": {"ù": "ó", "ø": "ò", "û": "ỏ", "õ": "õ", "ï": "ọ"},
    "O": {"Ù": "Ó", "Ø": "Ò", "Û": "Ỏ", "Õ": "Õ", "Ï": "Ọ"},
    "u": {"ù": "ú", "ø": "ù", "û": "ủ", "õ": "ũ", "ï": "ụ"},
    "U": {"Ù": "Ú", "Ø": "Ù", "Û": "Ủ", "Õ": "Ũ", "Ï": "Ụ"},
    "y": {"ù": "ý", "ø": "ỳ", "û": "ỷ", "õ": "ỹ", "ï": "ỵ"},
    "Y": {"Ù": "Ý", "Ø": "Ỳ", "Û": "Ỷ", "Õ": "Ỹ", "Ï": "Ỵ"},
    "ê": {"ù": "ế", "ø": "ề", "û": "ể", "õ": "ễ", "ï": "ệ"},
    "Ê": {"Ù": "Ế", "Ø": "Ề", "Û": "Ể", "Õ": "Ễ", "Ï": "Ệ"},
    "ô": {"ù": "ố", "ø": "ồ", "û": "ổ", "õ": "ỗ", "ï": "ộ"},
    "Ô": {"Ù": "Ố", "Ø": "Ồ", "Û": "Ổ", "Õ": "Ỗ", "Ï": "Ộ"},
    "ơ": {"ù": "ớ", "ø": "ờ", "û": "ở", "õ": "ỡ", "ï": "ợ"},
    "Ơ": {"Ù": "Ớ", "Ø": "Ờ", "Û": "Ở", "Õ": "Ỡ", "Ï": "Ợ"},
    "ư": {"ù": "ứ", "ø": "ừ", "û": "ử", "õ": "ữ", "ï": "ự"},
    "Ư": {"Ù": "Ứ", "Ø": "Ừ", "Û": "Ử", "Õ": "Ữ", "Ï": "Ự"},
}

_VNI_PRE_MAP = {
    # Single-char VNI glyphs
    "ñ": "đ", "Ñ": "Đ",
    "ô": "ô", "Ô": "Ô",
    "ê": "ê", "Ê": "Ê",
    "í": "í", "ì": "ì", "Í": "Í", "Ì": "Ì",
    # Compound VNI glyphs (base + circumflex/horn/breve + tone)
    "aê": "ă", "aé": "ắ", "aè": "ằ", "aú": "ấ", "aø": "ầ", "aû": "ẩ", "aõ": "ẫ", "aï": "ậ",
    "aâ": "â", "aá": "ấ", "aà": "ầ", "aå": "ẩ", "aã": "ẫ", "aä": "ậ",
    "aì": "ằ", "aí": "ắ", "aó": "ẵ", "aò": "ặ", "aæ": "ẳ",
    "AÊ": "Ă", "AÉ": "Ắ", "AÈ": "Ằ", "AÂ": "Â", "AÁ": "Ấ", "AÀ": "Ầ", "AÅ": "Ẩ", "AÃ": "Ẫ", "AÄ": "Ậ",
    "AÌ": "Ằ", "AÍ": "Ắ", "AÓ": "Ẵ", "AÒ": "Ặ", "AÆ": "Ẳ",
    "eâ": "ê", "eá": "ế", "eà": "ề", "eå": "ể", "eã": "ễ", "eä": "ệ",
    "EÂ": "Ê", "EÁ": "Ế", "EÀ": "Ề", "EÅ": "Ể", "EÃ": "Ễ", "EÄ": "Ệ",
    "oâ": "ô", "oá": "ố", "oà": "ồ", "oå": "ổ", "oã": "ỗ", "oä": "ộ",
    "OÂ": "Ô", "OÁ": "Ố", "OÀ": "Ồ", "OÅ": "Ổ", "OÃ": "Ỗ", "OÄ": "Ộ",
    "ôù": "ớ", "ôø": "ờ", "ôû": "ở", "ôõ": "ỡ", "ôï": "ợ",
    "ÔÙ": "Ớ", "ÔØ": "Ờ", "ÔÛ": "Ở", "ÔÕ": "Ỡ", "ÔÏ": "Ợ",
    "ö": "ư", "öù": "ứ", "öø": "ừ", "öû": "ử", "öõ": "ữ", "öï": "ự",
    "Ö": "Ư", "ÖÙ": "Ứ", "ÖØ": "Ừ", "ÖÛ": "Ử", "ÖÕ": "Ữ", "ÖÏ": "Ự",
}

_VNI_DIRECT = {
    "ñ": "đ", "Ñ": "Đ",
    "ô": "ơ", "Ô": "Ơ",
    "ö": "ư", "Ö": "Ư",
    "í": "í", "ì": "ì", "Í": "Í", "Ì": "Ì",
    "æ": "ỉ", "Æ": "Ỉ", "ó": "ĩ", "Ó": "Ĩ", "ò": "ị", "Ò": "Ị",
}

_VALID_SDM = {
    15.0, 25.0, 30.0, 31.5, 37.5, 50.0, 75.0, 100.0, 125.0, 160.0, 180.0,
    200.0, 250.0, 315.0, 320.0, 400.0, 500.0, 560.0, 630.0, 750.0, 800.0, 1000.0, 1250.0, 1600.0,
}


def vni_to_unicode(text: str) -> str:
    """Decode VNI-Windows strings (commonly exported from AutoCAD/PDF) into Unicode Vietnamese."""
    if not text:
        return ""
    # Fast two-char & single-char VNI replacements
    out: List[str] = []
    i = 0
    n = len(text)
    two_char = {
        "aê": "ă", "aé": "ắ", "aè": "ằ", "aæ": "ẳ", "aó": "ẵ", "aò": "ặ",
        "aâ": "â", "aá": "ấ", "aà": "ầ", "aå": "ẩ", "aã": "ẫ", "aä": "ậ",
        "AÊ": "Ă", "AÉ": "Ắ", "AÈ": "Ằ", "AÆ": "Ẳ", "AÓ": "Ẵ", "AÒ": "Ặ",
        "AÂ": "Â", "AÁ": "Ấ", "AÀ": "Ầ", "AÅ": "Ẩ", "AÃ": "Ẫ", "AÄ": "Ậ",
        "eâ": "ê", "eá": "ế", "eà": "ề", "eå": "ể", "eã": "ễ", "eä": "ệ",
        "EÂ": "Ê", "EÁ": "Ế", "EÀ": "Ề", "EÅ": "Ể", "EÃ": "Ễ", "EÄ": "Ệ",
        "oâ": "ô", "oá": "ố", "oà": "ồ", "oå": "ổ", "oã": "ỗ", "oä": "ộ",
        "OÂ": "Ô", "OÁ": "Ố", "OÀ": "Ồ", "OÅ": "Ổ", "OÃ": "Ỗ", "OÄ": "Ộ",
        "ôù": "ớ", "ôø": "ờ", "ôû": "ở", "ôõ": "ỡ", "ôï": "ợ",
        "ÔÙ": "Ớ", "ÔØ": "Ờ", "ÔÛ": "Ở", "ÔÕ": "Ỡ", "ÔÏ": "Ợ",
        "öù": "ứ", "öø": "ừ", "öû": "ử", "öõ": "ữ", "öï": "ự",
        "ÖÙ": "Ứ", "ÖØ": "Ừ", "ÖÛ": "Ử", "ÖÕ": "Ữ", "ÖÏ": "Ự",
        "aù": "á", "aø": "à", "aû": "ả", "aõ": "ã", "aï": "ạ",
        "AÙ": "Á", "AØ": "À", "AÛ": "Ả", "AÕ": "Ã", "AÏ": "Ạ",
        "eù": "é", "eø": "è", "eû": "ẻ", "eõ": "ẽ", "eï": "ẹ",
        "EÙ": "É", "EØ": "È", "EÛ": "Ẻ", "EÕ": "Ẽ", "EÏ": "Ẹ",
        "où": "ó", "oø": "ò", "oû": "ỏ", "oõ": "õ", "oï": "ọ",
        "OÙ": "Ó", "OØ": "Ò", "OÛ": "Ỏ", "OÕ": "Õ", "OÏ": "Ọ",
        "uù": "ú", "uø": "ù", "uû": "ủ", "uõ": "ũ", "uï": "ụ",
        "UÙ": "Ú", "UØ": "Ù", "UÛ": "Ủ", "UÕ": "Ũ", "UÏ": "Ụ",
        "yù": "ý", "yø": "ỳ", "yû": "ỷ", "yõ": "ỹ", "yï": "ỵ",
        "YÙ": "Ý", "YØ": "Ỳ", "YÛ": "Ỷ", "YÕ": "Ỹ", "YÏ": "Ỵ",
    }
    while i < n:
        if i + 1 < n and text[i : i + 2] in two_char:
            out.append(two_char[text[i : i + 2]])
            i += 2
        elif text[i] in _VNI_DIRECT:
            out.append(_VNI_DIRECT[text[i]])
            i += 1
        else:
            out.append(text[i])
            i += 1
    return unicodedata.normalize("NFC", "".join(out))


def normalize_vn(text: str) -> str:
    """Lowercase, strip accents and punctuation for fuzzy station name comparison."""
    s = unicodedata.normalize("NFD", (text or "").lower().replace("đ", "d"))
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    s = re.sub(r"\b(e|t)\.?\d{2,4}[a-z]?\b", " ", s)
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    return s


def _parse_sdm_token(line: str) -> Optional[float]:
    s = line.strip().upper().replace(",", ".")
    m_mul = re.match(r"^(\d)\s*[X*]\s*(\d+(?:\.\d+)?)$", s)
    if m_mul:
        n_units, unit_cap = int(m_mul.group(1)), float(m_mul.group(2))
        if unit_cap in _VALID_SDM and 1 <= n_units <= 4:
            return round(n_units * unit_cap, 1)
        return None
    if re.match(r"^\d+(?:\.\d+)?$", s):
        val = float(s)
        return val if val in _VALID_SDM else None
    return None


def _is_noise_line(line: str) -> bool:
    s = line.strip()
    if not s or len(s) <= 1:
        return True
    if re.match(r"^[\d/.,\-A-Za-z]+$", s) and ("/" in s or re.match(r"^\d+[A-Z]?$", s)):
        return True
    if re.match(r"^(AS|AC|ACSR|XLPE|AIWB|CU|AL|ABC|Cáp|MC|FCO|LBS|DCL|MOF|CS|TD|TU|TI|DTĐ|PĐ|R\d|ÑD|ĐD|CS\d)", s, re.I):
        return True
    if any(k in s.upper() for k in ("SƠ ĐỒ NGUYÊN LÝ", "ĐIỆN LỰC TUY AN", "NGƯỜI VẼ", "KIỂM TRA", "NGÀY CẬP NHẬT", "TỜ SỐ")):
        return True
    return False


def parse_sdnl_pdfs(pdf_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Parse all feeder single-line diagram PDFs and return indexed catalog by T.xxx and normalized name."""
    folder = Path(pdf_dir) if pdf_dir else DEFAULT_SDNL_DIR
    if fitz is None or not folder.exists():
        return {"by_t": {}, "items": [], "files": 0}

    by_t: Dict[str, Dict[str, Any]] = {}
    items: List[Dict[str, Any]] = []
    files = sorted(f for f in os.listdir(folder) if f.lower().endswith(".pdf"))

    for fn in files:
        xt = re.sub(r"^(\d{3})([A-Z]+)\.pdf$", r"\1/\2", fn, flags=re.I)
        doc = fitz.open(folder / fn)
        for p_idx in range(len(doc)):
            raw_txt = doc[p_idx].get_text("text")
            # Skip legend page
            if "KYÙ HIEÄU" in raw_txt or "KÝ HIỆU TRONG SƠ ĐỒ" in raw_txt or "TEN_TBA" in raw_txt:
                continue
            lines = [ln.strip() for ln in raw_txt.splitlines() if ln.strip()]
            for i, ln in enumerate(lines):
                m_t = re.match(r"^(T\.\d{2,4}[A-Z]?)$", ln, re.I)
                if not m_t:
                    continue
                t_code = m_t.group(1).upper()
                sdm: Optional[float] = None
                ten_sdnl = ""
                for j in range(i + 1, min(len(lines), i + 6)):
                    cand = lines[j]
                    if re.match(r"^T\.\d{2,4}[A-Z]?$", cand, re.I):
                        break
                    if sdm is None:
                        val = _parse_sdm_token(cand)
                        if val is not None:
                            sdm = val
                            continue
                    decoded = vni_to_unicode(cand)
                    if not ten_sdnl and not _is_noise_line(decoded) and any(ch.isalpha() for ch in decoded):
                        ten_sdnl = decoded
                        if sdm is not None:
                            break
                norm_n = normalize_vn(ten_sdnl)
                stripped_n = _strip_generic_org(norm_n)
                rec = {
                    "t_code": t_code,
                    "xt": xt,
                    "sdm": sdm,
                    "ten": ten_sdnl,
                    "norm_name": norm_n,
                    "stripped": stripped_n,
                    "trail": _trailing_num(stripped_n),
                    "words": [w for w in stripped_n.split() if len(w) >= 2],
                    "source_file": fn,
                    "page": p_idx + 1,
                }
                if t_code not in by_t or (rec["sdm"] and not by_t[t_code].get("sdm")):
                    by_t[t_code] = rec
                items.append(rec)

    by_t_list: Dict[str, List[Dict[str, Any]]] = {}
    by_word: Dict[str, List[Dict[str, Any]]] = {}
    for rec in items:
        by_t_list.setdefault(rec["t_code"], []).append(rec)
        for w in rec["words"]:
            by_word.setdefault(w, []).append(rec)

    return {"by_t": by_t, "by_t_list": by_t_list, "by_word": by_word, "items": items, "files": len(files)}


@lru_cache(maxsize=1)
def get_cached_sdnl_catalog() -> Dict[str, Any]:
    """Cached parse of all SĐNL PDFs so API listing remains fast."""
    return parse_sdnl_pdfs()


def _strip_generic_org(norm_s: str) -> str:
    return re.sub(r"\b(cong ty|tnhh|co phan|cp|tram|tba|doanh nghiep|dn|mtv)\b", " ", norm_s).strip()


def _trailing_num(norm_s: str) -> str:
    m = re.search(r"\b(\d+[a-z]?)$", norm_s.strip())
    return m.group(1) if m else ""


def _sim_pre(sa: str, ta: str, na: str, item: Dict[str, Any]) -> float:
    nb = item["norm_name"]
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    sb = item["stripped"]
    if not sa or not sb or len(sa) < 3 or len(sb) < 3:
        return 0.0
    if ta != item["trail"]:
        return 0.0
    return SequenceMatcher(None, sa, sb).ratio()


def match_sdnl_for_row(
    master_row: Dict[str, Any],
    evn_clean_name: str,
    evn_ma_phu: str,
    sdnl_items: List[Dict[str, Any]],
    sdnl_cat: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """
    Fast indexed O(1) + inverted-word match to SĐNL PDF without O(N*M) SequenceMatcher scans.
    """
    if not sdnl_items:
        return None
    m_mp = (master_row.get("ma_phu") or "").strip().upper()
    e_mp = (evn_ma_phu or "").strip().upper()
    m_ten = (master_row.get("ten_tba") or "").strip()
    m_xt = (master_row.get("xt") or "").strip().upper()

    nm = normalize_vn(m_ten) if m_ten else ""
    sm = _strip_generic_org(nm) if nm else ""
    tm = _trailing_num(sm) if sm else ""
    ne = normalize_vn(evn_clean_name) if evn_clean_name else ""
    se = _strip_generic_org(ne) if ne else ""
    te = _trailing_num(se) if se else ""

    cat = sdnl_cat or get_cached_sdnl_catalog()
    by_t_list = cat.get("by_t_list") or {}
    by_word = cat.get("by_word") or {}

    # 1. Fast O(1) lookup by T.xxx code first
    t_cands: List[Dict[str, Any]] = []
    if m_mp and m_mp in by_t_list:
        t_cands.extend(by_t_list[m_mp])
    if e_mp and e_mp != m_mp and e_mp in by_t_list:
        t_cands.extend(by_t_list[e_mp])

    best: Optional[Dict[str, Any]] = None
    best_score = 0.0
    for item in t_cands:
        sim = max(_sim_pre(sm, tm, nm, item), _sim_pre(se, te, ne, item))
        if (m_ten or evn_clean_name) and sim < 0.42:
            continue
        xt_match = bool(m_xt and item["xt"].upper() == m_xt)
        score = 0.65 + 0.30 * sim + (0.05 if xt_match else 0.0)
        if score > best_score:
            best_score = score
            best = {**item, "match_score": round(score, 2), "name_sim": round(sim, 2)}
    if best is not None:
        return best

    # 2. Inverted word index lookup (only items sharing >= 1 word with name)
    words = {w for w in (sm.split() + se.split()) if len(w) >= 2}
    seen_ids = set()
    for w in words:
        for item in by_word.get(w, ()):
            iid = id(item)
            if iid in seen_ids:
                continue
            seen_ids.add(iid)
            sim = max(_sim_pre(sm, tm, nm, item), _sim_pre(se, te, ne, item))
            if sim < 0.92:
                continue
            xt_match = bool(m_xt and item["xt"].upper() == m_xt)
            score = 0.85 * sim + (0.10 if xt_match else 0.0)
            if score > best_score:
                best_score = score
                best = {**item, "match_score": round(score, 2), "name_sim": round(sim, 2)}
    return best

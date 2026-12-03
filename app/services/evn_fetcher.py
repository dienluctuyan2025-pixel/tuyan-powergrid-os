import gzip
import http.client
import json
import random
import ssl
import threading
import time
import urllib.error
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional

from app.core.config import settings
from app.services.evn_auth import evn_auth


class EvnFetcherService:
    """Polite parallel EVN API fetcher with keep-alive cleanup, 429/5xx backoff, and single-flight 401 re-auth."""

    def __init__(self) -> None:
        self._ssl_ctx = ssl.create_default_context()
        self._local = threading.local()
        self._conns_lock = threading.Lock()
        self._tracked_conns: List[http.client.HTTPConnection] = []
        parsed = urllib.parse.urlsplit(settings.EVN_API_BASE)
        self._scheme = parsed.scheme or "https"
        self._host = parsed.hostname or "doxa2-api.cpc.vn"
        self._port = parsed.port or (443 if self._scheme == "https" else 80)

    def _get_conn(self, timeout: int = 30) -> http.client.HTTPConnection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            if self._scheme == "https":
                conn = http.client.HTTPSConnection(self._host, self._port, timeout=timeout, context=self._ssl_ctx)
            else:
                conn = http.client.HTTPConnection(self._host, self._port, timeout=timeout)
            self._local.conn = conn
            with self._conns_lock:
                self._tracked_conns.append(conn)
        else:
            conn.timeout = timeout
        return conn

    def _reset_conn(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
            self._local.conn = None

    def close_all_conns(self) -> None:
        """Close all tracked keep-alive sockets after a batch sync finishes to prevent FD leaks."""
        with self._conns_lock:
            conns = list(self._tracked_conns)
            self._tracked_conns.clear()
        for c in conns:
            try:
                c.close()
            except Exception:
                pass
        self._local.conn = None

    def _build_headers(self, token: str) -> Dict[str, str]:
        return {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Accept-Encoding": "gzip, deflate",
            "Authorization": f"Bearer {token}",
            "Origin": settings.EVN_ORIGIN,
            "Referer": settings.EVN_REFERER,
            "Connection": "keep-alive",
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            ),
        }

    def get_json(self, path_and_query: str, timeout: int = 30) -> Any:
        """Execute GET with single-flight 401 refresh and exponential backoff on 429/5xx/network errors."""
        last_err: Optional[Exception] = None
        failed_tok: Optional[str] = None
        for attempt in range(4):
            token = evn_auth.get_token(failed_token=failed_tok)
            try:
                conn = self._get_conn(timeout=timeout)
                conn.request("GET", path_and_query, headers=self._build_headers(token))
                resp = conn.getresponse()
                body = resp.read()
                status = resp.status
                enc = (resp.getheader("Content-Encoding") or "").lower()
                if status == 401:
                    failed_tok = token
                    self._reset_conn()
                    time.sleep(0.3 + random.uniform(0.05, 0.3))
                    continue
                if status == 429 or status >= 500:
                    last_err = RuntimeError(f"HTTP {status}")
                    self._reset_conn()
                    time.sleep(min(6.0, 0.8 * (2 ** attempt) + random.uniform(0.1, 0.5)))
                    continue
                if status >= 400:
                    raise urllib.error.HTTPError(
                        f"{settings.EVN_API_BASE}{path_and_query}", status, resp.reason, resp.headers, None
                    )
                if "gzip" in enc:
                    body = gzip.decompress(body)
                raw = body.decode("utf-8", errors="ignore")
                return json.loads(raw) if raw else []
            except urllib.error.HTTPError:
                raise
            except Exception as e:
                last_err = e
                self._reset_conn()
                time.sleep(min(5.0, 0.5 * (attempt + 1) + random.uniform(0.05, 0.3)))
        raise RuntimeError(f"EVN API failed after retries ({path_and_query}): {last_err}")

    def fetch_catalog(self, app_name: str = "DSPM") -> List[Dict[str, Any]]:
        """Fetch live measurement point catalog from EVN (/api/danhmuc/diemdo)."""
        ma_dv = settings.EVN_MA_DON_VI
        ts = int(time.time() * 1000)
        q = f"/api/danhmuc/diemdo?AppName={urllib.parse.quote(app_name)}&maDonViData={ma_dv}&MaDonVi={ma_dv}&_={ts}"
        data = self.get_json(q, timeout=60 if app_name.upper() == "RFSPIDER" else 30)
        return data if isinstance(data, list) else []

    def fetch_parallel(
        self,
        items: List[str],
        url_builder: Callable[[str], str],
        max_workers: int = 8,
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
        failures_out: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        """Fetch multiple measurement points concurrently reusing per-thread keep-alive TLS sockets."""
        results: Dict[str, Any] = {}
        total = len(items)
        done = 0

        def worker(code: str) -> tuple[str, Any]:
            time.sleep(0.005 + random.uniform(0.005, 0.02))
            data = self.get_json(url_builder(code), timeout=30)
            return code, data

        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {pool.submit(worker, code): code for code in items}
            for fut in as_completed(futures):
                code = futures[fut]
                done += 1
                try:
                    k, val = fut.result()
                    results[k] = val
                except Exception as exc:
                    results[code] = []
                    if failures_out is not None:
                        failures_out[code] = str(exc)[:300]
                if progress_cb and (done % 15 == 0 or done == total):
                    progress_cb(done, total, code)
        return results

    @staticmethod
    def format_evn_date(dt: datetime) -> str:
        return urllib.parse.quote(dt.strftime("%Y-%m-%d %H:%M"))

    def fetch_dspm_operating(
        self,
        codes: List[str],
        start_dt: datetime,
        end_dt: datetime,
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
        max_workers: int = 8,
        failures_out: Optional[Dict[str, str]] = None,
    ) -> Dict[str, List[Dict[str, Any]]]:
        tu = self.format_evn_date(start_dt)
        den = self.format_evn_date(end_dt)
        return self.fetch_parallel(
            codes,
            lambda c: f"/api/cso-tsvh/dspm-get-tsvh-thoigian?MA_DIEMDO={c}&TUNGAY={tu}&DENNGAY={den}&LOAI=A&_={int(time.time()*1000)}",
            max_workers=max_workers,
            progress_cb=progress_cb,
            failures_out=failures_out,
        )

    def fetch_dspm_a30(
        self,
        codes: List[str],
        start_dt: datetime,
        end_dt: datetime,
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
        max_workers: int = 8,
        failures_out: Optional[Dict[str, str]] = None,
    ) -> Dict[str, List[Dict[str, Any]]]:
        tu = self.format_evn_date(start_dt)
        den = self.format_evn_date(end_dt)
        return self.fetch_parallel(
            codes,
            lambda c: f"/api/cso-tsvh/dspm-get-loadprofile-a-bymadiemdo?MA_DIEMDO={c}&TUNGAY={tu}&DENNGAY={den}&_={int(time.time()*1000)}",
            max_workers=max_workers,
            progress_cb=progress_cb,
            failures_out=failures_out,
        )

    def fetch_spider_tsvh(
        self,
        codes: List[str],
        start_dt: datetime,
        end_dt: datetime,
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
        max_workers: int = 8,
        failures_out: Optional[Dict[str, str]] = None,
    ) -> Dict[str, List[Dict[str, Any]]]:
        end_plus = (end_dt + timedelta(days=1)).replace(hour=0, minute=0, second=0)
        end_enc = self.format_evn_date(end_plus)
        ma_dv = settings.EVN_MA_DON_VI
        raw = self.fetch_parallel(
            codes,
            lambda c: f"/api/cso-tsvh/get-spider-tsvh-detail?maDonViData={ma_dv}&MA_DIEMDO={c}&ENDDATE={end_enc}&_={int(time.time()*1000)}",
            max_workers=max_workers,
            progress_cb=progress_cb,
            failures_out=failures_out,
        )
        # Strict [start_dt, end_dt] bounds prevent midnight spillover creating 1-sample phantom days
        filtered: Dict[str, List[Dict[str, Any]]] = {}
        for code, rows in raw.items():
            if not isinstance(rows, list):
                filtered[code] = []
                continue
            kept = []
            for row in rows:
                ngay = self._parse_ngaygio(row.get("NGAYGIO") or row.get("TIME"))
                if ngay is not None and (start_dt <= ngay <= end_dt):
                    kept.append(row)
            filtered[code] = kept
        return filtered

    @staticmethod
    def _parse_ngaygio(val: Any) -> Optional[datetime]:
        if not val:
            return None
        s = str(val).strip()
        for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M"):
            try:
                return datetime.strptime(s[:19], fmt)
            except ValueError:
                continue
        return None


evn_fetcher = EvnFetcherService()

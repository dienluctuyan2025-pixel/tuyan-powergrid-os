import html
import http.cookiejar
import re
import ssl
import threading
import time
import urllib.parse
import urllib.request
from typing import Optional

from app.core.config import settings


class EvnAuthError(Exception):
    """Raised when EVN SSO authentication fails."""


class EvnAuthService:
    """Thread-safe Single-Flight IdentityServer4 OIDC + LDAP login for doxa2.cpc.vn."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._token: Optional[str] = None
        self._obtained_at: float = 0.0

    def get_token(self, force_refresh: bool = False, failed_token: Optional[str] = None) -> str:
        """Return a valid Bearer token using single-flight locking to prevent concurrent 401 login storms."""
        with self._lock:
            now = time.time()
            # If caller failed with an older token while another thread already refreshed it, reuse new token!
            if failed_token is not None:
                if self._token and self._token != failed_token and (now - self._obtained_at) < 1800:
                    return self._token
                return self._login_sso()

            if not force_refresh and self._token and (now - self._obtained_at) < 1800:
                return self._token
            return self._login_sso()

    def invalidate(self, expected_token: Optional[str] = None) -> None:
        """Clear cached token safely (only if matching expected_token when provided)."""
        with self._lock:
            if expected_token is None or self._token == expected_token:
                self._token = None
                self._obtained_at = 0.0

    def _login_sso(self) -> str:
        if not settings.EVN_USERNAME or not settings.EVN_PASSWORD:
            raise EvnAuthError("Chưa cấu hình EVN_USERNAME / EVN_PASSWORD trong file .env")

        cj = http.cookiejar.CookieJar()
        ctx = ssl.create_default_context()
        opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(cj),
            urllib.request.HTTPSHandler(context=ctx),
        )
        opener.addheaders = [
            (
                "User-Agent",
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            )
        ]

        resp1 = opener.open(settings.EVN_WEB_URL, timeout=25)
        login_url = resp1.geturl()
        body1 = resp1.read().decode("utf-8", errors="ignore")

        rvt = self._extract_hidden(body1, "__RequestVerificationToken")
        ret_url = self._extract_hidden(body1, "ReturnUrl")
        if not rvt:
            raise EvnAuthError("Không tìm thấy __RequestVerificationToken trên trang đăng nhập SSO")

        form_fields = [
            ("ReturnUrl", ret_url),
            ("Username", settings.EVN_USERNAME),
            ("Password", settings.EVN_PASSWORD),
            ("LoginLDAP", "true" if settings.EVN_LOGIN_LDAP else "false"),
            ("LoginLDAP", "false"),
            ("button", "login"),
            ("__RequestVerificationToken", rvt),
        ]
        req2 = urllib.request.Request(
            login_url,
            data=urllib.parse.urlencode(form_fields).encode("utf-8"),
            method="POST",
        )
        resp2 = opener.open(req2, timeout=25)
        body2 = resp2.read().decode("utf-8", errors="ignore")

        action_m = re.search(r'<form[^>]*action=["\']([^"\']+)["\']', body2, re.I)
        if not action_m or "signin-oidc" not in action_m.group(1):
            raise EvnAuthError("Đăng nhập SSO thất bại (sai tài khoản/mật khẩu hoặc form thay đổi)")

        action_url = html.unescape(action_m.group(1))
        hidden_inputs = re.findall(r'<input[^>]*type=["\']hidden["\'][^>]*>', body2, re.I)
        oidc_fields = []
        for inp in hidden_inputs:
            nm = re.search(r'name=["\']([^"\']+)["\']', inp, re.I)
            vl = re.search(r'value=["\']([^"\']*)["\']', inp, re.I)
            if nm:
                oidc_fields.append((nm.group(1), html.unescape(vl.group(1)) if vl else ""))

        req3 = urllib.request.Request(
            action_url,
            data=urllib.parse.urlencode(oidc_fields).encode("utf-8"),
            method="POST",
        )
        opener.open(req3, timeout=25).read()

        token = next((c.value for c in cj if c.name == "_doxa2_auth"), None)
        if not token:
            raise EvnAuthError("Đăng nhập thành công nhưng không tìm thấy cookie _doxa2_auth")

        self._token = token
        self._obtained_at = time.time()
        return token

    @staticmethod
    def _extract_hidden(html_str: str, name: str) -> str:
        m = re.search(rf'name=["\']{name}["\'][^>]*value=["\']([^"\']*)["\']', html_str, re.I)
        if not m:
            m = re.search(rf'value=["\']([^"\']*)["\'][^>]*name=["\']{name}["\']', html_str, re.I)
        return html.unescape(m.group(1)) if m else ""


evn_auth = EvnAuthService()

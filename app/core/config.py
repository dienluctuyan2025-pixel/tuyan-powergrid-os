import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent.parent
WORKSPACE_ROOT = BASE_DIR.parent

load_dotenv(BASE_DIR / ".env", override=True)


class Settings:
    """Centralized configuration for Sieu Web App."""

    EVN_USERNAME: str = os.getenv("EVN_USERNAME", "")
    EVN_PASSWORD: str = os.getenv("EVN_PASSWORD", "")
    EVN_LOGIN_LDAP: bool = os.getenv("EVN_LOGIN_LDAP", "true").lower() == "true"
    EVN_MA_DON_VI: str = os.getenv("EVN_MA_DON_VI", "PC08EE")

    EVN_WEB_URL: str = "https://doxa2.cpc.vn/"
    EVN_API_BASE: str = "https://doxa2-api.cpc.vn:8081"
    EVN_ORIGIN: str = "https://doxa2.cpc.vn"
    EVN_REFERER: str = "https://doxa2.cpc.vn/"

    TARGET_SHEET_ID: str = os.getenv("TARGET_SHEET_ID", "")
    APP_HOST: str = os.getenv("APP_HOST", "127.0.0.1")
    APP_PORT: int = int(os.getenv("APP_PORT", "8000"))

    _IS_VERCEL: bool = bool(os.getenv("VERCEL"))
    DATA_DIR: Path = Path("/tmp/sieu_web_data") if _IS_VERCEL else (BASE_DIR / "data")
    BRONZE_DIR: Path = DATA_DIR / "bronze"
    DB_PATH: Path = (Path("/tmp/sieu_web_app.db") if _IS_VERCEL else (DATA_DIR / "sieu_web_app.db"))
    LEGACY_TONG_HOP_PATH: Path = WORKSPACE_ROOT / "XU LY DATA MA DIEM DO" / "TỔNG HỢP.xlsx"


settings = Settings()
settings.DATA_DIR.mkdir(parents=True, exist_ok=True)
settings.BRONZE_DIR.mkdir(parents=True, exist_ok=True)

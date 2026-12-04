"""Vercel Serverless Entrypoint for PowerGrid Operating System."""

import os
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

os.environ.setdefault("VERCEL", "1")
os.environ.setdefault("DISABLE_SCHEDULER", "1")

try:
    from app.main import app  # noqa: E402
except Exception as _imp_exc:  # pragma: no cover - runtime diagnostic fallback
    import traceback
    from fastapi import FastAPI
    from fastapi.responses import JSONResponse

    _tb = traceback.format_exc()
    app = FastAPI(title="PowerGrid OS Boot Diagnostic")

    @app.api_route("/{full_path:path}", methods=["GET", "POST", "PUT", "DELETE"])
    def _boot_error(full_path: str = ""):
        return JSONResponse(
            status_code=500,
            content={"ok": False, "stage": "import", "error": repr(_imp_exc), "traceback": _tb},
        )

"""Pure-Python SQLite-compatible HTTP v2 (Hrana) adapter for Turso Cloud libSQL."""

import json
import os
import re
import urllib.error
import urllib.request
from typing import Any, Iterable, List, Optional, Sequence, Tuple


class TursoRow(dict):
    """Row object compatible with both sqlite3.Row[index] and dict['col'] access."""

    def __init__(self, cols: List[str], values: List[Any]):
        super().__init__(zip(cols, values))
        self._cols = cols
        self._vals = values

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, int):
            return self._vals[key]
        if isinstance(key, slice):
            return self._vals[key]
        return super().__getitem__(key)

    def __iter__(self):
        return iter(self._vals)

    def __len__(self) -> int:
        return len(self._vals)


def _encode_arg(val: Any) -> dict:
    if val is None:
        return {"type": "null"}
    if isinstance(val, bool):
        return {"type": "integer", "value": "1" if val else "0"}
    if isinstance(val, int):
        return {"type": "integer", "value": str(val)}
    if isinstance(val, float):
        return {"type": "float", "value": val}
    if isinstance(val, (bytes, bytearray)):
        import base64
        return {"type": "blob", "base64": base64.b64encode(bytes(val)).decode("ascii")}
    return {"type": "text", "value": str(val)}


def _decode_val(cell: dict) -> Any:
    t = cell.get("type")
    if t == "null":
        return None
    if t == "integer":
        return int(cell.get("value", 0))
    if t == "float":
        return float(cell.get("value", 0.0))
    if t == "blob":
        import base64
        return base64.b64decode(cell.get("base64", ""))
    return cell.get("value")


def _split_sql_statements(script: str) -> List[str]:
    stmts: List[str] = []
    cur: List[str] = []
    in_sq = False
    in_dq = False
    i = 0
    n = len(script)
    while i < n:
        ch = script[i]
        if ch == "'" and not in_dq:
            in_sq = not in_sq
            cur.append(ch)
        elif ch == '"' and not in_sq:
            in_dq = not in_dq
            cur.append(ch)
        elif ch == "-" and not in_sq and not in_dq and i + 1 < n and script[i + 1] == "-":
            nl = script.find("\n", i)
            i = n if nl == -1 else nl
        elif ch == ";" and not in_sq and not in_dq:
            s = "".join(cur).strip()
            if s:
                stmts.append(s)
            cur = []
        else:
            cur.append(ch)
        i += 1
    tail = "".join(cur).strip()
    if tail:
        stmts.append(tail)
    return stmts


class TursoCursor:
    def __init__(self, conn: "TursoConnection"):
        self._conn = conn
        self._rows: List[TursoRow] = []
        self._idx = 0
        self.lastrowid: Optional[int] = None
        self.rowcount: int = -1
        self.description: Optional[List[Tuple[Any, ...]]] = None

    def execute(self, sql: str, params: Sequence[Any] = ()) -> "TursoCursor":
        if sql.strip().upper().startswith("PRAGMA "):
            self._rows = []
            self._idx = 0
            return self
        res = self._conn._pipeline([{"sql": sql, "args": [_encode_arg(p) for p in (params or ())]}])[0]
        cols = [c.get("name") or f"col_{i}" for i, c in enumerate(res.get("cols") or [])]
        self.description = [(c, None, None, None, None, None, None) for c in cols] if cols else None
        raw_rows = res.get("rows") or []
        self._rows = [TursoRow(cols, [_decode_val(cell) for cell in row]) for row in raw_rows]
        self._idx = 0
        self.rowcount = int(res.get("affected_row_count", len(self._rows)))
        lrid = res.get("last_insert_rowid")
        self.lastrowid = int(lrid) if lrid is not None else None
        return self

    def executemany(self, sql: str, seq_of_params: Iterable[Sequence[Any]]) -> "TursoCursor":
        batch = [{"sql": sql, "args": [_encode_arg(p) for p in params]} for params in seq_of_params]
        for start in range(0, len(batch), 250):
            self._conn._pipeline(batch[start : start + 250])
        self._rows = []
        self._idx = 0
        return self

    def executescript(self, script: str) -> "TursoCursor":
        stmts = [{"sql": s, "args": []} for s in _split_sql_statements(script) if not s.upper().startswith("PRAGMA ")]
        for start in range(0, len(stmts), 100):
            self._conn._pipeline(stmts[start : start + 100])
        self._rows = []
        self._idx = 0
        return self

    def fetchone(self) -> Optional[TursoRow]:
        if self._idx >= len(self._rows):
            return None
        row = self._rows[self._idx]
        self._idx += 1
        return row

    def fetchall(self) -> List[TursoRow]:
        rem = self._rows[self._idx :]
        self._idx = len(self._rows)
        return rem

    def __iter__(self):
        return iter(self.fetchall())


class TursoConnection:
    def __init__(self, url: str, auth_token: str, timeout: float = 20.0):
        base = re.sub(r"^libsql://", "https://", url.strip()).rstrip("/")
        self._endpoint = f"{base}/v2/pipeline"
        self._token = auth_token.strip()
        self._timeout = timeout
        self.row_factory: Any = None

    def _pipeline(self, stmts: List[dict]) -> List[dict]:
        if not stmts:
            return []
        reqs = [{"type": "execute", "stmt": s} for s in stmts] + [{"type": "close"}]
        body = json.dumps({"requests": reqs}).encode("utf-8")
        req = urllib.request.Request(
            self._endpoint,
            data=body,
            headers={
                "Authorization": f"Bearer {self._token}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self._timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        out = []
        for item in payload.get("results") or []:
            if item.get("type") == "error":
                err = item.get("error") or {}
                raise RuntimeError(f"Turso SQL error: {err.get('message', err)}")
            resp_obj = item.get("response") or {}
            if resp_obj.get("type") == "execute":
                out.append(resp_obj.get("result") or {})
        return out

    def cursor(self) -> TursoCursor:
        return TursoCursor(self)

    def execute(self, sql: str, params: Sequence[Any] = ()) -> TursoCursor:
        return self.cursor().execute(sql, params)

    def executemany(self, sql: str, seq_of_params: Iterable[Sequence[Any]]) -> TursoCursor:
        return self.cursor().executemany(sql, seq_of_params)

    def executescript(self, script: str) -> TursoCursor:
        return self.cursor().executescript(script)

    def commit(self) -> None:
        pass

    def rollback(self) -> None:
        pass

    def close(self) -> None:
        pass

    def __enter__(self) -> "TursoConnection":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

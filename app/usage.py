"""試用額度的帳本（公開模式用）：SQLite，存在 data/usage.db。

每次用試用金鑰之前先 reserve()：在同一筆交易裡檢查所有上限並預扣一筆，
所以同時送出很多題也不會一起擠過上限。呼叫結束後 settle() 依實際 token 改成真正的花費：
- 每一輪請求都要 begin()，拿到用量後 end(usage)；
- 有一輪開始了卻沒拿到用量（中途斷線），那一輪照預扣金額計，寧可多算不少算；
- 完全沒花到錢（例如 API 一開始就回錯誤）就不扣次數。
"""

from __future__ import annotations

import hashlib
import ipaddress
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from . import config

TAIPEI = timezone(timedelta(hours=8))
OPEN_TTL = 600  # 超過這麼久還沒結算的，視為已經中斷，不再佔同時使用的名額（預扣仍保留）

_init_lock = threading.Lock()
_ready_for = None


class LimitError(Exception):
    """超過某一道試用上限；訊息直接給玩家看。code：exhausted（這個人用完）、site（全站）、busy。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _today(now: float | None = None) -> str:
    return datetime.fromtimestamp(now if now is not None else time.time(), TAIPEI).strftime("%Y-%m-%d")


def price_for(model: str, day: str | None = None) -> tuple[float, float, float] | None:
    """(輸入, 快取輸入, 輸出) 每百萬 token 美元；不在單價表的模型回傳 None。"""
    day = day or _today()
    current = None
    for start, *price in config.PRICES.get(model, []):
        if start <= day:
            current = tuple(price)
    return current


def _tokens(usage) -> tuple[int, int]:
    """(輸入, 輸出含思考)。思考的 token 數有時不會單獨回報，所以也用總數回推，取較高的。"""
    tin = (usage.prompt_token_count or 0) + (usage.tool_use_prompt_token_count or 0)
    out = (usage.candidates_token_count or 0) + (usage.thoughts_token_count or 0)
    return tin, max(out, (usage.total_token_count or 0) - tin)


def cost_twd(usage, model: str, day: str | None = None) -> float:
    p_in, p_cached, p_out = price_for(model, day)
    total_in, out = _tokens(usage)
    cached = min(usage.cached_content_token_count or 0, total_in)
    return ((total_in - cached) * p_in + cached * p_cached + out * p_out) / 1e6 * config.USD_TWD


@contextmanager
def _db():
    """每次開新連線（各執行緒互不干擾）；BEGIN IMMEDIATE 讓「檢查＋寫入」不會被別人插隊。"""
    global _ready_for
    path = config.DATA_DIR / "usage.db"
    con = sqlite3.connect(path, timeout=15, isolation_level=None)
    try:
        with _init_lock:
            if _ready_for != path:
                con.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS usage (
                      id INTEGER PRIMARY KEY, at REAL NOT NULL, day TEXT NOT NULL,
                      visitor TEXT NOT NULL, ip TEXT NOT NULL, kind TEXT NOT NULL,
                      open INTEGER NOT NULL, counted INTEGER NOT NULL, twd REAL NOT NULL,
                      tokens_in INTEGER NOT NULL DEFAULT 0, tokens_out INTEGER NOT NULL DEFAULT 0
                    );
                    CREATE INDEX IF NOT EXISTS usage_visitor ON usage (visitor);
                    CREATE INDEX IF NOT EXISTS usage_day ON usage (day);
                    CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
                    """
                )
                con.execute("INSERT OR IGNORE INTO meta VALUES ('salt', ?)", (secrets.token_hex(16),))
                _ready_for = path
        con.execute("BEGIN IMMEDIATE")
        try:
            yield con
        except BaseException:
            con.execute("ROLLBACK")
            raise
        con.execute("COMMIT")
    finally:
        con.close()


def _ip_tag(con, ip: str) -> str:
    """只存加鹽雜湊，不存原始 IP。IPv6 取前 64 位元：同一戶可以隨意換後半段。"""
    try:
        addr = ipaddress.ip_address(ip)
        if addr.version == 6:
            addr = addr.ipv4_mapped or ipaddress.ip_network(f"{ip.split('%')[0]}/64", strict=False).network_address
        ip = str(addr)
    except ValueError:
        pass
    salt = con.execute("SELECT v FROM meta WHERE k='salt'").fetchone()[0]
    return hashlib.sha256(f"{salt}:{ip}".encode()).hexdigest()[:24]


def _one(con, sql: str, *args) -> float:
    return con.execute(sql, args).fetchone()[0] or 0


def _site_block(con, day: str) -> str | None:
    total = _one(con, "SELECT SUM(twd) FROM usage")
    today = _one(con, "SELECT SUM(twd) FROM usage WHERE day=?", day)
    if total + config.TRIAL_RESERVE_TWD > config.TRIAL_TOTAL_TWD:
        return "試用的總額度已經用完了。填入自己的 Gemini 金鑰就能繼續使用。"
    if today + config.TRIAL_RESERVE_TWD > config.TRIAL_DAILY_TWD:
        return "今天全站的試用額度用完了，明天再來，或填入自己的 Gemini 金鑰。"
    return None


def trial_configured() -> bool:
    return bool(config.TRIAL_API_KEY) and price_for(config.MODEL) is not None


class Reservation:
    """一次試用（一題，或一次「聽不懂」）。"""

    def __init__(self, row_id: int):
        self.id = row_id
        self.twd = 0.0
        self.tokens_in = self.tokens_out = 0
        self._running = False
        self._unknown = 0
        self._settled = False

    def begin(self) -> None:
        if self._running:
            self._unknown += 1
        self._running = True

    def end(self, usage) -> None:
        """usage 是 None 代表這一輪確定沒有計費。"""
        self._running = False
        if usage is not None:
            self.twd += cost_twd(usage, config.MODEL)
            tin, tout = _tokens(usage)
            self.tokens_in += tin
            self.tokens_out += tout

    def settle(self) -> None:
        if self._settled:
            return
        self._settled = True
        unknown = self._unknown + self._running
        twd = self.twd + unknown * config.TRIAL_RESERVE_TWD
        with _db() as con:
            con.execute(
                "UPDATE usage SET open=0, counted=?, twd=?, tokens_in=?, tokens_out=? WHERE id=?",
                (int(twd > 0), twd, self.tokens_in, self.tokens_out, self.id),
            )


def reserve(visitor: str, ip: str, kind: str) -> Reservation:
    now = time.time()
    day = _today(now)
    if not trial_configured():
        raise LimitError("site", "目前沒有開放試用。填入自己的 Gemini 金鑰就能使用。")
    with _db() as con:
        tag = _ip_tag(con, ip)
        if _one(con, "SELECT COUNT(*) FROM usage WHERE visitor=? AND counted=1", visitor) >= config.TRIAL_PER_VISITOR:
            raise LimitError("exhausted", f"{config.TRIAL_PER_VISITOR} 次試用都用完了。填入自己的 Gemini 金鑰就能繼續使用。")
        if _one(con, "SELECT COUNT(*) FROM usage WHERE ip=? AND day=? AND counted=1", tag, day) >= config.TRIAL_PER_IP_DAY:
            raise LimitError("exhausted", "這個網路今天的試用次數用完了，明天再來，或填入自己的 Gemini 金鑰。")
        blocked = _site_block(con, day)
        if blocked:
            raise LimitError("site", blocked)
        if _one(con, "SELECT COUNT(*) FROM usage WHERE open=1 AND at>?", now - OPEN_TTL) >= config.TRIAL_CONCURRENT:
            raise LimitError("busy", "現在試用的人比較多，請過幾秒再試一次。")
        cur = con.execute(
            "INSERT INTO usage (at, day, visitor, ip, kind, open, counted, twd) VALUES (?,?,?,?,?,1,1,?)",
            (now, day, visitor, tag, kind, config.TRIAL_RESERVE_TWD),
        )
        return Reservation(cur.lastrowid)


def close_stale() -> None:
    """伺服器啟動時：上次沒結算的都已中斷，保留預扣、釋出名額。"""
    with _db() as con:
        con.execute("UPDATE usage SET open=0 WHERE open=1")


def trial_status(visitor: str) -> dict:
    limit = config.TRIAL_PER_VISITOR
    if not trial_configured():
        return {"enabled": False, "left": 0, "limit": limit, "message": "目前沒有開放試用。"}
    with _db() as con:
        used = int(_one(con, "SELECT COUNT(*) FROM usage WHERE visitor=? AND counted=1", visitor))
        blocked = _site_block(con, _today())
    return {"enabled": blocked is None, "left": max(limit - used, 0), "limit": limit, "message": blocked or ""}


def summary() -> dict:
    """給 `app.cli usage` 看的總表。"""
    with _db() as con:
        days = con.execute(
            "SELECT day, SUM(counted), COUNT(DISTINCT visitor), SUM(twd), SUM(tokens_in), SUM(tokens_out)"
            " FROM usage GROUP BY day ORDER BY day DESC LIMIT 14"
        ).fetchall()
        return {"total_twd": _one(con, "SELECT SUM(twd) FROM usage"), "days": days}

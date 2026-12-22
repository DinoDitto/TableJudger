"""公開模式（TJ_PUBLIC=1）的入口管制：訪客識別、自備金鑰、請求大小與頻率、安全標頭。

這裡只管「誰在用、請求合不合理」；能不能看或改某款遊戲由 main.py 的 _game_or_404 決定，
試用額度由 usage.py 決定。本機模式不會掛上這個 middleware。
"""

from __future__ import annotations

import base64
import hashlib
import re
import secrets
import threading
import time
from collections import deque
from http.cookies import CookieError, SimpleCookie

from starlette.responses import JSONResponse

from . import config

COOKIE = "tj_vid"
COOKIE_DAYS = 60
KEY_HEADER = b"x-gemini-key"
_VISITOR = re.compile(r"[a-f0-9]{32}")
_KEY = re.compile(r"[A-Za-z0-9_.\-]{20,256}")
_UPLOAD = re.compile(r"/api/games(?:/[^/]+/files)?/?")

SMALL_BODY = 64 * 1024


def error(status: int, message: str, code: str = "") -> JSONResponse:
    """code 放在標頭：前端看到 key_required 會打開填金鑰的視窗。"""
    return JSONResponse({"detail": message}, status, headers={"X-TJ-Code": code} if code else None)


class RateLimit:
    """每個 IP 在一分鐘內的請求數（只在記憶體，重啟歸零）。"""

    def __init__(self, per_minute: int):
        self.n = per_minute
        self.hits: dict[str, deque] = {}
        self.lock = threading.Lock()

    def allow(self, ip: str) -> bool:
        now = time.monotonic()
        with self.lock:
            if len(self.hits) > 5000:
                self.hits = {k: q for k, q in self.hits.items() if q and q[-1] > now - 60}
            q = self.hits.setdefault(ip, deque())
            while q and q[0] < now - 60:
                q.popleft()
            if len(q) >= self.n:
                return False
            q.append(now)
            return True


def _csp() -> str:
    """只允許自己的程式，並且只能連回自己：就算畫面被塞進東西，也沒辦法把玩家的金鑰送出去。"""
    html = (config.STATIC_DIR / "index.html").read_text(encoding="utf-8")
    hashes = " ".join(
        "'sha256-" + base64.b64encode(hashlib.sha256(s.encode()).digest()).decode() + "'"
        for s in re.findall(r"<script>(.*?)</script>", html, re.S)
    )
    return (
        f"default-src 'none'; script-src 'self' {hashes}; connect-src 'self'; media-src 'self'; img-src 'self' data:; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src https://fonts.gstatic.com; "
        "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    )


class _TooLarge(Exception):
    pass


class PublicGate:
    def __init__(self, app):
        self.app = app
        self.api_limit = RateLimit(600)  # 讀取進度會每 2 秒輪詢，同桌共用 IP，所以放寬
        self.heavy_limit = RateLimit(40)  # 會動到向量模型或雲端模型的
        self.headers = [
            (b"content-security-policy", _csp().encode()),
            (b"x-content-type-options", b"nosniff"),
            (b"referrer-policy", b"no-referrer"),
        ]

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = dict(scope["headers"])
        path, method = scope["path"], scope["method"]
        visitor, is_new = self._visitor(headers)
        state = scope.setdefault("state", {})
        state["visitor"] = visitor
        started = False

        async def send_out(msg):
            nonlocal started
            if msg["type"] == "http.response.start":
                started = True
                msg = {**msg, "headers": [*msg.get("headers", []), *self.headers]}
                if is_new and (path == "/" or path.startswith("/api/")):
                    secure = "; Secure" if config.COOKIE_SECURE else ""
                    cookie = f"{COOKIE}={visitor}; Path=/; Max-Age={COOKIE_DAYS * 86400}; HttpOnly; SameSite=Lax{secure}"
                    msg["headers"].append((b"set-cookie", cookie.encode()))
            await send(msg)

        async def reject(status, message, code=""):
            await error(status, message, code)(scope, receive, send_out)

        if not path.startswith("/api/"):
            return await self.app(scope, receive, send_out)

        ip = client_ip(scope)
        heavy = path.endswith(("/search", "/explain")) or (method != "GET" and not path.startswith("/api/feedback"))
        if not self.api_limit.allow(ip) or (heavy and not self.heavy_limit.allow(ip)):
            return await reject(429, "操作太頻繁了，請等一分鐘再試。")

        key = headers.get(KEY_HEADER, b"").decode("latin-1").strip()
        if key and not _KEY.fullmatch(key):
            return await reject(400, "這不像 Gemini API 金鑰，請重新複製一次。", "key_required")
        state["gemini_key"] = key

        # 上傳要先有金鑰；在讀取內容之前就擋掉，不浪費記憶體
        is_upload = method == "POST" and bool(_UPLOAD.fullmatch(path))
        if is_upload and not key:
            return await reject(401, "上傳自己的規則書需要填入你的 Gemini 金鑰。", "key_required")
        limit = config.PUBLIC_MAX_UPLOAD_MB * 1024 * 1024 + SMALL_BODY if is_upload else SMALL_BODY
        too_large = f"檔案總計不能超過 {config.PUBLIC_MAX_UPLOAD_MB}MB" if is_upload else "內容太長了"
        length = headers.get(b"content-length", b"")
        if length.isdigit() and int(length) > limit:
            return await reject(413, too_large)

        got = 0

        async def receive_in():
            nonlocal got
            msg = await receive()
            got += len(msg.get("body", b""))
            if got > limit:  # 沒有誠實標示長度的請求
                raise _TooLarge
            return msg

        try:
            await self.app(scope, receive_in, send_out)
        except _TooLarge:
            if not started:
                await reject(413, too_large)

    @staticmethod
    def _visitor(headers) -> tuple[str, bool]:
        try:
            jar = SimpleCookie(headers.get(b"cookie", b"").decode("latin-1"))
            value = jar[COOKIE].value if COOKIE in jar else ""
        except CookieError:
            value = ""
        if _VISITOR.fullmatch(value):
            return value, False
        return secrets.token_hex(16), True


def client_ip(scope) -> str:
    """uvicorn 只信任來自 127.0.0.1（Tailscale）的 X-Forwarded-For，已換成訪客的 IP。"""
    return (scope.get("client") or ("unknown", 0))[0]

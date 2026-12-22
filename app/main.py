"""TableJudger 後端 API（FastAPI）。"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import access, config, jobs, llm, store, usage
from .ingest import IngestError, check_uploads, count_pages, images_to_pdf
from .retrieval import Embedder, get_index
from .transcribe import cached_transcript

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("tablejudger")

MAX_UPLOAD_BYTES = 80 * 1024 * 1024


def _preload_embedder() -> None:
    t0 = time.perf_counter()
    model = Embedder.get()
    if model is not None:
        log.info("Embedding model ready on %s (%.1fs)", model.device, time.perf_counter() - t0)


@asynccontextmanager
async def lifespan(_: FastAPI):
    config.GAMES_DIR.mkdir(parents=True, exist_ok=True)
    if config.PUBLIC:
        usage.close_stale()
        if not usage.trial_configured():
            log.warning("試用沒有開放：請設定 TJ_TRIAL_API_KEY，並確認 config.PRICES 有 %s 的單價", config.MODEL)
    jobs.start()
    if config.USE_EMBEDDINGS:
        # 向量模型連同 PyTorch 只用 CPU 時要載入半分鐘左右；一啟動就在背景先載，第一個問題才不用等。
        # 載入中有人查詢，會在 Embedder 的鎖上等它載完，不會重複載入。
        threading.Thread(target=_preload_embedder, name="embed-preload", daemon=True).start()
    yield


_docs = {"docs_url": None, "redoc_url": None, "openapi_url": None} if config.PUBLIC else {}
app = FastAPI(title="TableJudger", lifespan=lifespan, **_docs)
if config.PUBLIC:
    app.add_middleware(access.PublicGate)
app.mount("/static", StaticFiles(directory=config.STATIC_DIR), name="static")


def _visitor(request: Request) -> str:
    """公開模式的訪客代號；本機模式是空字串。"""
    return getattr(request.state, "visitor", "")


def _own_key(request: Request) -> str:
    return getattr(request.state, "gemini_key", "")


def _can_edit(game: dict, visitor: str) -> bool:
    return not config.PUBLIC or (not game.get("demo") and bool(visitor) and game.get("owner") == visitor)


def _game_or_404(request: Request, game_id: str, write: bool = False) -> dict:
    """所有跟遊戲有關的路由都要經過這裡。公開模式：看得到自己的和示範遊戲，只改得了自己的。"""
    try:
        game = store.get_game(game_id)
    except KeyError:
        raise HTTPException(404, "找不到這款遊戲") from None
    if not _can_edit(game, _visitor(request)):
        if not game.get("demo"):
            raise HTTPException(404, "找不到這款遊戲")
        if write:
            raise HTTPException(403, "示範遊戲是大家共用的，不能修改")
    return game


def _side(request: Request, game: dict) -> str:
    return store.side_owner(game, _visitor(request))


def _view(request: Request, game: dict) -> dict:
    """回給前端的遊戲資料：拿掉擁有者代號（等同登入憑證），加上能不能修改。"""
    return {**{k: v for k, v in game.items() if k != "owner"}, "can_edit": _can_edit(game, _visitor(request))}


def _key_required(message: str, status: int = 401) -> HTTPException:
    return HTTPException(status, message, headers={"X-TJ-Code": "key_required"})


def _own_caller(request: Request) -> llm.Caller:
    """會花比較多錢的事（讀規則書、產生教學）只能用自備金鑰。"""
    if not config.PUBLIC:
        return llm.LOCAL
    if not _own_key(request):
        raise _key_required("這個功能需要填入你的 Gemini 金鑰。")
    return llm.Caller(visitor=_visitor(request), key=_own_key(request))


def _answer_caller(request: Request, game: dict, kind: str) -> llm.Caller:
    """提問、聽不懂：有自備金鑰就用自己的；沒有的話，示範遊戲可以試用。用完要呼叫 caller.finish()。"""
    if not config.PUBLIC or _own_key(request):
        return _own_caller(request)
    if not game.get("demo"):
        raise _key_required("自己上傳的遊戲需要填入你的 Gemini 金鑰；試用只能用在示範遊戲。")
    try:
        meter = usage.reserve(_visitor(request), access.client_ip(request.scope), kind)
    except usage.LimitError as e:
        if e.code == "busy":
            raise HTTPException(429, str(e)) from None
        raise _key_required(str(e), 429) from None
    return llm.Caller(visitor=_visitor(request), key=config.TRIAL_API_KEY, meter=meter)


def _too_long(text: str, limit: int, what: str) -> None:
    if config.PUBLIC and len(text) > limit:
        raise HTTPException(400, f"{what}太長了，最多 {limit} 字")


def _sse(events: Iterator[dict]) -> StreamingResponse:
    def gen():
        for ev in events:
            yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    )


# ------------------------------------------------------------------ pages
@app.get("/")
def index():
    return FileResponse(config.STATIC_DIR / "index.html")


@app.get("/api/health")
def health():
    return {
        "provider": config.PROVIDER,
        "model": config.MODEL,
        "api_key_env": config.API_KEY_SET,
        "embedding": {**Embedder.status(), "error": None} if config.PUBLIC else Embedder.status(),
    }


@app.get("/api/access")
def access_status(request: Request):
    """前端開頁時問一次：是不是公開版、試用還剩幾次。"""
    if not config.PUBLIC:
        return {"public": False}
    return {
        "public": True,
        "trial": usage.trial_status(_visitor(request)),
        "keep_days": config.PUBLIC_KEEP_DAYS,
        "max_mb": config.PUBLIC_MAX_UPLOAD_MB,
        "max_pages": config.PUBLIC_MAX_PAGES,
        "max_games": config.PUBLIC_MAX_GAMES,
    }


# ------------------------------------------------------------------ games
MAX_AUDIO_BYTES = 400 * 1024 * 1024
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff"}
AUDIO_EXT = {".m4a", ".mp3", ".wav", ".aac", ".ogg", ".oga", ".opus", ".webm", ".flac", ".mp4"}
AUDIO_MIME = {".m4a": "audio/mp4", ".mp4": "audio/mp4", ".mp3": "audio/mpeg", ".wav": "audio/wav", ".aac": "audio/aac",
              ".ogg": "audio/ogg", ".oga": "audio/ogg", ".opus": "audio/ogg", ".webm": "audio/webm", ".flac": "audio/flac"}


def _kind(f: UploadFile, head: bytes) -> str:
    ext = Path(f.filename or "").suffix.lower()
    ctype = (f.content_type or "").lower()
    if head.startswith(b"%PDF"):
        return "pdf"
    if ext in IMAGE_EXT or ctype.startswith("image/"):
        return "image"
    if ext in AUDIO_EXT or ctype.startswith(("audio/", "video/")):
        return "audio"
    return "unknown"


def _natural_key(name: str):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", name)]


async def _save_uploads(game_id: str, files: list[UploadFile], need_rulebook: bool) -> None:
    """規則書 PDF、規則書截圖（合併成一份 PDF 走 OCR）、教學錄音（轉逐字稿）。先全部檢查再寫入。"""
    pdfs, images, audio = [], [], []
    for f in files:
        data = await f.read()
        if not data:
            continue
        name = f.filename or "upload"
        kind = _kind(f, data[:8])
        limit = MAX_AUDIO_BYTES if kind == "audio" else MAX_UPLOAD_BYTES
        if len(data) > limit:
            raise HTTPException(413, f"{name} 超過 {limit // 1024 // 1024}MB")
        if kind == "unknown":
            raise HTTPException(400, f"{name}：只接受規則書 PDF、規則書截圖（JPG、PNG…）或教學錄音（m4a、mp3…）")
        {"pdf": pdfs, "image": images, "audio": audio}[kind].append((name, data))
    if config.PUBLIC:
        if audio:
            raise HTTPException(400, "公開版不收教學錄音，請只上傳規則書")
        try:  # 頁數直接看硬碟上的檔案：還沒建好索引時 meta 裡的頁數是 0
            used = sum(count_pages(p) for p in (store.game_dir(game_id) / "files").glob("*.pdf"))
            check_uploads([d for _, d in pdfs], [d for _, d in images], config.PUBLIC_MAX_PAGES - used)
        except IngestError as e:
            raise HTTPException(400, str(e)) from None
    if need_rulebook and not (pdfs or images):
        raise HTTPException(400, "請至少上傳一份規則書（PDF 或截圖）；教學錄音是補充用的")
    if not (pdfs or images or audio):
        raise HTTPException(400, "沒有收到檔案")
    merged = None
    if images:
        images.sort(key=lambda x: _natural_key(x[0]))  # 截圖檔名通常帶時間，照檔名排就是頁序
        try:
            merged = images_to_pdf([d for _, d in images])
        except IngestError as e:
            raise HTTPException(400, str(e)) from None
    for name, data in pdfs:
        store.add_file(game_id, name, data)
    if merged:
        store.add_file(game_id, "規則書截圖.pdf", merged)
    for name, data in audio:
        store.add_media(game_id, name, data)


def _reindex(request: Request, game_id: str, caller: llm.Caller) -> dict:
    store.update_game(game_id, status="indexing", status_detail="排隊中…", status_stage="queue", status_progress=None)
    jobs.enqueue("index", game_id, caller)
    return _view(request, store.get_game(game_id))


def _job_caller(request: Request) -> llm.Caller:
    if jobs.is_full():
        raise HTTPException(503, "現在排隊讀規則書的人比較多，請過幾分鐘再試。")
    return _own_caller(request)


@app.get("/api/games")
def list_games(request: Request):
    games = store.list_games()
    if config.PUBLIC:
        games = [g for g in games if g.get("demo") or _can_edit(g, _visitor(request))]
    return [_view(request, g) for g in games]


@app.post("/api/games")
async def create_game(request: Request, name: str = Form(...), files: list[UploadFile] = File(...)):
    if not name.strip():
        raise HTTPException(400, "請輸入遊戲名稱")
    _too_long(name, 40, "遊戲名稱")
    caller = _job_caller(request)
    visitor = _visitor(request)
    if config.PUBLIC:
        owned = [g for g in store.list_games() if g.get("owner")]
        if sum(g["owner"] == visitor for g in owned) >= config.PUBLIC_MAX_GAMES:
            raise HTTPException(400, f"每個人最多 {config.PUBLIC_MAX_GAMES} 款遊戲，請先刪掉一款再上傳")
        if len(owned) >= config.PUBLIC_MAX_GAMES_TOTAL:
            raise HTTPException(503, "公開版的空間滿了，請過幾天再試。")
    game = store.create_game(name, visitor)
    try:
        await _save_uploads(game["id"], files, need_rulebook=True)
    except HTTPException:
        store.delete_game(game["id"])
        raise
    return _reindex(request, game["id"], caller)


@app.get("/api/games/{game_id}")
def get_game(request: Request, game_id: str):
    game = _game_or_404(request, game_id)
    return {**_view(request, game), "feedback": store.feedback_stats(game_id, _side(request, game))}


@app.delete("/api/games/{game_id}")
def delete_game(request: Request, game_id: str):
    _game_or_404(request, game_id, write=True)
    store.delete_game(game_id)
    return {"ok": True}


@app.post("/api/games/{game_id}/files")
async def add_files(request: Request, game_id: str, files: list[UploadFile] = File(...)):
    game = _game_or_404(request, game_id, write=True)
    caller = _job_caller(request)
    await _save_uploads(game_id, files, need_rulebook=not game["files"])
    return _reindex(request, game_id, caller)


@app.delete("/api/games/{game_id}/files/{filename}")
def remove_file(request: Request, game_id: str, filename: str):
    _game_or_404(request, game_id, write=True)
    caller = _job_caller(request)
    store.remove_file(game_id, filename)
    return _reindex(request, game_id, caller)


@app.post("/api/games/{game_id}/reindex")
def reindex(request: Request, game_id: str):
    _game_or_404(request, game_id, write=True)
    return _reindex(request, game_id, _job_caller(request))


def _media_or_404(request: Request, game_id: str, name: str, write: bool = False) -> tuple[dict, Path]:
    game = _game_or_404(request, game_id, write)
    for m in game.get("media", []):
        if m["name"] == name:
            return m, store.media_path(game_id, name)
    raise HTTPException(404, "找不到這個錄音")


@app.delete("/api/games/{game_id}/media/{name}")
def remove_media(request: Request, game_id: str, name: str):
    _media_or_404(request, game_id, name, write=True)
    caller = _job_caller(request)
    store.remove_media(game_id, name)
    return _reindex(request, game_id, caller)


@app.get("/api/games/{game_id}/media/{name}")
def get_media(request: Request, game_id: str, name: str):
    """播放原始錄音（支援拖曳進度，FileResponse 會處理 Range）。"""
    _, path = _media_or_404(request, game_id, name)
    return FileResponse(path, media_type=AUDIO_MIME.get(path.suffix.lower(), "application/octet-stream"))


@app.get("/api/games/{game_id}/media/{name}/transcript")
def get_transcript(request: Request, game_id: str, name: str):
    m, path = _media_or_404(request, game_id, name)
    result = cached_transcript(path)
    if result is None:
        raise HTTPException(409, "這個錄音還沒轉成文字")
    return {"name": m["name"], "label": m["label"], **result}


@app.get("/api/games/{game_id}/search")
def search(request: Request, game_id: str, q: str, k: int = 6):
    """檢索測試：不經過 Claude，直接看 RAG 找到哪些段落。"""
    _game_or_404(request, game_id)
    _too_long(q, 300, "搜尋內容")
    index = get_index(game_id, store.game_dir(game_id))
    if index is None:
        raise HTTPException(409, "索引尚未建立")
    return [{**h, "title": llm.chunk_title(h)} for h in index.search(q, k=min(k, 20))]


@app.get("/api/games/{game_id}/pages/{label}/{page}")
def get_page(request: Request, game_id: str, label: str, page: int):
    _game_or_404(request, game_id)
    for p in store.load_pages(game_id):
        if p["file"] == label and p["page"] == page:
            return p
    raise HTTPException(404, "找不到這一頁")


# ------------------------------------------------------------------ tutorial
@app.get("/api/games/{game_id}/tutorial")
def get_tutorial(request: Request, game_id: str):
    _game_or_404(request, game_id)
    return store.get_tutorial(game_id)


@app.post("/api/games/{game_id}/tutorial")
def regenerate_tutorial(request: Request, game_id: str):
    game = _game_or_404(request, game_id, write=True)
    if game["status"] != "ready":
        raise HTTPException(409, "規則書索引還沒完成")
    caller = _job_caller(request)
    store.set_tutorial(game_id, status="generating", error=None)
    jobs.enqueue("tutorial", game_id, caller)
    return store.get_tutorial(game_id)


class ExplainReq(BaseModel):
    step: int
    times: int = 1


@app.post("/api/games/{game_id}/tutorial/explain")
def explain(request: Request, game_id: str, req: ExplainReq):
    game = _game_or_404(request, game_id)
    steps = (store.get_tutorial(game_id).get("data") or {}).get("steps") or []
    if not 0 <= req.step < len(steps):
        raise HTTPException(400, "沒有這個步驟")
    caller = _answer_caller(request, game, "explain")

    def events():
        try:
            yield from llm.explain_stream(game, steps[req.step], min(max(req.times, 1), 9), caller)
        finally:
            caller.finish()

    return _sse(events())


# ------------------------------------------------------------------ 裁判問答
_sessions: "OrderedDict[str, llm.Session]" = OrderedDict()
MAX_SESSIONS = 200
SESSION_TTL = 6 * 3600
_sessions_lock = threading.Lock()


def _get_session(session_id: str | None, game_id: str, owner: str = "") -> tuple[str, llm.Session]:
    now = time.time()
    with _sessions_lock:
        for sid in [s for s, v in _sessions.items() if now - v.last_used > SESSION_TTL]:
            _sessions.pop(sid, None)
        found = _sessions.get(session_id) if session_id else None
        if found and found.game_id == game_id and found.owner == owner:
            _sessions.move_to_end(session_id)
            return session_id, found
        sid = uuid.uuid4().hex
        _sessions[sid] = session = llm.Session(game_id=game_id, owner=owner)
        while len(_sessions) > MAX_SESSIONS:
            _sessions.popitem(last=False)
        return sid, session


def _session_owner(request: Request) -> str:
    """訪客＋金鑰的指紋：換金鑰就開新對話，試用的對話不會接到自備金鑰上。"""
    if not config.PUBLIC:
        return ""
    return hashlib.sha256(f"{_visitor(request)}:{_own_key(request)}".encode()).hexdigest()


def _clean_match(match: dict | None) -> dict | None:
    """對局狀態會放進提示詞；公開模式只留認得的欄位並限制長度，免得被拿來塞大量文字。"""
    if not config.PUBLIC or not match:
        return match

    def num(v):
        return v if isinstance(v, int) and 0 <= v < 10_000 else 1

    players = match.get("players")
    entries = match.get("log")
    return {
        "players": [str(p)[:20] for p in players[:10]] if isinstance(players, list) else [],
        "current": num(match.get("current", 0)),
        "round": num(match.get("round", 1)),
        "log": [
            {"round": num(e.get("round")), "player": str(e.get("player", ""))[:20], "text": str(e.get("text", ""))[:100]}
            for e in (entries[-12:] if isinstance(entries, list) else [])
            if isinstance(e, dict)
        ],
    }


class ChatReq(BaseModel):
    game_id: str
    question: str
    session_id: str | None = None
    match: dict | None = None


@app.post("/api/chat")
def chat(request: Request, req: ChatReq):
    game = _game_or_404(request, req.game_id)
    if game["status"] != "ready":
        raise HTTPException(409, "規則書索引還沒完成")
    if not req.question.strip():
        raise HTTPException(400, "請輸入問題")
    _too_long(req.question, 300, "問題")
    sid, session = _get_session(req.session_id, req.game_id, _session_owner(request))
    if not session.lock.acquire(blocking=False):
        raise HTTPException(409, "上一個問題還在回答中")
    try:
        caller = _answer_caller(request, game, "judge")
    except BaseException:
        session.lock.release()
        raise

    def events():
        try:
            yield {"type": "session", "session_id": sid}
            yield from llm.judge_turn(session, game, req.question, _clean_match(req.match), caller)
        finally:
            session.lock.release()
            caller.finish()

    return _sse(events())


class FeedbackReq(BaseModel):
    game_id: str
    verdict: str  # ok | wrong
    question: str = ""
    answer: str = ""
    correction: str = ""
    session_id: str | None = None


@app.post("/api/feedback")
def feedback(request: Request, req: FeedbackReq):
    game = _game_or_404(request, req.game_id)
    if req.verdict not in ("ok", "wrong"):
        raise HTTPException(400, "verdict 必須是 ok 或 wrong")
    side = _side(request, game)
    if config.PUBLIC and sum(store.feedback_stats(req.game_id, side).values()) >= 200:
        return {"ok": True}  # 避免有人一直灌，把硬碟塞滿
    store.add_feedback(req.game_id, req.model_dump(exclude={"game_id"}), side)
    return {"ok": True}


# ------------------------------------------------------------------ 家規
class HouseRuleReq(BaseModel):
    text: str
    note: str = ""
    source: str = "manual"


class HouseRulePatch(BaseModel):
    text: str | None = None
    note: str | None = None
    enabled: bool | None = None


RULE_SOURCES = ("manual", "correction", "not_in_rulebook")


def _check_rule(text: str | None, note: str | None) -> None:
    """家規每一題都會放進提示詞，所以公開模式限制長度。"""
    _too_long(text or "", 200, "家規")
    _too_long(note or "", 400, "備註")


@app.get("/api/games/{game_id}/house_rules")
def list_house_rules(request: Request, game_id: str):
    game = _game_or_404(request, game_id)
    return store.list_house_rules(game_id, _side(request, game))


@app.post("/api/games/{game_id}/house_rules")
def add_house_rule(request: Request, game_id: str, req: HouseRuleReq):
    game = _game_or_404(request, game_id)
    side = _side(request, game)
    if not req.text.strip():
        raise HTTPException(400, "家規內容不能是空的")
    _check_rule(req.text, req.note)
    if config.PUBLIC and len(store.list_house_rules(game_id, side)) >= 20:
        raise HTTPException(400, "公開版每款遊戲最多 20 條家規，請先刪掉不用的")
    return store.add_house_rule(game_id, req.text, req.note, req.source if req.source in RULE_SOURCES else "manual", side)


@app.patch("/api/games/{game_id}/house_rules/{rule_id}")
def patch_house_rule(request: Request, game_id: str, rule_id: int, req: HouseRulePatch):
    game = _game_or_404(request, game_id)
    _check_rule(req.text, req.note)
    try:
        return store.update_house_rule(game_id, rule_id, _side(request, game), **req.model_dump())
    except KeyError:
        raise HTTPException(404, "找不到這條家規") from None


@app.delete("/api/games/{game_id}/house_rules/{rule_id}")
def delete_house_rule(request: Request, game_id: str, rule_id: int):
    game = _game_or_404(request, game_id)
    store.delete_house_rule(game_id, rule_id, _side(request, game))
    return {"ok": True}


@app.get("/api/games/{game_id}/house_rules/export", response_class=PlainTextResponse)
def export_house_rules(request: Request, game_id: str):
    game = _game_or_404(request, game_id)
    rules = store.list_house_rules(game_id, _side(request, game))
    lines = [f"《{game['name']}》本桌家規", ""]
    for r in rules:
        state = "" if r["enabled"] else "（停用）"
        lines.append(f"#{r['id']}{state} {r['text']}")
        if r.get("note"):
            lines.append(f"    備註：{r['note']}")
    return PlainTextResponse(
        "\n".join(lines) + "\n",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''house_rules_{game_id}.txt"},
    )

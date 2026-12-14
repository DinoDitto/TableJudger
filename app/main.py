"""TableJudger 後端 API（FastAPI）。"""

from __future__ import annotations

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

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import config, jobs, llm, store
from .ingest import IngestError, images_to_pdf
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
    jobs.start()
    if config.USE_EMBEDDINGS:
        # 向量模型連同 PyTorch 只用 CPU 時要載入半分鐘左右；一啟動就在背景先載，第一個問題才不用等。
        # 載入中有人查詢，會在 Embedder 的鎖上等它載完，不會重複載入。
        threading.Thread(target=_preload_embedder, name="embed-preload", daemon=True).start()
    yield


app = FastAPI(title="TableJudger", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=config.STATIC_DIR), name="static")


def _game_or_404(game_id: str) -> dict:
    try:
        return store.get_game(game_id)
    except KeyError:
        raise HTTPException(404, "找不到這款遊戲") from None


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
    html = (config.STATIC_DIR / "index.html").read_text(encoding="utf-8")
    css_v = int((config.STATIC_DIR / "style.css").stat().st_mtime)
    js_v = int((config.STATIC_DIR / "app.js").stat().st_mtime)
    html = html.replace("/static/style.css", f"/static/style.css?v={css_v}").replace(
        "/static/app.js", f"/static/app.js?v={js_v}"
    )
    return HTMLResponse(html, headers={"Cache-Control": "no-cache"})


@app.get("/api/health")
def health():
    return {
<<<<<<< HEAD
        "provider": llm.active_provider(),
        "model": llm.active_model(),
        "api_key_env": bool(
            os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN") or os.getenv("GEMINI_API_KEY")
        ),
=======
        "provider": config.PROVIDER,
        "model": config.MODEL,
        "api_key_env": config.API_KEY_SET,
>>>>>>> origin/main
        "embedding": Embedder.status(),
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


def _reindex(game_id: str) -> dict:
    store.update_game(game_id, status="indexing", status_detail="排隊中…", status_stage="queue", status_progress=None)
    jobs.enqueue("index", game_id)
    return store.get_game(game_id)


@app.get("/api/games")
def list_games():
    return store.list_games()


@app.post("/api/games")
async def create_game(name: str = Form(...), files: list[UploadFile] = File(...)):
    if not name.strip():
        raise HTTPException(400, "請輸入遊戲名稱")
    game = store.create_game(name)
    try:
        await _save_uploads(game["id"], files, need_rulebook=True)
    except HTTPException:
        store.delete_game(game["id"])
        raise
    return _reindex(game["id"])


@app.get("/api/games/{game_id}")
def get_game(game_id: str):
    game = _game_or_404(game_id)
    return {**game, "feedback": store.feedback_stats(game_id)}


@app.delete("/api/games/{game_id}")
def delete_game(game_id: str):
    _game_or_404(game_id)
    store.delete_game(game_id)
    return {"ok": True}


@app.post("/api/games/{game_id}/files")
async def add_files(game_id: str, files: list[UploadFile] = File(...)):
    game = _game_or_404(game_id)
    await _save_uploads(game_id, files, need_rulebook=not game["files"])
    return _reindex(game_id)


@app.delete("/api/games/{game_id}/files/{filename}")
def remove_file(game_id: str, filename: str):
    _game_or_404(game_id)
    store.remove_file(game_id, filename)
    return _reindex(game_id)


@app.post("/api/games/{game_id}/reindex")
def reindex(game_id: str):
    _game_or_404(game_id)
    return _reindex(game_id)


def _media_or_404(game_id: str, name: str) -> tuple[dict, Path]:
    game = _game_or_404(game_id)
    for m in game.get("media", []):
        if m["name"] == name:
            return m, store.media_path(game_id, name)
    raise HTTPException(404, "找不到這個錄音")


@app.delete("/api/games/{game_id}/media/{name}")
def remove_media(game_id: str, name: str):
    _media_or_404(game_id, name)
    store.remove_media(game_id, name)
    return _reindex(game_id)


@app.get("/api/games/{game_id}/media/{name}")
def get_media(game_id: str, name: str):
    """播放原始錄音（支援拖曳進度，FileResponse 會處理 Range）。"""
    _, path = _media_or_404(game_id, name)
    return FileResponse(path, media_type=AUDIO_MIME.get(path.suffix.lower(), "application/octet-stream"))


@app.get("/api/games/{game_id}/media/{name}/transcript")
def get_transcript(game_id: str, name: str):
    m, path = _media_or_404(game_id, name)
    result = cached_transcript(path)
    if result is None:
        raise HTTPException(409, "這個錄音還沒轉成文字")
    return {"name": m["name"], "label": m["label"], **result}


@app.get("/api/games/{game_id}/search")
def search(game_id: str, q: str, k: int = 6):
    """檢索測試：不經過 Claude，直接看 RAG 找到哪些段落。"""
    _game_or_404(game_id)
    index = get_index(game_id, store.game_dir(game_id))
    if index is None:
        raise HTTPException(409, "索引尚未建立")
    return [{**h, "title": llm.chunk_title(h)} for h in index.search(q, k=min(k, 20))]


@app.get("/api/games/{game_id}/pages/{label}/{page}")
def get_page(game_id: str, label: str, page: int):
    _game_or_404(game_id)
    for p in store.load_pages(game_id):
        if p["file"] == label and p["page"] == page:
            return p
    raise HTTPException(404, "找不到這一頁")


# ------------------------------------------------------------------ tutorial
@app.get("/api/games/{game_id}/tutorial")
def get_tutorial(game_id: str):
    _game_or_404(game_id)
    return store.get_tutorial(game_id)


@app.post("/api/games/{game_id}/tutorial")
def regenerate_tutorial(game_id: str):
    game = _game_or_404(game_id)
    if game["status"] != "ready":
        raise HTTPException(409, "規則書索引還沒完成")
    store.set_tutorial(game_id, status="generating", error=None)
    jobs.enqueue("tutorial", game_id)
    return store.get_tutorial(game_id)


class ExplainReq(BaseModel):
    step: int
    times: int = 1
    previous_text: str = ""


@app.post("/api/games/{game_id}/tutorial/explain")
def explain(game_id: str, req: ExplainReq):
    game = _game_or_404(game_id)
    data = store.get_tutorial(game_id).get("data") or {}
    if req.step == -1:
        intro = data.get("card_intro") or {}
        terms = [t for t in (data.get("terms") or []) if t.get("brief")]
        if not intro.get("say") and not terms:
            raise HTTPException(400, "沒有卡牌先修介紹內容")
        label = intro.get("label") or "卡牌與核心配件"
        summary_lines = [f"- {t['name']}（{t.get('category', '')}）：{t['brief']}" for t in terms[:12]]
        step_obj = {
            "title": f"認識{label}功能",
            "say": intro.get("say") or "先快速認識這款遊戲裡的主要卡牌與配件功能。",
            "extra": "\n".join(summary_lines),
            "refs": intro.get("refs") or [r for t in terms[:8] for r in (t.get("refs") or [])],
        }
        return _sse(llm.explain_stream(game, step_obj, req.times, req.previous_text))
    steps = data.get("steps") or []
    if not 0 <= req.step < len(steps):
        raise HTTPException(400, "沒有這個步驟")
    return _sse(llm.explain_stream(game, steps[req.step], req.times, req.previous_text))


# ------------------------------------------------------------------ 裁判問答
_sessions: "OrderedDict[str, llm.Session]" = OrderedDict()
MAX_SESSIONS = 200
SESSION_TTL = 6 * 3600


def _get_session(session_id: str | None, game_id: str) -> tuple[str, llm.Session]:
    now = time.time()
    for sid in [s for s, v in _sessions.items() if now - v.last_used > SESSION_TTL]:
        _sessions.pop(sid, None)
    if session_id and session_id in _sessions and _sessions[session_id].game_id == game_id:
        _sessions.move_to_end(session_id)
        return session_id, _sessions[session_id]
    sid = uuid.uuid4().hex
    _sessions[sid] = llm.Session(game_id=game_id)
    while len(_sessions) > MAX_SESSIONS:
        _sessions.popitem(last=False)
    return sid, _sessions[sid]


class ChatReq(BaseModel):
    game_id: str
    question: str
    session_id: str | None = None
    match: dict | None = None
    context: str | None = None


@app.post("/api/chat")
def chat(req: ChatReq):
    game = _game_or_404(req.game_id)
    if game["status"] != "ready":
        raise HTTPException(409, "規則書索引還沒完成")
    if not req.question.strip():
        raise HTTPException(400, "請輸入問題")
    sid, session = _get_session(req.session_id, req.game_id)
    if not session.lock.acquire(blocking=False):
        raise HTTPException(409, "上一個問題還在回答中")

    def events():
        try:
            yield {"type": "session", "session_id": sid}
            yield from llm.judge_turn(session, game, req.question, req.match, req.context)
        finally:
            session.lock.release()

    return _sse(events())


class FeedbackReq(BaseModel):
    game_id: str
    verdict: str  # ok | wrong
    question: str = ""
    answer: str = ""
    correction: str = ""
    session_id: str | None = None


@app.post("/api/feedback")
def feedback(req: FeedbackReq):
    _game_or_404(req.game_id)
    if req.verdict not in ("ok", "wrong"):
        raise HTTPException(400, "verdict 必須是 ok 或 wrong")
    store.add_feedback(req.game_id, req.model_dump(exclude={"game_id"}))
    return {"ok": True}


# ------------------------------------------------------------------ 家規
class HouseRuleReq(BaseModel):
    text: str
    note: str = ""
    overrides: str = ""
    group: str = "預設"
    source: str = "manual"


class HouseRulePatch(BaseModel):
    text: str | None = None
    note: str | None = None
    overrides: str | None = None
    group: str | None = None
    enabled: bool | None = None


class HouseRuleCheckReq(BaseModel):
    text: str


class HouseRuleGroupReq(BaseModel):
    group: str


class HouseRuleImportReq(BaseModel):
    text: str
    mode: str = "merge"  # merge | replace
    group: str = "預設"


def _parse_house_import(raw: str, default_group: str) -> list[dict]:
    s = raw.strip()
    if not s:
        return []
    if s.startswith("["):
        data = json.loads(s)
        if not isinstance(data, list):
            raise ValueError("JSON 格式必須是陣列")
        out = []
        for item in data:
            if isinstance(item, str) and item.strip():
                out.append({"text": item.strip(), "group": default_group})
            elif isinstance(item, dict) and str(item.get("text", "")).strip():
                out.append(
                    {
                        "text": str(item["text"]).strip(),
                        "note": str(item.get("note", "")).strip(),
                        "overrides": str(item.get("overrides", "")).strip(),
                        "group": str(item.get("group", "")).strip() or default_group,
                        "enabled": bool(item.get("enabled", True)),
                    }
                )
        return out

    entries: list[dict] = []
    cur: dict | None = None
    for line in s.splitlines():
        stripped = line.strip()
        if not stripped or re.fullmatch(r"《.+》本桌家規", stripped):
            continue
        if cur is not None:
            m_meta = re.match(r"^(備註|原規則|群組)\s*[:：]\s*(.+)$", stripped)
            if m_meta:
                key = {"備註": "note", "原規則": "overrides", "群組": "group"}[m_meta.group(1)]
                cur[key] = m_meta.group(2).strip()
                continue
        m_rule = re.match(r"^#\d+\s*(?:（停用）|\(停用\))?\s*(.+)$", stripped)
        if m_rule:
            cur = {
                "text": m_rule.group(1).strip(),
                "note": "",
                "overrides": "",
                "group": default_group,
                "enabled": "（停用）" not in stripped and "(停用)" not in stripped,
            }
            entries.append(cur)
            continue
        plain = re.sub(r"^(?:[-*•]+|\d+[.)、])\s*", "", stripped).strip()
        if plain:
            cur = {"text": plain, "note": "", "overrides": "", "group": default_group, "enabled": True}
            entries.append(cur)
    return entries


@app.get("/api/games/{game_id}/house_rules")
def list_house_rules(game_id: str):
    _game_or_404(game_id)
    return store.list_house_rules(game_id)


@app.post("/api/games/{game_id}/house_rules")
def add_house_rule(game_id: str, req: HouseRuleReq):
    _game_or_404(game_id)
    if not req.text.strip():
        raise HTTPException(400, "家規內容不能是空的")
    return store.add_house_rule(
        game_id,
        req.text,
        req.note,
        req.source,
        overrides=req.overrides,
        group=req.group,
    )


@app.post("/api/games/{game_id}/house_rules/check")
def check_house_rule(game_id: str, req: HouseRuleCheckReq):
    game = _game_or_404(game_id)
    if not req.text.strip():
        raise HTTPException(400, "請先輸入家規內容")
    return llm.check_house_rule(game, req.text, store.list_house_rules(game_id))


@app.post("/api/games/{game_id}/house_rules/group")
def activate_house_group(game_id: str, req: HouseRuleGroupReq):
    _game_or_404(game_id)
    return store.activate_house_group(game_id, req.group.strip() or "預設")


@app.post("/api/games/{game_id}/house_rules/import")
def import_house_rules(game_id: str, req: HouseRuleImportReq):
    _game_or_404(game_id)
    if req.mode not in ("merge", "replace"):
        raise HTTPException(400, "mode 必須是 merge 或 replace")
    try:
        items = _parse_house_import(req.text, req.group.strip() or "預設")
    except Exception as e:
        raise HTTPException(400, f"無法解析匯入內容：{e}") from None
    if not items:
        raise HTTPException(400, "沒有偵測到可匯入的家規條目")
    if req.mode == "replace":
        for old in list(store.list_house_rules(game_id)):
            store.delete_house_rule(game_id, old["id"])
    existing = {(r["text"], (r.get("group") or "預設")) for r in store.list_house_rules(game_id)}
    added = []
    for item in items:
        key = (item["text"], item.get("group") or "預設")
        if key in existing:
            continue
        existing.add(key)
        added.append(
            store.add_house_rule(
                game_id,
                item["text"],
                item.get("note", ""),
                source="import",
                overrides=item.get("overrides", ""),
                group=item.get("group", "預設"),
                enabled=item.get("enabled", True),
            )
        )
    return {"added": len(added), "rules": store.list_house_rules(game_id)}


@app.patch("/api/games/{game_id}/house_rules/{rule_id}")
def patch_house_rule(game_id: str, rule_id: int, req: HouseRulePatch):
    _game_or_404(game_id)
    if req.text is not None and not req.text.strip():
        raise HTTPException(400, "家規內容不能是空的")
    try:
        return store.update_house_rule(game_id, rule_id, **req.model_dump())
    except KeyError:
        raise HTTPException(404, "找不到這條家規") from None


@app.delete("/api/games/{game_id}/house_rules/{rule_id}")
def delete_house_rule(game_id: str, rule_id: int):
    _game_or_404(game_id)
    store.delete_house_rule(game_id, rule_id)
    return {"ok": True}


@app.get("/api/games/{game_id}/house_rules/export", response_class=PlainTextResponse)
def export_house_rules(game_id: str):
    game = _game_or_404(game_id)
    rules = store.list_house_rules(game_id)
    lines = [f"《{game['name']}》本桌家規", ""]
    for r in rules:
        state = "" if r["enabled"] else "（停用）"
        lines.append(f"#{r['id']}{state} {r['text']}")
        if r.get("overrides"):
            lines.append(f"    原規則：{r['overrides']}")
        if (r.get("group") or "預設") != "預設":
            lines.append(f"    群組：{r['group']}")
        if r.get("note"):
            lines.append(f"    備註：{r['note']}")
    return PlainTextResponse(
        "\n".join(lines) + "\n",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''house_rules_{game_id}.txt"},
    )

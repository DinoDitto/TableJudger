"""背景工作：建立索引（PDF 解析 → 切塊 → 向量）以及產生 5 分鐘教學。

一次只跑一個工作，避免同時載入多份向量模型把記憶體吃光。
"""

from __future__ import annotations

import hashlib
import logging
import queue
import threading
from pathlib import Path

from . import llm, store

PROVIDER_NAME = {"gemini": "Gemini", "claude": "Claude"}[llm.PROVIDER]
from .ingest import IngestError, ingest_pdf, render_page_image
from .retrieval import GameIndex, drop_index
from .transcribe import chunk_transcript, transcribe

log = logging.getLogger(__name__)


def _throttled(fn, step: float = 0.05):
    """進度每前進 5% 才更新一次，避免頻繁寫檔。"""
    last = [-1.0]

    def call(p: float):
        if p - last[0] >= step or p >= 1.0:
            last[0] = p
            fn(p)

    return call


_jobs: "queue.Queue[tuple[str, str]]" = queue.Queue()
_pending: set[tuple[str, str]] = set()
_pending_lock = threading.Lock()


def enqueue(kind: str, game_id: str) -> None:
    key = (kind, game_id)
    with _pending_lock:
        if key in _pending:
            return
        _pending.add(key)
    _jobs.put(key)


def _worker() -> None:
    while True:
        kind, game_id = _jobs.get()
        with _pending_lock:
            _pending.discard((kind, game_id))
        try:
            if kind == "index":
                run_index(game_id)
            elif kind == "tutorial":
                run_tutorial(game_id)
        except KeyError:
            pass  # 遊戲已被刪除
        except Exception:  # noqa: BLE001
            log.exception("job %s %s crashed", kind, game_id)


def start() -> None:
    threading.Thread(target=_worker, name="tj-jobs", daemon=True).start()
    # 伺服器重啟時，把上次中斷的工作接著做完
    for g in store.list_games():
        if g["status"] == "indexing":
            enqueue("index", g["id"])
        elif store.get_tutorial(g["id"]).get("status") == "generating":
            enqueue("tutorial", g["id"])


def run_index(game_id: str) -> None:
    meta = store.get_game(game_id)
    gdir = store.game_dir(game_id)

    def status(detail: str):
        store.update_game(game_id, status="indexing", status_detail=detail, error=None)

    def ocr(pdf_path: Path, page_no: int) -> str:
        """沒有文字層的頁面交給模型看圖辨識；結果依檔案內容雜湊快取，重建索引不會重複付費。"""
        digest = hashlib.sha1(pdf_path.read_bytes()).hexdigest()[:16]
        cache = gdir / "ocr" / f"{digest}_p{page_no}.txt"
        if cache.exists():
            return cache.read_text(encoding="utf-8")
        status(f"用 {PROVIDER_NAME} 辨識圖片文字：{pdf_path.name} 第 {page_no} 頁")
        try:
            text = llm.ocr_page(render_page_image(pdf_path, page_no), pdf_path.stem, page_no)
        except llm.TurnError as e:
            raise IngestError(f"{pdf_path.name} 第 {page_no} 頁是圖片，需要 {PROVIDER_NAME} 辨識文字，但失敗了：{e}") from e
        cache.parent.mkdir(exist_ok=True)
        cache.write_text(text, encoding="utf-8")
        return text

    try:
        all_pages, all_chunks, files = [], [], []
        for i, f in enumerate(meta["files"]):
            status(f"解析 PDF：{f['name']}")
            pages, chunks = ingest_pdf(gdir / "files" / f["name"], f["label"], i, ocr=ocr)
            all_pages += [{"file": p.file, "page": p.page, "text": p.text, "ocr": p.needs_ocr} for p in pages]
            all_chunks += chunks
            files.append({**f, "pages": len(pages), "ocr_pages": sum(p.needs_ocr for p in pages)})
        if not all_chunks:
            raise IngestError("還沒有上傳規則書。")

        media = []
        for j, m in enumerate(meta.get("media", [])):
            entry = {**m, "error": None}
            status(f"教學錄音轉文字：{m['name']}（載入語音模型）")
            try:
                result = transcribe(
                    store.media_path(game_id, m["name"]),
                    progress=_throttled(lambda p, name=m["name"]: status(f"教學錄音轉文字：{name} {p:.0%}")),
                )
                all_chunks += chunk_transcript(result, m["label"], j)
                entry.update(duration=result["duration"], segments=len(result["segments"]))
            except Exception as e:  # noqa: BLE001 - 錄音失敗不影響規則書
                log.exception("transcription failed")
                entry["error"] = f"{type(e).__name__}: {e}"
            media.append(entry)

        status("載入向量模型（第一次會下載，請稍候）…")
        store.save_pages(game_id, all_pages)
        index = GameIndex.build(
            gdir,
            all_chunks,
            progress=lambda done, total: status(f"計算向量 {done}/{total}"),
        )
        drop_index(game_id)
        store.update_game(
            game_id,
            files=files,
            media=media,
            status="ready",
            status_detail="" if index.embeddings is not None else "向量模型無法使用，目前只用關鍵字檢索",
            chunk_count=len(all_chunks),
            page_count=len(all_pages),
            embed_model=index.embed_model,
        )
        # 規則書變了，教學也要重做
        store.set_tutorial(game_id, status="generating", error=None)
        enqueue("tutorial", game_id)
    except IngestError as e:
        store.update_game(game_id, status="error", status_detail="", error=str(e))
    except Exception as e:  # noqa: BLE001
        log.exception("indexing failed")
        store.update_game(game_id, status="error", status_detail="", error=f"{type(e).__name__}: {e}")


def run_tutorial(game_id: str) -> None:
    game = store.get_game(game_id)
    store.set_tutorial(game_id, status="generating", error=None)
    try:
        data = llm.generate_tutorial(game)
        store.set_tutorial(game_id, status="ready", data=data, error=None)
    except llm.TurnError as e:
        store.set_tutorial(game_id, status="error", error=str(e))
    except Exception as e:  # noqa: BLE001
        log.exception("tutorial failed")
        store.set_tutorial(game_id, status="error", error=f"{type(e).__name__}: {e}")

"""背景工作：建立索引（PDF 解析 → 切塊 → 向量）以及產生 5 分鐘教學。

一次只跑一個工作，避免同時載入多份向量模型把記憶體吃光。
"""

from __future__ import annotations

import hashlib
import logging
import queue
import threading
import time
from pathlib import Path

import pymupdf

from . import config, llm, store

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


# caller 帶著玩家自備的金鑰，只放在記憶體；重啟後就沒了，要請玩家按重試
_jobs: "queue.Queue[tuple[str, str, llm.Caller]]" = queue.Queue()
_pending: set[tuple[str, str]] = set()
_pending_lock = threading.Lock()


def is_full() -> bool:
    return config.PUBLIC and _jobs.qsize() >= config.PUBLIC_MAX_JOBS


def enqueue(kind: str, game_id: str, caller: llm.Caller = llm.LOCAL) -> None:
    key = (kind, game_id)
    with _pending_lock:
        if key in _pending:
            return
        _pending.add(key)
    _jobs.put((kind, game_id, caller))


def _worker() -> None:
    while True:
        kind, game_id, caller = _jobs.get()
        with _pending_lock:
            _pending.discard((kind, game_id))
        try:
            if kind == "index":
                run_index(game_id, caller)
            elif kind == "tutorial":
                run_tutorial(game_id, caller)
        except KeyError:
            pass  # 遊戲已被刪除
        except Exception:  # noqa: BLE001
            log.exception("job %s %s crashed", kind, game_id)
        finally:
            del caller  # 等下一件工作的時候不要一直留著金鑰


def _purge_loop() -> None:
    while True:
        try:
            for game_id in store.purge_expired(config.PUBLIC_KEEP_DAYS * 86400):
                drop_index(game_id)
                log.info("Expired game %s removed", game_id)
        except Exception:  # noqa: BLE001
            log.exception("purge failed")
        time.sleep(3600)


RESTARTED = "伺服器剛才重新啟動，工作中斷了，請再試一次。"


def _internal_error(e: Exception) -> str:
    """公開模式不把程式內部的錯誤細節給玩家看（完整內容在 log）。"""
    return "處理時發生錯誤，請再試一次。" if config.PUBLIC else f"{type(e).__name__}: {e}"


def start() -> None:
    threading.Thread(target=_worker, name="tj-jobs", daemon=True).start()
    if config.PUBLIC:
        threading.Thread(target=_purge_loop, name="tj-purge", daemon=True).start()
    # 伺服器重啟時，把上次中斷的工作接著做完
    for g in store.list_games():
        if config.PUBLIC:  # 金鑰沒有存檔，沒辦法替玩家接著做
            if g["status"] == "indexing":
                store.update_game(
                    g["id"], status="error", status_detail="", status_stage=None, status_progress=None, error=RESTARTED
                )
            elif store.get_tutorial(g["id"]).get("status") == "generating":
                store.set_tutorial(g["id"], status="error", error=RESTARTED)
            continue
        if g["status"] == "indexing":
            enqueue("index", g["id"])
        elif store.get_tutorial(g["id"]).get("status") == "generating":
            enqueue("tutorial", g["id"])


def run_index(game_id: str, caller: llm.Caller = llm.LOCAL) -> None:
    meta = store.get_game(game_id)
    gdir = store.game_dir(game_id)

    def status(detail: str, stage: str, progress: float | None = None):
        """stage：pdf／ocr／audio／embed，前端依此畫進度步驟；progress 是 0～1，不知道進度時為 None。"""
        if progress is not None:
            progress = round(min(max(progress, 0.0), 1.0), 3)
        store.update_game(
            game_id, status="indexing", status_detail=detail, status_stage=stage, status_progress=progress, error=None
        )

    page_counts: dict[Path, int] = {}

    def ocr(pdf_path: Path, page_no: int) -> str:
        """沒有文字層的頁面交給模型看圖辨識；結果依檔案內容雜湊快取，重建索引不會重複付費。"""
        digest = hashlib.sha1(pdf_path.read_bytes()).hexdigest()[:16]
        cache = gdir / "ocr" / f"{digest}_p{page_no}.txt"
        if cache.exists():
            return cache.read_text(encoding="utf-8")
        if pdf_path not in page_counts:
            with pymupdf.open(pdf_path) as doc:
                page_counts[pdf_path] = doc.page_count
        total = page_counts[pdf_path]
        status(f"用 {PROVIDER_NAME} 辨識圖片文字：{pdf_path.name} 第 {page_no}/{total} 頁", "ocr", (page_no - 1) / total)
        try:
            text = llm.ocr_page(render_page_image(pdf_path, page_no), pdf_path.stem, page_no, caller)
        except llm.TurnError as e:
            raise IngestError(f"{pdf_path.name} 第 {page_no} 頁是圖片，需要 {PROVIDER_NAME} 辨識文字，但失敗了：{e}") from e
        cache.parent.mkdir(exist_ok=True)
        cache.write_text(text, encoding="utf-8")
        return text

    try:
        all_pages, all_chunks, files = [], [], []
        n_files = len(meta["files"])
        for i, f in enumerate(meta["files"]):
            status(f"解析 PDF：{f['name']}", "pdf", i / n_files if n_files > 1 else None)
            pages, chunks = ingest_pdf(gdir / "files" / f["name"], f["label"], i, ocr=ocr)
            all_pages += [{"file": p.file, "page": p.page, "text": p.text, "ocr": p.needs_ocr} for p in pages]
            all_chunks += chunks
            files.append({**f, "pages": len(pages), "ocr_pages": sum(p.needs_ocr for p in pages)})
        if not all_chunks:
            raise IngestError("還沒有上傳規則書。")

        media = []
        n_media = len(meta.get("media", []))
        for j, m in enumerate(meta.get("media", [])):
            entry = {**m, "error": None}
            # 進度條是所有錄音合起來的進度；文字顯示目前這一段
            count = f"（第 {j + 1}/{n_media} 段）" if n_media > 1 else ""
            status(f"教學錄音轉文字：{m['name']}{count}（載入語音模型）", "audio", j / n_media)
            try:
                result = transcribe(
                    store.media_path(game_id, m["name"]),
                    progress=_throttled(
                        lambda p, name=m["name"], j=j, count=count: status(
                            f"教學錄音轉文字：{name}{count} {p:.0%}", "audio", (j + p) / n_media
                        )
                    ),
                )
                all_chunks += chunk_transcript(result, m["label"], j)
                entry.update(duration=result["duration"], segments=len(result["segments"]))
            except Exception as e:  # noqa: BLE001 - 錄音失敗不影響規則書
                log.exception("transcription failed")
                entry["error"] = f"{type(e).__name__}: {e}"
            media.append(entry)

        status("載入向量模型（第一次會下載，請稍候）…", "embed")
        store.save_pages(game_id, all_pages)
        index = GameIndex.build(
            gdir,
            all_chunks,
            progress=lambda done, total: status(f"計算向量 {done}/{total}", "embed", done / total if total else None),
        )
        drop_index(game_id)
        store.update_game(
            game_id,
            files=files,
            media=media,
            status="ready",
            status_stage=None,
            status_progress=None,
            status_detail="" if index.embeddings is not None else "向量模型無法使用，目前只用關鍵字檢索",
            chunk_count=len(all_chunks),
            page_count=len(all_pages),
            embed_model=index.embed_model,
        )
        # 規則書變了，教學也要重做
        store.set_tutorial(game_id, status="generating", error=None)
        enqueue("tutorial", game_id, caller)
    except IngestError as e:
        store.update_game(game_id, status="error", status_detail="", status_stage=None, status_progress=None, error=str(e))
    except Exception as e:  # noqa: BLE001
        log.exception("indexing failed")
        store.update_game(
            game_id,
            status="error",
            status_detail="",
            status_stage=None,
            status_progress=None,
            error=_internal_error(e),
        )


def run_tutorial(game_id: str, caller: llm.Caller = llm.LOCAL) -> None:
    game = store.get_game(game_id)
    store.set_tutorial(game_id, status="generating", error=None)
    try:
        data = llm.generate_tutorial(game, caller)
        store.set_tutorial(game_id, status="ready", data=data, error=None)
    except llm.TurnError as e:
        store.set_tutorial(game_id, status="error", error=str(e))
    except Exception as e:  # noqa: BLE001
        log.exception("tutorial failed")
        store.set_tutorial(game_id, status="error", error=_internal_error(e))

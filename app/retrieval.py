"""混合檢索：本地向量模型（語意）+ BM25（關鍵字），用 RRF 融合排名。

規則書通常只有幾百個切塊，所以直接用 numpy 算 cosine，不需要向量資料庫。
向量模型載入失敗時（沒裝 torch、模型下載失敗）會自動退回純 BM25。
"""

from __future__ import annotations

import json
import logging
import math
import re
import threading
from collections import Counter
from pathlib import Path

import jieba
import numpy as np

from . import config

log = logging.getLogger(__name__)
jieba.setLogLevel(logging.WARNING)

_TOKEN_OK = re.compile(r"[\w一-鿿]")


def tokenize(text: str) -> list[str]:
    return [t for t in jieba.lcut_for_search(text.lower()) if _TOKEN_OK.search(t)]


def chunk_search_text(chunk: dict) -> str:
    """檢索用的文字：章節標題 + 內文。"""
    return f"{chunk['section']}\n{chunk['text']}" if chunk.get("section") else chunk["text"]


class BM25:
    """BM25，IDF 用 Lucene 的 log(1 + (N-n+0.5)/(n+0.5))，永遠為正。

    規則書常常只有十幾個段落，經典 BM25Okapi 的 IDF 在「一半以上段落都有的詞」會變成 0 或負數，
    小規則書會整個搜不到東西，所以自己實作。分數 > 0 代表段落至少含一個查詢詞。
    """

    def __init__(self, docs: list[list[str]], k1: float = 1.5, b: float = 0.75):
        self.k1, self.b = k1, b
        self.tfs = [Counter(d) for d in docs]
        lens = np.array([len(d) for d in docs], dtype=np.float32)
        avgdl = float(lens.mean()) if len(docs) else 1.0
        self.norm = k1 * (1 - b + b * lens / (avgdl or 1.0))
        n_docs = len(docs)
        df = Counter(t for tf in self.tfs for t in tf)
        self.idf = {t: math.log(1 + (n_docs - n + 0.5) / (n + 0.5)) for t, n in df.items()}

    def scores(self, query: list[str]) -> np.ndarray:
        s = np.zeros(len(self.tfs), dtype=np.float32)
        for t in set(query):
            idf = self.idf.get(t)
            if idf is None:
                continue
            f = np.array([tf.get(t, 0) for tf in self.tfs], dtype=np.float32)
            s += idf * f * (self.k1 + 1) / (f + self.norm)
        return s


class Embedder:
    """延遲載入的 sentence-transformers 模型（整個程式共用一份）。"""

    _lock = threading.Lock()
    _encode_lock = threading.Lock()  # 同一個模型不能同時給多個執行緒用（Mac 的 GPU 尤其會當掉）
    _model = None
    _failed: str | None = None

    @classmethod
    def status(cls) -> dict:
        return {
            "enabled": config.USE_EMBEDDINGS,
            "model": config.EMBED_MODEL,
            "loaded": cls._model is not None,
            "error": cls._failed,
        }

    @classmethod
    def get(cls):
        if not config.USE_EMBEDDINGS or cls._failed:
            return None
        with cls._lock:
            if cls._model is None:
                try:
                    from sentence_transformers import SentenceTransformer

                    log.info("Loading embedding model %s ...", config.EMBED_MODEL)
                    cls._model = SentenceTransformer(config.EMBED_MODEL, device=config.EMBED_DEVICE)
                except Exception as e:  # noqa: BLE001 - 任何失敗都退回 BM25
                    cls._failed = f"{type(e).__name__}: {e}"
                    log.warning("Embedding model unavailable, falling back to BM25 only: %s", cls._failed)
                    return None
            return cls._model

    @classmethod
    def encode(cls, texts: list[str], query: bool = False, progress=None) -> np.ndarray | None:
        model = cls.get()
        if model is None:
            return None
        if query and config.EMBED_QUERY_PREFIX:
            texts = [config.EMBED_QUERY_PREFIX + t for t in texts]
        out = []
        batch = 16
        for i in range(0, len(texts), batch):
            with cls._encode_lock:  # 每批放開一次，建索引時別人的提問才插得進來
                vecs = model.encode(texts[i : i + batch], normalize_embeddings=True, convert_to_numpy=True)
            out.append(vecs.astype(np.float32))
            if progress:
                progress(min(i + batch, len(texts)), len(texts))
        return np.vstack(out)


class GameIndex:
    def __init__(self, chunks: list[dict], embeddings: np.ndarray | None, embed_model: str | None):
        self.chunks = chunks
        self.embeddings = embeddings
        self.embed_model = embed_model
        self.bm25 = BM25([tokenize(chunk_search_text(c)) for c in chunks]) if chunks else None

    # ---------- 建立 / 讀寫 ----------
    @staticmethod
    def build(game_dir: Path, chunks: list[dict], progress=None) -> "GameIndex":
        emb = Embedder.encode([chunk_search_text(c) for c in chunks], progress=progress) if chunks else None
        (game_dir / "chunks.json").write_text(json.dumps(chunks, ensure_ascii=False), encoding="utf-8")
        emb_path = game_dir / "embeddings.npy"
        if emb is not None:
            np.save(emb_path, emb)
            (game_dir / "embed_model.txt").write_text(config.EMBED_MODEL, encoding="utf-8")
        elif emb_path.exists():
            emb_path.unlink()
        return GameIndex(chunks, emb, config.EMBED_MODEL if emb is not None else None)

    @staticmethod
    def load(game_dir: Path) -> "GameIndex":
        chunks = json.loads((game_dir / "chunks.json").read_text(encoding="utf-8"))
        emb, model_name = None, None
        if (game_dir / "embeddings.npy").exists():
            emb = np.load(game_dir / "embeddings.npy")
            model_name = (game_dir / "embed_model.txt").read_text(encoding="utf-8").strip()
            if model_name != config.EMBED_MODEL:
                log.warning(
                    "Index was built with %s but TJ_EMBED_MODEL is %s; using BM25 only until re-index.",
                    model_name,
                    config.EMBED_MODEL,
                )
                emb, model_name = None, None
        return GameIndex(chunks, emb, model_name)

    # ---------- 檢索 ----------
    def search(self, query: str, k: int | None = None, pool: int = 30) -> list[dict]:
        k = k or config.TOP_K
        if not self.chunks or not query.strip():
            return []
        rankings: list[list[int]] = []

        if self.bm25 is not None:
            scores = self.bm25.scores(tokenize(query))
            order = np.argsort(-scores)[:pool]
            rankings.append([int(i) for i in order if scores[i] > 0])

        if self.embeddings is not None:
            q = Embedder.encode([query], query=True)
            if q is not None:
                sims = self.embeddings @ q[0]
                rankings.append([int(i) for i in np.argsort(-sims)[:pool]])

        # Reciprocal Rank Fusion
        fused: dict[int, float] = {}
        for ranking in rankings:
            for rank, idx in enumerate(ranking):
                fused[idx] = fused.get(idx, 0.0) + 1.0 / (60 + rank)
        best = sorted(fused, key=fused.get, reverse=True)[:k]
        return [{**self.chunks[i], "score": round(fused[i], 5)} for i in best]


# 已載入索引的快取：game_id -> (chunks.json mtime, GameIndex)
_cache: dict[str, tuple[float, GameIndex]] = {}
_cache_lock = threading.Lock()


def get_index(game_id: str, game_dir: Path) -> GameIndex | None:
    path = game_dir / "chunks.json"
    if not path.exists():
        return None
    mtime = path.stat().st_mtime
    with _cache_lock:
        hit = _cache.get(game_id)
        if hit and hit[0] == mtime:
            return hit[1]
        idx = GameIndex.load(game_dir)
        _cache[game_id] = (mtime, idx)
        return idx


def drop_index(game_id: str) -> None:
    with _cache_lock:
        _cache.pop(game_id, None)

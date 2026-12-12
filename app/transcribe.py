"""教學錄音 → 逐字稿。用本機 faster-whisper（音檔不會上傳），輸出繁體中文並附時間戳。

- 有 NVIDIA 顯卡：`uv sync --extra gpu` 安裝 CUDA 函式庫後自動用 GPU（70 分鐘錄音約 3–4 分鐘）。
- 沒有顯卡：自動改用 CPU（int8），會慢很多。
- 結果依音檔內容雜湊快取在 data/cache/transcripts/，重建索引或換遊戲都不必重轉。
"""

from __future__ import annotations

import gc
import hashlib
import json
import logging
import os
import re
import site
import sys
import threading
from collections.abc import Callable
from pathlib import Path

import numpy as np

from . import config

log = logging.getLogger(__name__)

SAMPLE_RATE = 16000


def _add_cuda_dll_dirs() -> None:
    """Windows：讓 CTranslate2 找得到 pip 安裝的 cuBLAS / cuDNN。"""
    if sys.platform != "win32":
        return
    for base in site.getsitepackages():
        for sub in ("nvidia/cublas/bin", "nvidia/cudnn/bin"):
            d = Path(base) / sub
            if d.is_dir() and str(d) not in os.environ.get("PATH", ""):
                os.add_dll_directory(str(d))
                os.environ["PATH"] = str(d) + os.pathsep + os.environ.get("PATH", "")


def decode_audio(path: Path) -> np.ndarray:
    """任何 PyAV 讀得了的音檔（m4a、mp3、wav…）→ 16kHz 單聲道 float32。"""
    import av

    resampler = av.audio.resampler.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
    out: list[np.ndarray] = []
    with av.open(str(path)) as container:
        for frame in container.decode(container.streams.audio[0]):
            out += [f.to_ndarray().reshape(-1) for f in resampler.resample(frame)]
        out += [f.to_ndarray().reshape(-1) for f in resampler.resample(None)]
    if not out:
        raise ValueError("音檔沒有聲音內容")
    return np.concatenate(out).astype(np.float32) / 32768.0


class _Whisper:
    lock = threading.Lock()
    model = None
    device = None

    @classmethod
    def load(cls, force_cpu: bool = False):
        from faster_whisper import BatchedInferencePipeline, WhisperModel

        if cls.model is not None and not (force_cpu and cls.device == "cuda"):
            return cls.model
        cls.release()
        want = "cpu" if force_cpu else config.WHISPER_DEVICE
        if want in ("auto", "cuda"):
            _add_cuda_dll_dirs()
            try:
                import ctranslate2

                if ctranslate2.get_cuda_device_count() > 0:
                    m = WhisperModel(config.WHISPER_MODEL, device="cuda", compute_type="float16")
                    cls.model, cls.device = BatchedInferencePipeline(model=m), "cuda"
                    return cls.model
            except Exception as e:  # noqa: BLE001
                log.warning("Whisper on CUDA unavailable (%s), using CPU", e)
        m = WhisperModel(config.WHISPER_MODEL, device="cpu", compute_type="int8")
        cls.model, cls.device = BatchedInferencePipeline(model=m), "cpu"
        return cls.model

    @classmethod
    def release(cls):
        """轉完就釋放顯示卡記憶體。"""
        cls.model = None
        cls.device = None
        gc.collect()


# 參數改了就換版本號，讓舊快取自動失效
_CACHE_VERSION = "v2"


def _cache_path(digest: str) -> Path:
    return config.DATA_DIR / "cache" / "transcripts" / f"{digest}_{_CACHE_VERSION}.json"


def file_digest(path: Path) -> str:
    return hashlib.sha1(path.read_bytes()).hexdigest()[:16]


_REPEAT_RE = re.compile(r"(.{2,15}?)(?:[\s，,、。]*\1){3,}")


def clean_text(text: str) -> str:
    """Whisper 在吵雜段落常把同一句重複很多次：「塞回這個對 塞回這個對 …」→ 留一次。"""
    text = _REPEAT_RE.sub(r"\1", text.strip())
    return text.rstrip("\ufffd").strip()


def _looks_hallucinated(text: str) -> bool:
    if len(text) < 20:
        return False
    return len(set(text)) / len(text) < 0.15


def _postprocess(result: dict) -> dict:
    """讀取時再清一次：同一句連續出現超過兩次（吵雜段落的幻覺）只留兩次。不必重跑 Whisper。"""
    out, run = [], 0
    for seg in result["segments"]:
        run = run + 1 if out and seg["text"] == out[-1]["text"] else 1
        if run <= 2:
            out.append(seg)
    return {**result, "segments": out}


def _is_oom(e: Exception) -> bool:
    return "out of memory" in str(e).lower()


def transcribe(path: Path, progress: Callable[[float], None] | None = None) -> dict:
    """回傳 {"duration": 秒, "segments": [{"start", "end", "text"}], "model", "device"}。

    不給 initial_prompt：批次模式會把提示詞套到每個 30 秒區塊，遇到吵雜段落就整句照抄提示詞。
    錯字（例如「洗魂卡」）留給 Claude 對照規則書更正。
    """
    digest = file_digest(path)
    cache = _cache_path(digest)
    if cache.exists():
        return _postprocess(json.loads(cache.read_text(encoding="utf-8")))

    import opencc

    to_trad = opencc.OpenCC("s2twp")
    audio = decode_audio(path)
    duration = len(audio) / SAMPLE_RATE

    def run(force_cpu: bool, batch_size: int):
        model = _Whisper.load(force_cpu)
        segs, _info = model.transcribe(
            audio,
            language="zh",
            batch_size=batch_size,
            vad_filter=True,
            beam_size=5,
            without_timestamps=False,  # 句子級時間戳，引用時能跳到準確的時間點
        )
        out = []
        for s in segs:
            text = clean_text(to_trad.convert(s.text))
            if text and not _looks_hallucinated(text):
                out.append({"start": round(s.start, 1), "end": round(s.end, 1), "text": text})
            if progress and duration:
                progress(min(s.end / duration, 1.0))
        return out

    with _Whisper.lock:
        # 6GB 顯卡在 batch 4 + beam 5 剛好夠；不夠就縮小批次，再不行改用 CPU
        attempts = [(False, 4), (False, 1), (True, 4)]
        for n, (force_cpu, batch_size) in enumerate(attempts):
            try:
                segments = run(force_cpu, batch_size)
                break
            except RuntimeError as e:
                last = n == len(attempts) - 1
                if last or _Whisper.device != "cuda":
                    raise
                log.warning("Whisper on %s batch=%d failed (%s), retrying", _Whisper.device, batch_size, e)
                if not _is_oom(e):  # CUDA 函式庫問題：直接改用 CPU
                    _Whisper.release()
                    segments = run(True, 4)
                    break
        device = _Whisper.device
        _Whisper.release()

    result = {"duration": round(duration, 1), "segments": segments, "model": config.WHISPER_MODEL, "device": device}
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    return _postprocess(result)


def cached_transcript(path: Path) -> dict | None:
    """只讀快取，不會啟動 Whisper（給 API 與教學生成用）。"""
    if not path.exists():
        return None
    cache = _cache_path(file_digest(path))
    return _postprocess(json.loads(cache.read_text(encoding="utf-8"))) if cache.exists() else None


def fmt_time(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def chunk_transcript(result: dict, label: str, file_index: int, limit: int | None = None) -> list[dict]:
    """把逐字稿切成約 limit 字的時間窗，每塊記錄開始時間，作為檢索段落。"""
    limit = limit or config.CHUNK_CHARS
    chunks, buf, start = [], [], None
    for seg in result["segments"]:
        if start is None:
            start = seg["start"]
        buf.append(seg["text"])
        if sum(len(t) for t in buf) >= limit:
            chunks.append(_audio_chunk(label, file_index, start, buf, len(chunks)))
            buf, start = [], None
    if buf:
        chunks.append(_audio_chunk(label, file_index, start, buf, len(chunks)))
    return chunks


def _audio_chunk(label: str, file_index: int, start: float, texts: list[str], n: int) -> dict:
    return {
        "id": f"a{file_index}-{int(start)}-{n}",
        "kind": "audio",
        "file_index": file_index,
        "file": label,
        "page": None,
        "start": start,
        "section": f"教學錄音 {fmt_time(start)}",
        "text": "\n".join(texts),
    }


def transcript_text(result: dict, label: str, every: float = 60.0) -> str:
    """給 Claude 讀的逐字稿：大約每分鐘標一次「[檔名 mm:ss]」，方便引用時間點。"""
    lines, last_mark = [], -every
    for seg in result["segments"]:
        if seg["start"] - last_mark >= every:
            lines.append(f"\n[{label} {fmt_time(seg['start'])}]")
            last_mark = seg["start"]
        lines.append(seg["text"])
    return "\n".join(lines).strip()

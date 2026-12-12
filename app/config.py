"""集中管理設定。所有值都可以用環境變數或 .env 覆寫。"""

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

DATA_DIR = Path(os.getenv("TJ_DATA_DIR", str(ROOT / "data")))
GAMES_DIR = DATA_DIR / "games"
STATIC_DIR = ROOT / "static"

# --- LLM ---
PROVIDER = os.getenv("TJ_PROVIDER", "auto").strip().lower()  # auto / claude / gemini
MODEL = os.getenv("TJ_MODEL", "claude-opus-5-5")
GEMINI_MODEL = os.getenv("TJ_GEMINI_MODEL", "gemini-2.5-flash")
# effort 控制思考深度、延遲與成本：low / medium / high / xhigh / max
EFFORT_JUDGE = os.getenv("TJ_EFFORT_JUDGE", "medium")
EFFORT_TUTORIAL = os.getenv("TJ_EFFORT_TUTORIAL", "medium")
EFFORT_EXPLAIN = os.getenv("TJ_EFFORT_EXPLAIN", "low")
EFFORT_OCR = os.getenv("TJ_EFFORT_OCR", "low")  # 掃描/拍照規則書的圖片文字辨識
# 單一回合內最多幾次 API 往返（每次搜尋規則書算一次）
MAX_TOOL_ROUNDS = int(os.getenv("TJ_MAX_TOOL_ROUNDS", "8"))
# 規則書全文上限（字元）。超過就不做全文教學生成，避免默默截斷。
MAX_FULLTEXT_CHARS = int(os.getenv("TJ_MAX_FULLTEXT_CHARS", "400000"))

# --- Retrieval ---
# 預設 bge-m3（多語、中文佳，約 2.2GB）。想要輕量可改 BAAI/bge-small-zh-v1.5（約 100MB）。
EMBED_MODEL = os.getenv("TJ_EMBED_MODEL", "BAAI/bge-m3")
EMBED_DEVICE = os.getenv("TJ_EMBED_DEVICE") or None  # None = 自動（有 CUDA 就用）
EMBED_QUERY_PREFIX = os.getenv("TJ_EMBED_QUERY_PREFIX", "")
# 設成 0 可完全停用向量檢索，只用 BM25
USE_EMBEDDINGS = os.getenv("TJ_USE_EMBEDDINGS", "1") != "0"
TOP_K = int(os.getenv("TJ_TOP_K", "6"))

# --- 教學錄音轉文字（本機 faster-whisper）---
WHISPER_MODEL = os.getenv("TJ_WHISPER_MODEL", "large-v3")
WHISPER_DEVICE = os.getenv("TJ_WHISPER_DEVICE", "auto")  # auto / cuda / cpu
CHUNK_CHARS = int(os.getenv("TJ_CHUNK_CHARS", "500"))

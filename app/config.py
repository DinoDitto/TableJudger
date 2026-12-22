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
# 用哪家的模型：gemini 或 claude。沒設定時，有 Gemini 金鑰（且沒有 Claude 金鑰）就用 gemini。
_HAS_GEMINI_KEY = bool(os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"))
_HAS_CLAUDE_KEY = bool(os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN"))
PROVIDER = (os.getenv("TJ_PROVIDER") or ("gemini" if _HAS_GEMINI_KEY and not _HAS_CLAUDE_KEY else "claude")).lower()
if PROVIDER not in ("gemini", "claude"):
    raise SystemExit(f"TJ_PROVIDER 只能是 gemini 或 claude，目前是 {PROVIDER!r}")
# Gemini 預設用目前最新的 Flash。想換模型，先用 `uv run python -m app.cli models`
# 列出你的金鑰能用的模型，再在 .env 設定 TJ_MODEL。
# （別名 gemini-flash-latest 在 SDK 預設的 v1 API 查不到，所以寫明確的模型名稱。）
DEFAULT_MODEL = {"gemini": "gemini-3.8-flash", "claude": "claude-opus-5-5"}[PROVIDER]
MODEL = os.getenv("TJ_MODEL", DEFAULT_MODEL)
API_KEY_SET = _HAS_GEMINI_KEY if PROVIDER == "gemini" else _HAS_CLAUDE_KEY
# effort 控制思考深度、延遲與成本：low / medium / high / xhigh / max
# Gemini 會對應到 thinking_level（low / medium / high；xhigh、max 都當 high）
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

# --- 公開試用（TJ_PUBLIC=1）---
# 關著的時候就是原本的單機版。打開後：每個訪客只看得到自己的遊戲和示範遊戲，
# 沒有自備金鑰的人只能用 TJ_TRIAL_API_KEY 試用示範遊戲，並受下面幾道上限管制。
PUBLIC = os.getenv("TJ_PUBLIC", "0") == "1"
if PUBLIC and PROVIDER != "gemini":
    raise SystemExit("公開模式（TJ_PUBLIC=1）只支援 Gemini，請設定 TJ_PROVIDER=gemini")
TRIAL_API_KEY = os.getenv("TJ_TRIAL_API_KEY", "").strip()  # 刻意不沿用 GEMINI_API_KEY，避免不小心公開
COOKIE_SECURE = os.getenv("TJ_COOKIE_SECURE", "1") != "0"

TRIAL_PER_VISITOR = int(os.getenv("TJ_TRIAL_PER_VISITOR", "5"))  # 每個瀏覽器總共幾次
TRIAL_PER_IP_DAY = int(os.getenv("TJ_TRIAL_PER_IP_DAY", "20"))  # 每個 IP 每天幾次
TRIAL_DAILY_TWD = float(os.getenv("TJ_TRIAL_DAILY_TWD", "15"))  # 全站每天最多花多少台幣
TRIAL_TOTAL_TWD = float(os.getenv("TJ_TRIAL_TOTAL_TWD", "80"))  # 全站累計最多花多少台幣
TRIAL_RESERVE_TWD = float(os.getenv("TJ_TRIAL_RESERVE_TWD", "2"))  # 每次呼叫前先預扣，結束後依實際用量結算
TRIAL_CONCURRENT = int(os.getenv("TJ_TRIAL_CONCURRENT", "2"))
TRIAL_MAX_ROUNDS = int(os.getenv("TJ_TRIAL_MAX_ROUNDS", "4"))
TRIAL_MAX_OUTPUT = int(os.getenv("TJ_TRIAL_MAX_OUTPUT", "4096"))  # 含思考
TRIAL_EFFORT = os.getenv("TJ_TRIAL_EFFORT", "low")
USD_TWD = float(os.getenv("TJ_USD_TWD", "33"))  # 刻意抓高一點

# 每百萬 token 的美元單價：(生效日, 輸入, 快取輸入, 輸出含思考)，日期由舊到新。
# 來源：Gemini API 定價頁（2026-12-23 查）。換模型要先補上單價，否則試用會停用。
PRICES = {
    "gemini-3.8-flash": [
        ("2000-01-01", 0.75, 0.075, 3.75),
        ("2027-01-01", 1.50, 0.15, 7.50),
    ],
}

PUBLIC_MAX_UPLOAD_MB = int(os.getenv("TJ_PUBLIC_MAX_UPLOAD_MB", "20"))  # 每次上傳總計
PUBLIC_MAX_PAGES = int(os.getenv("TJ_PUBLIC_MAX_PAGES", "40"))  # 每款遊戲
PUBLIC_MAX_GAMES = int(os.getenv("TJ_PUBLIC_MAX_GAMES", "3"))  # 每位訪客
PUBLIC_MAX_GAMES_TOTAL = int(os.getenv("TJ_PUBLIC_MAX_GAMES_TOTAL", "60"))  # 全站訪客上傳的遊戲，避免硬碟被塞滿
PUBLIC_MAX_JOBS = int(os.getenv("TJ_PUBLIC_MAX_JOBS", "5"))
PUBLIC_KEEP_DAYS = int(os.getenv("TJ_PUBLIC_KEEP_DAYS", "14"))

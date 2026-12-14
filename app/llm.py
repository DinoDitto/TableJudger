"""模型呼叫的入口。依 TJ_PROVIDER（見 config.py）選用 Gemini 或 Claude 後端，
其他程式只要 `from . import llm`，不用管背後是哪一家。

- judge_turn        裁判問答（工具查規則 + 出處）
- generate_tutorial 5 分鐘教學（結構化 JSON）
- explain_stream    聽不懂重講
- ocr_page          圖片頁文字辨識
- check_house_rule  家規整理與衝突檢查
"""

from . import config
from .llm_common import Session, TurnError, chunk_source, chunk_title, parse_time  # noqa: F401

if config.PROVIDER == "gemini":
    from . import llm_gemini as backend
else:
    from . import llm_claude as backend

PROVIDER = config.PROVIDER
judge_turn = backend.judge_turn
generate_tutorial = backend.generate_tutorial
explain_stream = backend.explain_stream
ocr_page = backend.ocr_page
check_house_rule = backend.check_house_rule

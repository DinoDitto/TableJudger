"""Claude 呼叫：
1. 裁判問答 judge_turn：agentic RAG。Claude 用 search_rules 工具自己決定查幾次，
   搜尋結果以 search_result 區塊回傳並開啟原生引用，回答會自動附上原文與頁碼。
2. 5 分鐘教學 generate_tutorial：把規則書全文給 Claude，以結構化輸出產生 5 個步驟。
3. 聽不懂重講 explain_stream。

對話紀錄只會「往後追加」，不修改已送出的內容：這讓 prompt cache 生效，
也是 Claude Opus 5.5 保留思考區塊（preserved thinking）的要求。
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field

import anthropic

from . import config, prompts, store
from .transcribe import cached_transcript, fmt_time, transcript_text
from .retrieval import get_index

log = logging.getLogger(__name__)

# 伺服器端備援：若主模型因安全分類器拒答，API 會在同一個請求內改用建議的備援模型。
BETAS = ["server-side-fallback-2026-07-01"]

_client: anthropic.Anthropic | None = None
_gemini_client = None


def client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        # 憑證來源依序：ANTHROPIC_API_KEY → ANTHROPIC_AUTH_TOKEN → `ant auth login` 設定檔
        _client = anthropic.Anthropic()
    return _client


def _use_gemini() -> bool:
    if _client is not None:
        return False
    if config.PROVIDER == "gemini":
        return True
    if config.PROVIDER == "claude":
        return False
    if config.MODEL.lower().startswith("gemini"):
        return True
    api_key = os.getenv("ANTHROPIC_API_KEY", "").strip()
    return api_key.startswith(("AIza", "AQ.")) or (not api_key and bool(os.getenv("GEMINI_API_KEY", "").strip()))


def _gemini_model() -> str:
    return config.MODEL if config.MODEL.lower().startswith("gemini") else config.GEMINI_MODEL


def active_provider() -> str:
    return "gemini" if _use_gemini() else "claude"


def active_model() -> str:
    return _gemini_model() if _use_gemini() else config.MODEL


def _gemini():
    global _gemini_client
    if _gemini_client is None:
        from google import genai

        key = (os.getenv("ANTHROPIC_API_KEY") or os.getenv("GEMINI_API_KEY") or "").strip()
        if not key:
            raise ValueError("尚未設定 API 金鑰：請在 .env 設定 ANTHROPIC_API_KEY。")
        kwargs = {"vertexai": True, "api_key": key} if os.getenv("TJ_GEMINI_VERTEXAI", "").strip() == "1" else {"api_key": key}
        _gemini_client = genai.Client(**kwargs)
    return _gemini_client


def _friendly_gemini_error(e: Exception) -> str:
    code = getattr(e, "code", None)
    if code in (401, 403):
        return "Gemini API 金鑰無效或沒有權限。請確認 .env 的 ANTHROPIC_API_KEY。"
    if code == 404:
        return f"找不到 Gemini 模型 {_gemini_model()}，請檢查 TJ_GEMINI_MODEL / TJ_MODEL 設定。"
    if code == 429:
        return "Gemini API 目前請求太多或額度已達上限，稍等幾秒再試。"
    if isinstance(code, int) and code >= 500:
        return f"Gemini API 暫時有問題（{code}），請稍後再試。"
    return f"Gemini API 錯誤：{e}" if code else f"發生錯誤：{type(e).__name__}: {e}"


class TurnError(Exception):
    """要直接顯示給玩家看的錯誤。"""


class _ToolJSONError(Exception):
    pass


@dataclass
class Session:
    game_id: str
    messages: list = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)
    last_used: float = field(default_factory=time.time)


# ---------------------------------------------------------------- helpers
def _last_fallback(blocks) -> int:
    return max((i for i, b in enumerate(blocks) if b.type == "fallback"), default=-1)


def _echo_blocks(blocks) -> list:
    """準備把助理回覆送回 API。

    若發生過備援切換，最後一個 fallback 區塊之前只保留 text 與 fallback 區塊
    （被拒答模型的 thinking / tool_use 不能送回），fallback 區塊本身要留在原位。
    """
    fb = _last_fallback(blocks)
    if fb < 0:
        return list(blocks)
    return [b for i, b in enumerate(blocks) if i >= fb or b.type in ("text", "fallback")]


def _citation(c) -> dict:
    return {
        "source": getattr(c, "source", None),
        "title": getattr(c, "title", None),
        "cited_text": getattr(c, "cited_text", ""),
    }


def chunk_title(chunk: dict) -> str:
    if chunk.get("kind") == "audio":
        return f"{chunk['file']} {fmt_time(chunk['start'])}（教學錄音逐字稿）"
    title = f"{chunk['file']} p.{chunk['page']}"
    return f"{title}｜{chunk['section']}" if chunk.get("section") else title


def chunk_source(chunk: dict) -> str:
    if chunk.get("kind") == "audio":
        return f"audio:{chunk['file_index']}:{int(chunk['start'])}"
    return f"rule:{chunk['file_index']}:{chunk['page']}"


def _rule_block(chunk: dict) -> dict:
    return {
        "type": "search_result",
        "source": chunk_source(chunk),
        "title": chunk_title(chunk),
        "content": [{"type": "text", "text": chunk["text"]}],
        "citations": {"enabled": True},
    }


def _house_text(rule: dict) -> str:
    return f"{rule['text']}（覆寫原規則：{rule['overrides']}）" if rule.get("overrides") else rule["text"]


def _house_block(rule: dict) -> dict:
    return {
        "type": "search_result",
        "source": f"house:{rule['id']}",
        "title": f"本桌家規 #{rule['id']}",
        "content": [{"type": "text", "text": _house_text(rule)}],
        "citations": {"enabled": True},
    }


def _format_match(match: dict | None) -> str:
    if not match:
        return ""
    players = [p for p in match.get("players") or [] if p]
    lines = []
    if players:
        cur = match.get("current", 0)
        current = players[cur % len(players)] if isinstance(cur, int) else ""
        lines.append(f"玩家：{'、'.join(players)}；目前輪到：{current}；第 {match.get('round', 1)} 回合")
    entries = (match.get("log") or [])[-12:]
    if entries:
        lines.append("最近紀錄（舊→新）：")
        for e in entries:
            lines.append(f"- 第 {e.get('round', '?')} 回合 {e.get('player', '')}：{e.get('text', '')}")
    return "<對局狀態>\n" + "\n".join(lines) + "\n</對局狀態>\n\n" if lines else ""


def _user_content(question: str, house_rules: list[dict], match: dict | None, context: str | None = None) -> list[dict]:
    content: list[dict] = [_house_block(r) for r in house_rules]
    house_note = (
        f"目前啟用 {len(house_rules)} 條家規，內容見上方「本桌家規」段落。"
        if house_rules
        else "目前沒有啟用的家規。"
    )
    ctx_block = f"<目前觀看畫面>\n{context.strip()}\n</目前觀看畫面>\n\n" if context and context.strip() else ""
    text = f"{_format_match(match)}{ctx_block}<本桌家規>{house_note}</本桌家規>\n\n玩家問題：{question.strip()}"
    content.append({"type": "text", "text": text})
    return content


def _friendly_api_error(e: Exception) -> str:
    if isinstance(e, anthropic.AuthenticationError):
        return "Claude API 金鑰無效。請確認 .env 的 ANTHROPIC_API_KEY。"
    if isinstance(e, anthropic.PermissionDeniedError):
        return "這把 API 金鑰沒有使用這個模型的權限。"
    if isinstance(e, anthropic.NotFoundError):
        return f"找不到模型 {config.MODEL}，請檢查 TJ_MODEL 設定。"
    if isinstance(e, anthropic.RateLimitError):
        return "Claude API 目前請求太多，稍等幾秒再問一次。"
    if isinstance(e, anthropic.APIConnectionError):
        return "連不上 Claude API，請檢查網路。"
    if isinstance(e, anthropic.APIStatusError):
        if e.status_code >= 500:
            return f"Claude API 暫時有問題（{e.status_code}），請稍後再試。"
        return f"Claude API 錯誤：{e.message}"
    if "authentication" in str(e).lower() or "api_key" in str(e).lower():
        return "還沒設定 Claude API 金鑰：請在 .env 設定 ANTHROPIC_API_KEY（或執行 ant auth login）。"
    return f"發生錯誤：{type(e).__name__}: {e}"


def _log_usage(tag: str, msg) -> None:
    u = msg.usage
    log.info(
        "[%s] model=%s stop=%s in=%s out=%s cache_read=%s cache_write=%s",
        tag,
        msg.model,
        msg.stop_reason,
        u.input_tokens,
        u.output_tokens,
        getattr(u, "cache_read_input_tokens", None),
        getattr(u, "cache_creation_input_tokens", None),
    )


# ---------------------------------------------------------------- 裁判問答
def _stream_once(system: str, messages: list) -> Iterator[dict]:
    """送出一次 API 請求並把串流事件轉成前端事件；generator 的回傳值是完整訊息。"""
    params = dict(
        model=config.MODEL,
        max_tokens=32000,  # 包含思考的額度
        betas=BETAS,
        fallbacks="default",
        system=system,
        tools=[prompts.SEARCH_TOOL],
        output_config={"effort": config.EFFORT_JUDGE},
        cache_control={"type": "ephemeral"},  # 自動快取最後一個可快取區塊，多輪對話很省
        messages=messages,
    )
    with client().beta.messages.stream(**params) as stream:
        try:
            for event in stream:
                if event.type == "content_block_start":
                    kind = event.content_block.type
                    if kind == "tool_use":
                        yield {"type": "status", "text": "查規則書中…"}
                    elif kind == "fallback":
                        yield {"type": "status", "text": "改由備援模型繼續回答…"}
                elif event.type == "content_block_delta" and event.delta.type == "text_delta":
                    yield {"type": "text", "text": event.delta.text}
                elif event.type == "content_block_stop":
                    block = getattr(event, "content_block", None)
                    if block is not None and block.type == "text" and block.citations:
                        yield {"type": "cite", "citations": [_citation(c) for c in block.citations]}
        except ValueError as e:  # SDK 無法解析串流中的工具參數 JSON
            raise _ToolJSONError(str(e)) from e
        return stream.get_final_message()


def _gemini_judge_turn(
    session: Session, game: dict, question: str, match: dict | None, context: str | None = None
) -> Iterator[dict]:
    from google.genai import types

    index = get_index(game["id"], store.game_dir(game["id"]))
    if index is None:
        yield {"type": "error", "text": "這款遊戲的規則書還沒建立索引。"}
        return

    house_rules = [r for r in store.list_house_rules(game["id"]) if r.get("enabled")]
    house_text = "\n".join(f"- [本桌家規 #{r['id']}] {_house_text(r)}" for r in house_rules) or "目前沒有啟用的家規。"
    ctx_block = f"<目前觀看畫面>\n{context.strip()}\n</目前觀看畫面>\n\n" if context and context.strip() else ""
    user_text = f"{_format_match(match)}{ctx_block}<本桌家規>\n{house_text}\n</本桌家規>\n\n玩家問題：{question.strip()}"
    model = _gemini_model()
    tool = types.Tool(
        function_declarations=[
            types.FunctionDeclaration(
                name="search_rules",
                description=prompts.SEARCH_TOOL["description"],
                parameters=types.Schema(
                    type=types.Type.OBJECT,
                    properties={"query": types.Schema(type=types.Type.STRING, description="2～5 個規則書關鍵字")},
                    required=["query"],
                ),
            )
        ]
    )
    cfg = types.GenerateContentConfig(
        system_instruction=prompts.JUDGE_SYSTEM.format(game=game["name"]),
        tools=[tool],
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
    )
    cited: dict[str, dict] = {}
    answer_chunks: list[str] = []
    start_len, finished = len(session.messages), False
    session.messages.append(types.Content(role="user", parts=[types.Part.from_text(text=user_text)]))
    try:
        for _ in range(config.MAX_TOOL_ROUNDS):
            yield {"type": "checkpoint"}
            resp = _gemini().models.generate_content(model=model, contents=session.messages, config=cfg)
            content = resp.candidates[0].content if resp.candidates else None
            if not content:
                raise TurnError("Gemini 沒有回傳內容，請再試一次。")
            parts = content.parts or []
            for p in parts:
                if p.text:
                    answer_chunks.append(p.text)
                    yield {"type": "text", "text": p.text}
            session.messages.append(content)
            calls = [p.function_call for p in parts if p.function_call]
            if not calls:
                full_ans = "".join(answer_chunks)
                final_cites = []
                for r in house_rules:
                    if f"#{r['id']}" in full_ans or (len(house_rules) == 1 and ("家規" in full_ans or "本桌約定" in full_ans)):
                        final_cites.append(
                            {"source": f"house:{r['id']}", "title": f"本桌家規 #{r['id']}", "cited_text": _house_text(r)}
                        )
                final_cites.extend(cited.values())
                if final_cites:
                    yield {"type": "cite", "citations": final_cites}
                finished = True
                break
            yield {"type": "status", "text": "查規則書中…"}
            tool_parts = []
            for fc in calls:
                q = (fc.args or {}).get("query", "")
                if not isinstance(q, str) or not q.strip():
                    result_text = "查詢關鍵字為空，請提供 2～5 個關鍵字。"
                else:
                    hits = index.search(q)
                    yield {"type": "search", "query": q, "hits": [chunk_title(h) for h in hits]}
                    for h in hits:
                        cited.setdefault(chunk_source(h), {"source": chunk_source(h), "title": chunk_title(h), "cited_text": h["text"][:160]})
                    result_text = "\n\n---\n\n".join(f"[{chunk_title(h)}]\n{h['text']}" for h in hits) or "找不到相關段落。"
                tool_parts.append(types.Part.from_function_response(name=fc.name or "search_rules", response={"result": result_text}))
            session.messages.append(types.Content(role="user", parts=tool_parts))
        else:
            raise TurnError("查了很多次還是沒有結論，請把問題問得更具體一點。")
        yield {"type": "done", "stop_reason": "end_turn", "model": model, "truncated": False}
    except TurnError as e:
        yield {"type": "error", "text": str(e)}
    except Exception as e:
        log.exception("Gemini API call failed")
        yield {"type": "error", "text": _friendly_gemini_error(e)}
    finally:
        session.last_used = time.time()
        if not finished:
            del session.messages[start_len:]


def judge_turn(
    session: Session, game: dict, question: str, match: dict | None = None, context: str | None = None
) -> Iterator[dict]:
    """回答一個規則問題。產生前端事件：
    checkpoint / rollback / status / search / text / cite / done / error
    """
    if _use_gemini():
        yield from _gemini_judge_turn(session, game, question, match, context)
        return
    gdir = store.game_dir(game["id"])
    index = get_index(game["id"], gdir)
    if index is None:
        yield {"type": "error", "text": "這款遊戲的規則書還沒建立索引。"}
        return

    house_rules = [r for r in store.list_house_rules(game["id"]) if r.get("enabled")]
    system = prompts.JUDGE_SYSTEM.format(game=game["name"])
    start_len = len(session.messages)
    session.messages.append({"role": "user", "content": _user_content(question, house_rules, match, context)})
    finished = False
    try:
        final = None
        for _ in range(config.MAX_TOOL_ROUNDS):
            for attempt in range(3):
                yield {"type": "checkpoint"}
                try:
                    final = yield from _stream_once(system, session.messages)
                    break
                except _ToolJSONError:
                    log.warning("Unparseable tool input JSON, retrying (attempt %d)", attempt + 1)
                    yield {"type": "rollback"}
            else:
                raise TurnError("模型回傳的搜尋參數一直解析失敗，請再問一次。")
            _log_usage("judge", final)

            blocks = final.content
            stop = final.stop_reason
            if stop == "refusal":
                raise TurnError("這個問題被安全機制擋下了，換個問法試試？")
            if stop == "pause_turn":
                session.messages.append({"role": "assistant", "content": _echo_blocks(blocks)})
                continue

            fb = _last_fallback(blocks)
            tool_uses = [b for i, b in enumerate(blocks) if i > fb and b.type == "tool_use"]
            if stop == "max_tokens" and tool_uses:
                raise TurnError("回答被截斷了，請把問題問得更具體一點再試一次。")

            session.messages.append({"role": "assistant", "content": _echo_blocks(blocks)})
            if not tool_uses:
                finished = True
                break

            results = []
            for tu in tool_uses:
                q = tu.input.get("query") if isinstance(tu.input, dict) else None
                if not isinstance(q, str) or not q.strip():
                    # eager_input_streaming 下伺服器不驗證參數，必須自己檢查
                    results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": tu.id,
                            "is_error": True,
                            "content": json.dumps(
                                {"INVALID_JSON": json.dumps(tu.input, ensure_ascii=False)}, ensure_ascii=False
                            ),
                        }
                    )
                    continue
                hits = index.search(q)
                yield {"type": "search", "query": q, "hits": [chunk_title(h) for h in hits]}
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": tu.id,
                        "content": [_rule_block(h) for h in hits]
                        or "找不到相關段落。換個關鍵字再試，或規則書可能沒有寫到。",
                    }
                )
            session.messages.append({"role": "user", "content": results})
        else:
            raise TurnError("查了很多次還是沒有結論，請把問題問得更具體一點。")

        yield {
            "type": "done",
            "stop_reason": final.stop_reason,
            "model": final.model,
            "truncated": final.stop_reason == "max_tokens",
        }
    except TurnError as e:
        yield {"type": "error", "text": str(e)}
    except (anthropic.AnthropicError, TypeError) as e:
        log.exception("Claude API call failed")
        yield {"type": "error", "text": _friendly_api_error(e)}
    finally:
        session.last_used = time.time()
        if not finished:
            # 失敗的回合整個撤回，讓下一次請求的對話紀錄仍然合法（例如沒有落單的 tool_use）
            del session.messages[start_len:]


# ---------------------------------------------------------------- 5 分鐘教學
def build_fulltext(game_id: str) -> str:
    pages = store.load_pages(game_id)
    return "\n\n".join(f"[{p['file']} p.{p['page']}]\n{p['text']}" for p in pages if p["text"].strip())


def _transcripts(game: dict) -> list[tuple[dict, dict]]:
    out = []
    for m in game.get("media", []):
        result = cached_transcript(store.media_path(game["id"], m["name"]))
        if result and result["segments"]:
            out.append((m, result))
    return out


def build_transcripts(game: dict) -> str:
    return "\n\n".join(
        f"<教學錄音 檔名=\"{m['label']}\" 長度=\"{fmt_time(r['duration'])}\">\n{transcript_text(r, m['label'])}\n</教學錄音>"
        for m, r in _transcripts(game)
    )


def generate_tutorial(game: dict) -> dict:
    fulltext = build_fulltext(game["id"])
    if not fulltext:
        raise TurnError("沒有規則書內容。")
    transcripts = build_transcripts(game)
    if len(fulltext) + len(transcripts) > config.MAX_FULLTEXT_CHARS:
        raise TurnError(
            f"規則書加錄音逐字稿共 {len(fulltext) + len(transcripts)} 字，超過教學生成上限 {config.MAX_FULLTEXT_CHARS} 字。"
            "可以調高 TJ_MAX_FULLTEXT_CHARS，或只上傳基本規則。"
        )
    parts = [f"<規則書全文>\n{fulltext}\n</規則書全文>"]
    if transcripts:
        parts.append(f"<教學錄音逐字稿>\n{transcripts}\n</教學錄音逐字稿>")
    parts.append(
        "請依照指示產生 5 分鐘教學。"
        + ("有附教學錄音逐字稿，請照指示參考老師的講法並整理常見問題。" if transcripts else "沒有教學錄音，teacher_tip 與 corrections 留空。")
    )
    if _use_gemini():
        from google.genai import types

        try:
            resp = _gemini().models.generate_content(
                model=_gemini_model(),
                contents="\n\n".join(parts),
                config=types.GenerateContentConfig(
                    system_instruction=prompts.TUTORIAL_SYSTEM.format(game=game["name"]),
                    response_mime_type="application/json",
                    response_json_schema=prompts.TUTORIAL_SCHEMA,
                ),
            )
        except Exception as e:
            raise TurnError(_friendly_gemini_error(e)) from e
        try:
            return json.loads((resp.text or "").strip())
        except json.JSONDecodeError as e:
            raise TurnError("教學格式解析失敗，請再試一次。") from e

    content = [{"type": "text", "text": p} for p in parts]
    try:
        with client().beta.messages.stream(
            model=config.MODEL,
            max_tokens=32000,
            betas=BETAS,
            fallbacks="default",
            system=prompts.TUTORIAL_SYSTEM.format(game=game["name"]),
            output_config={
                "effort": config.EFFORT_TUTORIAL,
                "format": {"type": "json_schema", "schema": prompts.TUTORIAL_SCHEMA},
            },
            messages=[{"role": "user", "content": content}],
        ) as stream:
            final = stream.get_final_message()
    except anthropic.AnthropicError as e:
        raise TurnError(_friendly_api_error(e)) from e
    except TypeError as e:
        raise TurnError(_friendly_api_error(e)) from e
    _log_usage("tutorial", final)

    if final.stop_reason == "refusal":
        raise TurnError("教學生成被安全機制擋下了。")
    if final.stop_reason == "max_tokens":
        raise TurnError("教學內容太長被截斷，請再試一次。")
    fb = _last_fallback(final.content)
    raw = "".join(b.text for i, b in enumerate(final.content) if i > fb and b.type == "text")
    try:
        return json.loads(raw)
    except json.JSONDecodeError as e:
        raise TurnError("教學格式解析失敗，請再試一次。") from e


def ocr_page(image_jpeg: bytes, label: str, page_no: int) -> str:
    """用影像辨識把沒有文字層的規則書頁面（掃描、拍照）轉成文字。"""
    if _use_gemini():
        from google.genai import types

        try:
            resp = _gemini().models.generate_content(
                model=_gemini_model(),
                contents=[types.Part.from_bytes(data=image_jpeg, mime_type="image/jpeg"), f"這是〈{label}〉第 {page_no} 頁，請轉寫。"],
                config=types.GenerateContentConfig(system_instruction=prompts.OCR_SYSTEM),
            )
        except Exception as e:
            raise TurnError(_friendly_gemini_error(e)) from e
        return (resp.text or "").strip()
    try:
        with client().beta.messages.stream(
            model=config.MODEL,
            max_tokens=32000,
            betas=BETAS,
            fallbacks="default",
            system=prompts.OCR_SYSTEM,
            output_config={"effort": config.EFFORT_OCR},
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": "image/jpeg",
                                "data": base64.standard_b64encode(image_jpeg).decode("ascii"),
                            },
                        },
                        {"type": "text", "text": f"這是〈{label}〉第 {page_no} 頁，請轉寫。"},
                    ],
                }
            ],
        ) as stream:
            final = stream.get_final_message()
    except (anthropic.AnthropicError, TypeError) as e:
        raise TurnError(_friendly_api_error(e)) from e
    _log_usage("ocr", final)
    if final.stop_reason == "refusal":
        raise TurnError(f"第 {page_no} 頁的圖片辨識被安全機制擋下了。")
    if final.stop_reason == "max_tokens":
        raise TurnError(f"第 {page_no} 頁文字太多，辨識結果被截斷。")
    fb = _last_fallback(final.content)
    return "".join(b.text for i, b in enumerate(final.content) if i > fb and b.type == "text").strip()


_REF = re.compile(r"(.+?)\s*p\.?\s*(\d+)", re.I)
_REF_AUDIO = re.compile(r"(.+?)\s*(\d{1,2}(?::\d{2}){1,2})\s*$")


def parse_time(text: str) -> int:
    secs = 0
    for part in text.split(":"):
        secs = secs * 60 + int(part)
    return secs


def _pages_for_refs(game_id: str, refs: list[str]) -> str:
    pages = store.load_pages(game_id)
    wanted = set()
    for ref in refs:
        m = _REF.search(ref)
        if m:
            wanted.add((m.group(1).strip(), int(m.group(2))))
    picked = [p for p in pages if (p["file"], p["page"]) in wanted]
    return "\n\n".join(f"[{p['file']} p.{p['page']}]\n{p['text']}" for p in picked)


def _audio_for_refs(game: dict, refs: list[str], before: float = 20, after: float = 90) -> str:
    """教學步驟引用到錄音時間點時，取那附近的逐字稿給「聽不懂」參考老師的講法。"""
    by_label = {m["label"]: r for m, r in _transcripts(game)}
    parts = []
    for ref in refs:
        m = _REF_AUDIO.search(ref)
        if not m or m.group(1).strip() not in by_label:
            continue
        t = parse_time(m.group(2))
        segs = [s["text"] for s in by_label[m.group(1).strip()]["segments"] if t - before <= s["start"] <= t + after]
        if segs:
            parts.append(f"[{m.group(1).strip()} {m.group(2)}]\n" + "".join(segs))
    return "\n\n".join(parts)


def explain_stream(game: dict, step: dict, times: int = 1, previous_text: str = "") -> Iterator[dict]:
    refs = step.get("refs", [])
    source = _pages_for_refs(game["id"], refs)
    audio = _audio_for_refs(game, refs)
    house_rules = [r for r in store.list_house_rules(game["id"]) if r.get("enabled")]
    house_block = (
        "<本桌家規>\n" + "\n".join(f"- #{r['id']} {r['text']}" for r in house_rules) + "\n</本桌家規>\n\n"
        if house_rules
        else ""
    )
    prev_block = (
        f"<上一次換個說法的內容>\n{previous_text.strip()}\n</上一次換個說法的內容>\n\n"
        if previous_text and previous_text.strip()
        else ""
    )
    ask = "玩家說聽不懂，請換個更白話的方式重新講一次。"
    if times > 1:
        ask = f"玩家已經第 {times} 次說聽不懂了，請講得更簡單、更短，換一個完全不同的比喻，不要重複上一次的講法。"
    tip = f"老師的講法：{step['teacher_tip']}\n" if step.get("teacher_tip") else ""
    extra = f"細節摘要：{step['extra']}\n" if step.get("extra") else ""
    content = (
        (f"<規則書原文>\n{source}\n</規則書原文>\n\n" if source else "")
        + (f"<教學錄音片段>\n{audio}\n</教學錄音片段>\n\n" if audio else "")
        + house_block
        + prev_block
        + f"<教學步驟>\n標題：{step.get('title', '')}\n講稿：{step.get('say', '')}\n{extra}{tip}</教學步驟>\n\n{ask}"
    )
    if _use_gemini():
        from google.genai import types

        try:
            stream = _gemini().models.generate_content_stream(
                model=_gemini_model(),
                contents=content,
                config=types.GenerateContentConfig(system_instruction=prompts.EXPLAIN_SYSTEM.format(game=game["name"])),
            )
            for chunk in stream:
                if chunk.text:
                    yield {"type": "text", "text": chunk.text}
            yield {"type": "done"}
        except Exception as e:
            log.exception("Gemini explain failed")
            yield {"type": "error", "text": _friendly_gemini_error(e)}
        return
    try:
        with client().beta.messages.stream(
            model=config.MODEL,
            max_tokens=8000,
            betas=BETAS,
            fallbacks="default",
            system=prompts.EXPLAIN_SYSTEM.format(game=game["name"]),
            output_config={"effort": config.EFFORT_EXPLAIN},
            messages=[{"role": "user", "content": content}],
        ) as stream:
            for event in stream:
                if event.type == "content_block_delta" and event.delta.type == "text_delta":
                    yield {"type": "text", "text": event.delta.text}
            final = stream.get_final_message()
        _log_usage("explain", final)
        if final.stop_reason == "refusal":
            yield {"type": "error", "text": "這段說明被安全機制擋下了。"}
            return
        yield {"type": "done"}
    except (anthropic.AnthropicError, TypeError) as e:
        log.exception("explain failed")
        yield {"type": "error", "text": _friendly_api_error(e)}


def check_house_rule(game: dict, draft: str, existing_rules: list[dict]) -> dict:
    """整理口語家規草稿、搜尋對應原規則，並檢查是否與現有家規衝突。"""
    draft = draft.strip()
    index = get_index(game["id"], store.game_dir(game["id"]))
    hits = index.search(draft, k=4) if index is not None else []
    hits_text = "\n\n".join(f"[{chunk_title(h)}]\n{h['text']}" for h in hits) or "（找不到相關規則書段落）"
    active_rules = [r for r in existing_rules if r.get("enabled")]
    rules_text = "\n".join(f"- #{r['id']}：{r['text']}" for r in active_rules) or "（目前沒有其他啟用的家規）"
    prompt = (
        f"<家規草稿>\n{draft}\n</家規草稿>\n\n"
        f"<現有啟用家規>\n{rules_text}\n</現有啟用家規>\n\n"
        f"<相關規則書段落>\n{hits_text}\n</相關規則書段落>"
    )
    system = prompts.HOUSE_CHECK_SYSTEM.format(game=game["name"])
    try:
        if _use_gemini():
            from google.genai import types

            resp = _gemini().models.generate_content(
                model=_gemini_model(),
                contents=prompt,
                config=types.GenerateContentConfig(
                    system_instruction=system,
                    response_mime_type="application/json",
                    response_json_schema=prompts.HOUSE_CHECK_SCHEMA,
                ),
            )
            return json.loads((resp.text or "").strip())

        with client().beta.messages.stream(
            model=config.MODEL,
            max_tokens=2000,
            betas=BETAS,
            fallbacks="default",
            system=system,
            output_config={
                "effort": "low",
                "format": {"type": "json_schema", "schema": prompts.HOUSE_CHECK_SCHEMA},
            },
            messages=[{"role": "user", "content": prompt}],
        ) as stream:
            final = stream.get_final_message()
        fb = _last_fallback(final.content)
        raw = "".join(b.text for i, b in enumerate(final.content) if i > fb and b.type == "text")
        return json.loads(raw)
    except Exception as e:
        log.warning("check_house_rule fallback due to error: %s", e)
        fallback_override = f"{chunk_title(hits[0])}：{hits[0]['text'][:60]}…" if hits else "規則書未明確提及"
        return {
            "polished_text": draft,
            "overrides_guess": fallback_override,
            "conflicts": [],
            "fallback_error": _friendly_gemini_error(e) if _use_gemini() else _friendly_api_error(e),
        }

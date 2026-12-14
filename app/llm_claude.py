"""Claude 後端（TJ_PROVIDER=claude）：
1. 裁判問答 judge_turn：agentic RAG。Claude 用 search_rules 工具自己決定查幾次，
   搜尋結果以 search_result 區塊回傳並開啟原生引用，回答會自動附上原文與頁碼。
2. 5 分鐘教學 generate_tutorial：把規則書全文給 Claude，以結構化輸出產生 5 個步驟。
3. 聽不懂重講 explain_stream。
4. 圖片頁文字辨識 ocr_page。

對話紀錄只會「往後追加」，不修改已送出的內容：這讓 prompt cache 生效，
也是 Claude Opus 5.5 保留思考區塊（preserved thinking）的要求。
"""

from __future__ import annotations

import base64
import json
import logging
import time
from collections.abc import Iterator

import anthropic

from . import config, prompts, store
from .llm_common import (
    NO_HITS,
    Session,
    TurnError,
    chunk_source,
    chunk_title,
    explain_text,
    format_match,
    house_check_prompt,
    house_text,
    house_title,
    ocr_ask,
    tutorial_texts,
)
from .retrieval import get_index

log = logging.getLogger(__name__)

# 伺服器端備援：若主模型因安全分類器拒答，API 會在同一個請求內改用建議的備援模型。
BETAS = ["server-side-fallback-2026-07-01"]

_client: anthropic.Anthropic | None = None


def client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        # 憑證來源依序：ANTHROPIC_API_KEY → ANTHROPIC_AUTH_TOKEN → `ant auth login` 設定檔
        _client = anthropic.Anthropic()
    return _client


class _ToolJSONError(Exception):
    pass


def judge_system(game: dict) -> str:
    return prompts.JUDGE_SYSTEM.format(game=game["name"], cite_note=prompts.CITE_NOTE_CLAUDE, cite_rules="")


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


def _rule_block(chunk: dict) -> dict:
    return {
        "type": "search_result",
        "source": chunk_source(chunk),
        "title": chunk_title(chunk),
        "content": [{"type": "text", "text": chunk["text"]}],
        "citations": {"enabled": True},
    }


def _house_block(rule: dict) -> dict:
    return {
        "type": "search_result",
        "source": f"house:{rule['id']}",
        "title": house_title(rule),
        "content": [{"type": "text", "text": house_text(rule)}],
        "citations": {"enabled": True},
    }


def _user_content(
    question: str, house_rules: list[dict], match: dict | None, context: str | None = None
) -> list[dict]:
    content: list[dict] = [_house_block(r) for r in house_rules]
    house_note = (
        f"目前啟用 {len(house_rules)} 條家規，內容見上方「本桌家規」段落。"
        if house_rules
        else "目前沒有啟用的家規。"
    )
    ctx_block = f"<目前觀看畫面>\n{context.strip()}\n</目前觀看畫面>\n\n" if context and context.strip() else ""
    text = f"{format_match(match)}{ctx_block}<本桌家規>{house_note}</本桌家規>\n\n玩家問題：{question.strip()}"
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


def judge_turn(
    session: Session, game: dict, question: str, match: dict | None = None, context: str | None = None
) -> Iterator[dict]:
    """回答一個規則問題。產生前端事件：
    checkpoint / rollback / status / search / text / cite / done / error
    """
    gdir = store.game_dir(game["id"])
    index = get_index(game["id"], gdir)
    if index is None:
        yield {"type": "error", "text": "這款遊戲的規則書還沒建立索引。"}
        return

    house_rules = [r for r in store.list_house_rules(game["id"]) if r.get("enabled")]
    system = judge_system(game)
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
                        "content": [_rule_block(h) for h in hits] or NO_HITS,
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
def generate_tutorial(game: dict) -> dict:
    content = [{"type": "text", "text": t} for t in tutorial_texts(game)]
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
    """用 Claude 的影像辨識把沒有文字層的規則書頁面（掃描、拍照）轉成文字。"""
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
                        {"type": "text", "text": ocr_ask(label, page_no)},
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


# ---------------------------------------------------------------- 聽不懂
def explain_stream(game: dict, step: dict, times: int = 1, previous_text: str = "") -> Iterator[dict]:
    content = explain_text(game, step, times, previous_text) if previous_text else explain_text(game, step, times)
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


# ---------------------------------------------------------------- 家規整理與衝突檢查
def check_house_rule(game: dict, draft: str, existing_rules: list[dict]) -> dict:
    draft = draft.strip()
    index = get_index(game["id"], store.game_dir(game["id"]))
    hits = index.search(draft, k=4) if index is not None else []
    prompt = house_check_prompt(game, draft, existing_rules, hits)
    try:
        with client().beta.messages.stream(
            model=config.MODEL,
            max_tokens=2000,
            betas=BETAS,
            fallbacks="default",
            system=prompts.HOUSE_CHECK_SYSTEM.format(game=game["name"]),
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
            "fallback_error": _friendly_api_error(e),
        }

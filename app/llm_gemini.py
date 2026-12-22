"""Gemini 後端（TJ_PROVIDER=gemini），提供和 llm_claude.py 一樣的四個函式。

和 Claude 版最大的差別在「出處」：
Claude 有原生引用，API 會自動把回答的句子對應到原文。Gemini 沒有，所以：
1. search_rules 回傳的每個段落都標上編號 [S1]、[S2]…，家規標 [H家規號碼]；
2. 提示詞要求模型在句尾寫【S2】這種記號；
3. 串流時由 CiteStream 把記號拿掉，換成前端原本就認得的 cite 事件，
   並從段落中挑出和那句話最相近的句子當作「原文」。

工具呼叫自己跑迴圈（關掉 SDK 的自動呼叫），才能在畫面上顯示查了哪些關鍵字。
Gemini 3 回覆中的思考簽章（thought_signature）必須原封不動送回，所以模型回覆的
parts 整份加回對話紀錄，不拆開也不合併。
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

import httpx2
from google import genai
from google.genai import errors as genai_errors
from google.genai import types

from . import config, prompts, store
from .llm_common import (
    LOCAL,
    NO_HITS,
    Caller,
    Session,
    TurnError,
    chunk_source,
    chunk_title,
    explain_text,
    format_match,
    house_title,
    ocr_ask,
    tutorial_texts,
)
from .retrieval import get_index

log = logging.getLogger(__name__)

_client: genai.Client | None = None


def _keyed_client(key: str) -> genai.Client:
    return genai.Client(
        api_key=key,
        http_options=types.HttpOptions(retry_options=types.HttpRetryOptions(attempts=3), timeout=180_000),
    )


def client(caller: Caller = LOCAL) -> genai.Client:
    """呼叫端要把回傳值留在變數裡直到用完：Client 被回收時會關掉連線。"""
    global _client
    if caller.key:
        return _keyed_client(caller.key)  # 每次新建、用完就丟，不留別人的金鑰
    if config.PUBLIC:
        raise TurnError("需要填入 Gemini 金鑰。")  # 公開模式絕不默默改用伺服器自己的金鑰
    if _client is None:
        # 金鑰從環境變數 GEMINI_API_KEY（或 GOOGLE_API_KEY）讀取，config.py 已載入 .env。
        # 免費額度很容易碰到 429，讓 SDK 自動重試幾次。
        _client = genai.Client(http_options=types.HttpOptions(retry_options=types.HttpRetryOptions(attempts=3)))
    return _client


SEARCH_DECL = types.Tool(
    function_declarations=[
        types.FunctionDeclaration(
            name=prompts.SEARCH_TOOL["name"],
            description=prompts.SEARCH_TOOL["description"],
            parameters_json_schema=prompts.SEARCH_TOOL["input_schema"],
        )
    ]
)

# effort → thinking_level。設成 off 或 default 就不送，交給模型預設（不支援 thinking_level 的舊模型要這樣設）。
_LEVELS = {"minimal": "MINIMAL", "low": "LOW", "medium": "MEDIUM", "high": "HIGH", "xhigh": "HIGH", "max": "HIGH"}

_BLOCKED = {"SAFETY", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "MODEL_ARMOR"}


def _thinking(effort: str) -> types.ThinkingConfig | None:
    level = _LEVELS.get((effort or "").strip().lower())
    return types.ThinkingConfig(thinking_level=level) if level else None


def _name(value) -> str:
    """FinishReason / BlockedReason 轉成字串，例如 'STOP'。"""
    if value is None:
        return ""
    return getattr(value, "name", None) or str(value)


def judge_system(game: dict) -> str:
    return prompts.JUDGE_SYSTEM.format(
        game=game["name"], cite_note=prompts.CITE_NOTE_MARKS, cite_rules=prompts.CITE_RULES_MARKS
    )


def _public_api_error(e: Exception, caller: Caller) -> str:
    """公開模式的說法：不叫玩家去改 .env，也不把 API 的原始訊息給試用的人看。"""
    if isinstance(e, genai_errors.APIError):
        code = e.code or 0
        msg = (e.message or "").lower()
        if caller.trial:
            return "試用服務暫時有問題，請稍後再試，或填入自己的 Gemini 金鑰。"
        if "api key" in msg or "api_key" in msg:
            return "你的 Gemini 金鑰無效，請重新複製一次。"
        if code in (401, 403, 404) or (code == 429 and "limit: 0" in msg):
            return f"你的 Gemini 金鑰不能使用 {config.MODEL} 這個模型。"
        if code == 402:
            return "你的 Gemini 帳戶餘額用完了，請到 Google AI Studio 儲值。"
        if code == 429:
            return "你的 Gemini 金鑰額度用完或請求太多（免費金鑰有每分鐘、每天的上限），請稍後再試。"
        return f"Gemini API 暫時有問題（{code}），請稍後再試。"
    if isinstance(e, httpx2.HTTPError):
        return "連不上 Gemini API，請稍後再試。"
    return "發生錯誤，請再試一次。"


def _friendly_api_error(e: Exception, caller: Caller = LOCAL) -> str:
    if config.PUBLIC:
        return _public_api_error(e, caller)
    if isinstance(e, genai_errors.APIError):
        code = e.code or 0
        msg = e.message or ""
        if "api key" in msg.lower() or "api_key" in msg.lower():
            return "Gemini API 金鑰無效。請確認 .env 的 GEMINI_API_KEY。"
        if code in (401, 403):
            return "這把 Gemini API 金鑰沒有使用這個模型的權限。"
        if code == 402:
            return "Gemini 帳戶餘額用完了，請到 Google AI Studio 儲值。"
        if code == 404:
            return f"找不到模型 {config.MODEL}。可以用 `uv run python -m app.cli models` 查你能用的模型，再改 .env 的 TJ_MODEL。"
        if code == 429:
            if "limit: 0" in msg:  # 這個模型完全沒有免費額度，等多久都沒用
                return f"模型 {config.MODEL} 沒有免費額度。請在 .env 的 TJ_MODEL 換一個模型（可以用 `uv run python -m app.cli models` 查）。"
            return "Gemini API 額度用完或請求太多（免費額度有每分鐘、每天的上限），稍等一下再試。"
        if code >= 500:
            return f"Gemini API 暫時有問題（{code}），請稍後再試。"
        return f"Gemini API 錯誤（{code}）：{msg}"
    if isinstance(e, httpx2.HTTPError):
        return "連不上 Gemini API，請檢查網路。"
    if isinstance(e, ValueError) and "key" in str(e).lower():
        return "還沒設定 Gemini API 金鑰：請在 .env 設定 GEMINI_API_KEY。"
    return f"發生錯誤：{type(e).__name__}: {e}"


_API_ERRORS = (genai_errors.APIError, httpx2.HTTPError, ValueError, TypeError)


def _log_usage(tag: str, model: str | None, finish: str, usage) -> None:
    u = usage or types.GenerateContentResponseUsageMetadata()
    log.info(
        "[%s] model=%s finish=%s in=%s out=%s thinking=%s cached=%s",
        tag,
        model or config.MODEL,
        finish,
        u.prompt_token_count,
        u.candidates_token_count,
        u.thoughts_token_count,
        u.cached_content_token_count,
    )


def _text_of(parts) -> str:
    return "".join(p.text for p in parts or [] if p.text and not p.thought)


def _check_finish(finish: str, blocked: str, what: str) -> None:
    if blocked or finish in _BLOCKED:
        raise TurnError(f"{what}被安全機制擋下了。")
    if finish == "RECITATION":
        raise TurnError(f"{what}因為和網路上既有的文字太像（著作權保護）被中斷了，請再試一次。")


# ---------------------------------------------------------------- 出處記號
_OPEN = "【["
_SEP = r"\s*[,，、;；\s]\s*"
_MARK = re.compile(rf"[【\[]\s*([SH]\d+(?:{_SEP}[SH]\d+)*)\s*[】\]]")
_PARTIAL = re.compile(rf"[【\[]\s*(?:[SH]\d*(?:{_SEP}(?:[SH]\d*)?)*)?")
_LABEL = re.compile(r"[SH]\d+")


class CiteStream:
    """把串流文字中的【S3】記號換成 cite 事件。

    記號可能被切在兩段串流中間，所以看到「【」或「[」開頭、可能是記號的片段就先暫存，
    湊完整再判斷；確定不是記號就原樣當文字送出。lookup(編號, 前文) 回傳 cite 內容或 None。
    """

    MAX_HOLD = 40

    def __init__(self, lookup: Callable[[str, str], dict | None]):
        self.lookup = lookup
        self.buf = ""
        self.context = ""  # 最近送出的文字，用來挑出段落中最相關的句子

    def feed(self, text: str) -> list[dict]:
        self.buf += text
        return self._drain(final=False)

    def flush(self) -> list[dict]:
        return self._drain(final=True)

    def _text(self, out: list[dict], s: str) -> None:
        if not s:
            return
        self.context = (self.context + s)[-200:]
        if out and out[-1]["type"] == "text":
            out[-1]["text"] += s
        else:
            out.append({"type": "text", "text": s})

    def _drain(self, final: bool) -> list[dict]:
        out: list[dict] = []
        while self.buf:
            starts = [i for i in (self.buf.find(c) for c in _OPEN) if i >= 0]
            if not starts:
                self._text(out, self.buf)
                self.buf = ""
                break
            i = min(starts)
            self._text(out, self.buf[:i])
            self.buf = self.buf[i:]
            m = _MARK.match(self.buf)
            if m:
                cites = []
                for label in _LABEL.findall(m.group(1)):
                    c = self.lookup(label, self.context)
                    if c and c not in cites:
                        cites.append(c)
                if cites:  # 模型自己編的編號查不到，就把記號直接拿掉
                    out.append({"type": "cite", "citations": cites})
                self.buf = self.buf[m.end():]
                continue
            p = _PARTIAL.match(self.buf)
            if not final and p and p.end() == len(self.buf) and len(self.buf) < self.MAX_HOLD:
                break  # 可能是還沒傳完的記號，等下一段
            self._text(out, self.buf[0])
            self.buf = self.buf[1:]
        return out


_SENT = re.compile(r"[^。！？!?\n]+[。！？!?]?")
_FIELD = re.compile(r"(判定|信心|規則重點|解釋|建議)\s*[:：]")


def _bigrams(s: str) -> set[str]:
    s = re.sub(r"\s+", "", s)
    return {s[i : i + 2] for i in range(len(s) - 1)}


def _clip(s: str, limit: int) -> str:
    s = s.strip()
    return s if len(s) <= limit else s[:limit].rstrip() + "…"


def best_excerpt(text: str, context: str, limit: int = 160) -> str:
    """從段落裡挑出和回答中那句話最相近的句子（以字元雙字組重疊計分）。"""
    sents = [s.strip() for s in _SENT.findall(text) if s.strip()]
    if not sents:
        return _clip(text, limit)
    line = context.split("\n")[-1] or context
    ctx = _bigrams(_FIELD.sub("", line))
    scores = [len(_bigrams(s) & ctx) for s in sents]
    i = max(range(len(sents)), key=lambda k: scores[k])
    if scores[i] == 0:
        return _clip(text, limit)
    out, j = sents[i], i + 1
    while len(out) < 12 and j < len(sents):  # 太短的句子（例如「是。」）補上下一句，才看得出意思
        out += sents[j]
        j += 1
    return _clip(out, limit)


def _register(session: Session, label_prefix: str, source: str, title: str, text: str, label: str | None = None) -> str:
    key = (source, text)
    if label is None:
        label = session.ref_keys.get(key)
    if label is None:
        label = f"{label_prefix}{sum(1 for k in session.refs if k.startswith(label_prefix)) + 1}"
    session.ref_keys[key] = label
    session.refs[label] = {"source": source, "title": title, "text": text}
    return label


def _label_chunk(session: Session, chunk: dict) -> str:
    return _register(session, "S", chunk_source(chunk), chunk_title(chunk), chunk["text"])


def _label_house(session: Session, rule: dict) -> str:
    return _register(session, "H", f"house:{rule['id']}", house_title(rule), rule["text"], label=f"H{rule['id']}")


def _lookup(session: Session, label: str, context: str) -> dict | None:
    ref = session.refs.get(label)
    if ref is None:
        return None
    is_house = ref["source"].startswith("house:")
    return {
        "source": ref["source"],
        "title": ref["title"],
        "cited_text": _clip(ref["text"], 300) if is_house else best_excerpt(ref["text"], context),
    }


# ---------------------------------------------------------------- 裁判問答
@dataclass
class _Reply:
    parts: list = field(default_factory=list)
    finish: str = ""
    blocked: str = ""
    model: str | None = None
    usage: object = None


def _keep(part: types.Part) -> bool:
    return bool(part.text or part.function_call or part.thought_signature)


# 確定沒有產生任何內容就失敗：API 直接回錯誤，或根本沒連上
_UNBILLED = (genai_errors.APIError, httpx2.ConnectError)


def _metered(chunks: Iterator, caller: Caller) -> Iterator:
    """讀完串流並記帳。中途斷掉、或沒拿到用量時不呼叫 end()，帳本就會照預扣金額計。"""
    caller.begin()
    usage = None
    seen = False
    try:
        for chunk in chunks:
            seen = True
            usage = chunk.usage_metadata or usage
            yield chunk
    except _UNBILLED:
        if not seen:
            caller.end(None)
        raise
    if usage is not None:
        caller.end(usage)


def _stream_once(api: genai.Client, caller: Caller, system: str, contents: list, cites: CiteStream) -> Iterator[dict]:
    """送出一次請求，把串流轉成前端事件；generator 的回傳值是 _Reply。"""
    cfg = types.GenerateContentConfig(
        system_instruction=system,
        tools=[SEARCH_DECL],
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        thinking_config=_thinking(config.TRIAL_EFFORT if caller.trial else config.EFFORT_JUDGE),
        max_output_tokens=config.TRIAL_MAX_OUTPUT if caller.trial else 32768,
    )
    reply = _Reply()
    announced = False
    stream = api.models.generate_content_stream(model=config.MODEL, contents=contents, config=cfg)
    for chunk in _metered(stream, caller):
        if chunk.prompt_feedback and chunk.prompt_feedback.block_reason:
            reply.blocked = _name(chunk.prompt_feedback.block_reason)
        reply.usage = chunk.usage_metadata or reply.usage
        reply.model = chunk.model_version or reply.model
        if not chunk.candidates:
            continue
        cand = chunk.candidates[0]
        if cand.finish_reason:
            reply.finish = _name(cand.finish_reason)
        for part in (cand.content.parts if cand.content and cand.content.parts else []):
            if not _keep(part):
                continue
            reply.parts.append(part)
            if part.function_call:
                if not announced:
                    yield {"type": "status", "text": "查規則書中…"}
                    announced = True
            elif part.text and not part.thought:
                yield from cites.feed(part.text)
    yield from cites.flush()
    return reply


def _user_text(question: str, house_rules: list[dict], match: dict | None, session: Session) -> str:
    if house_rules:
        lines = "\n".join(f"[{_label_house(session, r)}] {r['text']}" for r in house_rules)
        house = f"<本桌家規>\n目前啟用 {len(house_rules)} 條家規：\n{lines}\n</本桌家規>"
    else:
        house = "<本桌家規>目前沒有啟用的家規。</本桌家規>"
    return f"{format_match(match)}{house}\n\n玩家問題：{question.strip()}"


def _search_result(session: Session, hits: list[dict]) -> str:
    return "\n\n".join(f"[{_label_chunk(session, h)}] {chunk_title(h)}\n{h['text']}" for h in hits) or NO_HITS


def judge_turn(session: Session, game: dict, question: str, match: dict | None = None, caller: Caller = LOCAL) -> Iterator[dict]:
    """回答一個規則問題。產生的前端事件和 Claude 版相同：
    checkpoint / rollback / status / search / text / cite / done / error
    """
    gdir = store.game_dir(game["id"])
    index = get_index(game["id"], gdir)
    if index is None:
        yield {"type": "error", "text": "這款遊戲的規則書還沒建立索引。"}
        return

    house_rules = [r for r in store.list_house_rules(game["id"], store.side_owner(game, caller.visitor)) if r.get("enabled")]
    system = judge_system(game)
    start_len = len(session.messages)
    session.messages.append(
        types.Content(role="user", parts=[types.Part(text=_user_text(question, house_rules, match, session))])
    )
    finished = False
    try:
        api = client(caller)
        reply = None
        for _ in range(config.TRIAL_MAX_ROUNDS if caller.trial else config.MAX_TOOL_ROUNDS):
            for attempt in range(2 if caller.trial else 3):
                yield {"type": "checkpoint"}
                reply = yield from _stream_once(
                    api, caller, system, session.messages, CiteStream(lambda label, ctx: _lookup(session, label, ctx))
                )
                if reply.finish != "MALFORMED_FUNCTION_CALL":
                    break
                log.warning("Malformed function call, retrying (attempt %d)", attempt + 1)
                yield {"type": "rollback"}
            else:
                raise TurnError("模型回傳的搜尋參數一直解析失敗，請再問一次。")
            _log_usage("judge", reply.model, reply.finish, reply.usage)
            _check_finish(reply.finish, reply.blocked, "這個問題")

            calls = [p.function_call for p in reply.parts if p.function_call]
            if reply.finish == "MAX_TOKENS" and calls:
                raise TurnError("回答被截斷了，請把問題問得更具體一點再試一次。")
            if not calls and not _text_of(reply.parts).strip():
                raise TurnError("模型沒有給出回答，請再問一次。")

            session.messages.append(types.Content(role="model", parts=reply.parts))
            if not calls:
                finished = True
                break

            responses = []
            for fc in calls:
                q = (fc.args or {}).get("query")
                if fc.name != SEARCH_DECL.function_declarations[0].name:
                    result = {"error": f"沒有 {fc.name} 這個工具，只能用 search_rules。"}
                elif not isinstance(q, str) or not q.strip():
                    result = {"error": "缺少 query 參數，請提供搜尋語句再呼叫一次。"}
                else:
                    hits = index.search(q)
                    yield {"type": "search", "query": q, "hits": [chunk_title(h) for h in hits]}
                    result = {"result": _search_result(session, hits)}
                responses.append(types.Part.from_function_response(name=fc.name or "search_rules", id=fc.id, response=result))
            session.messages.append(types.Content(role="user", parts=responses))
        else:
            raise TurnError("查了很多次還是沒有結論，請把問題問得更具體一點。")

        yield {
            "type": "done",
            "stop_reason": reply.finish,
            "model": reply.model or config.MODEL,
            "truncated": reply.finish == "MAX_TOKENS",
        }
    except TurnError as e:
        yield {"type": "error", "text": str(e)}
    except _API_ERRORS as e:
        log.exception("Gemini API call failed")
        yield {"type": "error", "text": _friendly_api_error(e, caller)}
    finally:
        session.last_used = time.time()
        if not finished:
            # 失敗的回合整個撤回，下一次請求的對話紀錄才不會有落單的工具呼叫
            del session.messages[start_len:]


# ---------------------------------------------------------------- 5 分鐘教學
def _generate(tag: str, what: str, system: str, parts: list, effort: str, caller: Caller, **extra) -> str:
    cfg = types.GenerateContentConfig(
        system_instruction=system, thinking_config=_thinking(effort), max_output_tokens=32768, **extra
    )
    try:
        api = client(caller)
        resp = api.models.generate_content(
            model=config.MODEL, contents=[types.Content(role="user", parts=parts)], config=cfg
        )
    except _API_ERRORS as e:
        raise TurnError(_friendly_api_error(e, caller)) from e
    cand = resp.candidates[0] if resp.candidates else None
    finish = _name(cand.finish_reason) if cand else ""
    blocked = _name(resp.prompt_feedback.block_reason) if resp.prompt_feedback else ""
    _log_usage(tag, resp.model_version, finish, resp.usage_metadata)
    _check_finish(finish, blocked, what)
    if finish == "MAX_TOKENS":
        raise TurnError(f"{what}太長被截斷，請再試一次。")
    return _text_of(cand.content.parts if cand and cand.content else [])


def generate_tutorial(game: dict, caller: Caller = LOCAL) -> dict:
    raw = _generate(
        "tutorial",
        "教學生成",
        prompts.TUTORIAL_SYSTEM.format(game=game["name"]),
        [types.Part(text=t) for t in tutorial_texts(game)],
        config.EFFORT_TUTORIAL,
        caller,
        response_mime_type="application/json",
        response_json_schema=prompts.TUTORIAL_SCHEMA,
    )
    try:
        return json.loads(raw)
    except json.JSONDecodeError as e:
        raise TurnError("教學格式解析失敗，請再試一次。") from e


def ocr_page(image_jpeg: bytes, label: str, page_no: int, caller: Caller = LOCAL) -> str:
    """用 Gemini 看圖，把沒有文字層的規則書頁面（掃描、拍照）轉成文字。"""
    return _generate(
        "ocr",
        f"第 {page_no} 頁的圖片辨識",
        prompts.OCR_SYSTEM,
        [types.Part.from_bytes(data=image_jpeg, mime_type="image/jpeg"), types.Part(text=ocr_ask(label, page_no))],
        config.EFFORT_OCR,
        caller,
        media_resolution=types.MediaResolution.MEDIA_RESOLUTION_HIGH,  # 規則書字小又密，用高解析度
    ).strip()


# ---------------------------------------------------------------- 聽不懂
def explain_stream(game: dict, step: dict, times: int = 1, caller: Caller = LOCAL) -> Iterator[dict]:
    cfg = types.GenerateContentConfig(
        system_instruction=prompts.EXPLAIN_SYSTEM.format(game=game["name"]),
        thinking_config=_thinking(config.EFFORT_EXPLAIN),
        max_output_tokens=config.TRIAL_MAX_OUTPUT if caller.trial else 8192,
    )
    finish = blocked = ""
    usage = model = None
    try:
        api = client(caller)
        stream = api.models.generate_content_stream(
            model=config.MODEL, contents=explain_text(game, step, times), config=cfg
        )
        for chunk in _metered(stream, caller):
            if chunk.prompt_feedback and chunk.prompt_feedback.block_reason:
                blocked = _name(chunk.prompt_feedback.block_reason)
            usage = chunk.usage_metadata or usage
            model = chunk.model_version or model
            if not chunk.candidates:
                continue
            cand = chunk.candidates[0]
            if cand.finish_reason:
                finish = _name(cand.finish_reason)
            text = _text_of(cand.content.parts if cand.content else [])
            if text:
                yield {"type": "text", "text": text}
        _log_usage("explain", model, finish, usage)
        _check_finish(finish, blocked, "這段說明")
        yield {"type": "done"}
    except TurnError as e:
        yield {"type": "error", "text": str(e)}
    except _API_ERRORS as e:
        log.exception("explain failed")
        yield {"type": "error", "text": _friendly_api_error(e, caller)}

"""Claude 與 Gemini 共用的部分：錯誤型別、對話狀態、出處標題、提示內容的組裝。

兩個模型後端（llm_claude.py、llm_gemini.py）只負責「怎麼呼叫 API」，
送什麼內容給模型、出處怎麼命名都在這裡，確保換模型時前端看到的格式一致。
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field

from . import config, store
from .transcribe import cached_transcript, fmt_time, transcript_text


class TurnError(Exception):
    """要直接顯示給玩家看的錯誤。"""


@dataclass
class Session:
    game_id: str
    messages: list = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)
    last_used: float = field(default_factory=time.time)
    # Gemini 用：出處編號（S1、H3…）對應到的段落，整段對話共用同一套編號
    refs: dict = field(default_factory=dict)  # 編號 → {source, title, text}
    ref_keys: dict = field(default_factory=dict)  # (source, 原文) → 編號，同一段永遠拿到同一個編號


# ---------------------------------------------------------------- 出處
def chunk_title(chunk: dict) -> str:
    if chunk.get("kind") == "audio":
        return f"{chunk['file']} {fmt_time(chunk['start'])}（教學錄音逐字稿）"
    title = f"{chunk['file']} p.{chunk['page']}"
    return f"{title}｜{chunk['section']}" if chunk.get("section") else title


def chunk_source(chunk: dict) -> str:
    """前端用 source 決定出處標籤的樣式與動作：rule:檔案:頁、audio:檔案:秒、house:編號。"""
    if chunk.get("kind") == "audio":
        return f"audio:{chunk['file_index']}:{int(chunk['start'])}"
    return f"rule:{chunk['file_index']}:{chunk['page']}"


def house_title(rule: dict) -> str:
    return f"本桌家規 #{rule['id']}"


def house_text(rule: dict) -> str:
    return f"{rule['text']}（覆寫原規則：{rule['overrides']}）" if rule.get("overrides") else rule["text"]


def format_match(match: dict | None) -> str:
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


NO_HITS = "找不到相關段落。換個關鍵字再試，或規則書可能沒有寫到。"


# ---------------------------------------------------------------- 5 分鐘教學
def build_fulltext(game_id: str) -> str:
    pages = store.load_pages(game_id)
    return "\n\n".join(f"[{p['file']} p.{p['page']}]\n{p['text']}" for p in pages if p["text"].strip())


def transcripts(game: dict) -> list[tuple[dict, dict]]:
    out = []
    for m in game.get("media", []):
        result = cached_transcript(store.media_path(game["id"], m["name"]))
        if result and result["segments"]:
            out.append((m, result))
    return out


def build_transcripts(game: dict) -> str:
    return "\n\n".join(
        f"<教學錄音 檔名=\"{m['label']}\" 長度=\"{fmt_time(r['duration'])}\">\n{transcript_text(r, m['label'])}\n</教學錄音>"
        for m, r in transcripts(game)
    )


def tutorial_texts(game: dict) -> list[str]:
    """教學生成要送給模型的幾段文字（規則書全文、逐字稿、指示）。"""
    fulltext = build_fulltext(game["id"])
    if not fulltext:
        raise TurnError("沒有規則書內容。")
    trans = build_transcripts(game)
    if len(fulltext) + len(trans) > config.MAX_FULLTEXT_CHARS:
        raise TurnError(
            f"規則書加錄音逐字稿共 {len(fulltext) + len(trans)} 字，超過教學生成上限 {config.MAX_FULLTEXT_CHARS} 字。"
            "可以調高 TJ_MAX_FULLTEXT_CHARS，或只上傳基本規則。"
        )
    texts = [f"<規則書全文>\n{fulltext}\n</規則書全文>"]
    if trans:
        texts.append(f"<教學錄音逐字稿>\n{trans}\n</教學錄音逐字稿>")
    texts.append(
        "請依照指示產生 5 分鐘教學。"
        + ("有附教學錄音逐字稿，請照指示參考老師的講法並整理常見問題。" if trans else "沒有教學錄音，teacher_tip 與 corrections 留空。")
    )
    return texts


def ocr_ask(label: str, page_no: int) -> str:
    return f"這是〈{label}〉第 {page_no} 頁，請轉寫。"


# ---------------------------------------------------------------- 聽不懂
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
    by_label = {m["label"]: r for m, r in transcripts(game)}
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


def explain_text(game: dict, step: dict, times: int = 1, previous_text: str = "") -> str:
    refs = step.get("refs", [])
    source = _pages_for_refs(game["id"], refs)
    audio = _audio_for_refs(game, refs)
    house_rules = [r for r in store.list_house_rules(game["id"]) if r.get("enabled")]
    house_block = (
        "<本桌家規>\n" + "\n".join(f"- #{r['id']} {house_text(r)}" for r in house_rules) + "\n</本桌家規>\n\n"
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
    return (
        (f"<規則書原文>\n{source}\n</規則書原文>\n\n" if source else "")
        + (f"<教學錄音片段>\n{audio}\n</教學錄音片段>\n\n" if audio else "")
        + house_block
        + prev_block
        + f"<教學步驟>\n標題：{step.get('title', '')}\n講稿：{step.get('say', '')}\n{extra}{tip}</教學步驟>\n\n{ask}"
    )


def house_check_prompt(game: dict, draft: str, existing_rules: list[dict], hits: list[dict]) -> str:
    hits_text = "\n\n".join(f"[{chunk_title(h)}]\n{h['text']}" for h in hits) or "（找不到相關規則書段落）"
    active_rules = [r for r in existing_rules if r.get("enabled")]
    rules_text = "\n".join(f"- #{r['id']}：{r['text']}" for r in active_rules) or "（目前沒有其他啟用的家規）"
    return (
        f"<家規草稿>\n{draft.strip()}\n</家規草稿>\n\n"
        f"<現有啟用家規>\n{rules_text}\n</現有啟用家規>\n\n"
        f"<相關規則書段落>\n{hits_text}\n</相關規則書段落>"
    )

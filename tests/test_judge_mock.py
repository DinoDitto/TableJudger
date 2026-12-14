"""不需要 API 金鑰的離線測試：用假的 Claude 串流回應，驗證裁判問答的整個流程。

驗證項目：
- 第一則訊息帶有家規（search_result）與對局狀態
- Claude 呼叫 search_rules → 我們回傳規則書段落（search_result + 引用）
- 串流的文字與原生引用正確轉成前端事件
- 對話紀錄只往後追加，且 tool_use / tool_result 成對
- 請求帶有 server-side fallback beta、effort、自動快取

執行：uv run python tests/test_judge_mock.py
"""

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["TJ_DATA_DIR"] = tempfile.mkdtemp(prefix="tj-test-")
os.environ["TJ_USE_EMBEDDINGS"] = "0"
# 不管 .env 怎麼設，都固定用 Claude 後端與預設值（已存在的環境變數優先於 .env）
os.environ["TJ_PROVIDER"] = "claude"
os.environ["TJ_MODEL"] = "claude-opus-5-5"
os.environ["TJ_EFFORT_JUDGE"] = "medium"

import anthropic  # noqa: E402
import httpx2  # noqa: E402

from app import config, store  # noqa: E402
from app import llm_claude as llm  # noqa: E402  這份測試專門測 Claude 後端
from app.retrieval import GameIndex  # noqa: E402


def sse(events: list[dict]) -> bytes:
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e, ensure_ascii=False)}\n\n" for e in events).encode()


def message_start(i):
    return {
        "type": "message_start",
        "message": {
            "id": f"msg_{i}",
            "type": "message",
            "role": "assistant",
            "model": "claude-opus-5-5",
            "content": [],
            "stop_reason": None,
            "stop_sequence": None,
            "usage": {"input_tokens": 100, "output_tokens": 1},
        },
    }


def thinking_block(index):
    return [
        {"type": "content_block_start", "index": index, "content_block": {"type": "thinking", "thinking": "", "signature": ""}},
        {"type": "content_block_delta", "index": index, "delta": {"type": "signature_delta", "signature": "sig-abc"}},
        {"type": "content_block_stop", "index": index},
    ]


def text_block(index, text, citation=None):
    ev = [{"type": "content_block_start", "index": index, "content_block": {"type": "text", "text": "", "citations": None}}]
    if citation:
        ev.append({"type": "content_block_delta", "index": index, "delta": {"type": "citations_delta", "citation": citation}})
    ev.append({"type": "content_block_delta", "index": index, "delta": {"type": "text_delta", "text": text}})
    ev.append({"type": "content_block_stop", "index": index})
    return ev


def finish(reason):
    return [
        {"type": "message_delta", "delta": {"stop_reason": reason, "stop_sequence": None}, "usage": {"output_tokens": 50}},
        {"type": "message_stop"},
    ]


RESP_TOOL = sse(
    [message_start(1)]
    + thinking_block(0)
    + [
        {"type": "content_block_start", "index": 1, "content_block": {"type": "tool_use", "id": "toolu_1", "name": "search_rules", "input": {}}},
        {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": '{"query": "建造'}},
        {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": ' 太空港 每回合"}'}},
        {"type": "content_block_stop", "index": 1},
    ]
    + finish("tool_use")
)

CITATION = {
    "type": "search_result_location",
    "cited_text": "每回合最多只能建造一個太空港。",
    "source": "rule:0:3",
    "title": "規則書 p.3｜行動階段",
    "search_result_index": 0,
    "start_block_index": 0,
    "end_block_index": 1,
}

RESP_ANSWER = sse(
    [message_start(2)]
    + thinking_block(0)
    + text_block(1, "判定：不行，一回合只能蓋一個太空港。\n信心：高\n規則重點：")
    + text_block(2, "每回合最多只能建造一個太空港", CITATION)
    + text_block(3, "。\n解釋：建造行動有上限，就算還有第二個行動也不能再蓋。\n建議：第二個行動可以改成移動或交易。")
    + finish("end_turn")
)

requests: list[dict] = []


def handler(request: httpx2.Request) -> httpx2.Response:
    body = json.loads(request.content)
    requests.append({"headers": dict(request.headers), "body": body})
    payload = RESP_TOOL if len(requests) == 1 else RESP_ANSWER
    return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=payload)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    llm._client = anthropic.Anthropic(
        api_key="test-key", http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler))
    )

    # 建一個假遊戲與索引
    config.GAMES_DIR.mkdir(parents=True, exist_ok=True)
    game = store.create_game("測試遊戲")
    chunks = [
        {"id": "0-3-0", "file_index": 0, "file": "規則書", "page": 3, "section": "行動階段",
         "text": "建造太空港：支付 1 礦石、1 香料、1 晶片。每回合最多只能建造一個太空港。"},
        {"id": "0-4-1", "file_index": 0, "file": "規則書", "page": 4, "section": "事件卡",
         "text": "事件卡可以在你自己的回合中任何時候打出，打出不算一個行動。"},
    ]
    GameIndex.build(store.game_dir(game["id"]), chunks)
    store.update_game(game["id"], status="ready")
    store.add_house_rule(game["id"], "抽牌階段可以先看下一張")

    session = llm.Session(game_id=game["id"])
    match = {"players": ["小明", "小華"], "current": 1, "round": 3, "log": [{"round": 3, "player": "小華", "text": "建造太空港"}]}
    events = list(llm.judge_turn(session, store.get_game(game["id"]), "一回合可以蓋兩個港口嗎", match))
    for e in events:
        print("EVENT", json.dumps(e, ensure_ascii=False))

    # ---- 前端事件 ----
    types = [e["type"] for e in events]
    assert "error" not in types, events
    assert types[-1] == "done"
    search = next(e for e in events if e["type"] == "search")
    assert search["query"] == "建造 太空港 每回合", search
    assert search["hits"][0].startswith("規則書 p.3"), search
    text = "".join(e["text"] for e in events if e["type"] == "text")
    assert text.startswith("判定：不行") and "建議：" in text, text
    cites = [c for e in events if e["type"] == "cite" for c in e["citations"]]
    assert cites == [{"source": "rule:0:3", "title": "規則書 p.3｜行動階段", "cited_text": "每回合最多只能建造一個太空港。"}], cites

    # ---- 送出的請求 ----
    assert len(requests) == 2
    first = requests[0]
    assert "server-side-fallback-2026-07-01" in first["headers"].get("anthropic-beta", "")
    b = first["body"]
    assert b["model"] == "claude-opus-5-5" and b["fallbacks"] == "default"
    assert b["output_config"] == {"effort": config.EFFORT_JUDGE}
    assert b["cache_control"] == {"type": "ephemeral"}
    assert b["tools"][0]["name"] == "search_rules" and b["tools"][0]["eager_input_streaming"] is True
    assert "thinking" not in b and "temperature" not in b
    user0 = b["messages"][0]["content"]
    assert user0[0]["type"] == "search_result" and user0[0]["source"] == "house:1"
    assert "小華" in user0[-1]["text"] and "一回合可以蓋兩個港口嗎" in user0[-1]["text"]

    second = requests[1]["body"]
    assert second["system"] == b["system"] and second["tools"] == b["tools"], "前綴必須維持不變"
    msgs = second["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"]
    assert msgs[1]["content"][0]["type"] == "thinking" and msgs[1]["content"][0]["signature"] == "sig-abc"
    tr = msgs[2]["content"][0]
    assert tr["type"] == "tool_result" and tr["tool_use_id"] == "toolu_1"
    assert tr["content"][0]["type"] == "search_result" and tr["content"][0]["source"] == "rule:0:3"
    assert tr["content"][0]["citations"] == {"enabled": True}

    # ---- 對話紀錄 ----
    roles = [m["role"] for m in session.messages]
    assert roles == ["user", "assistant", "user", "assistant"], roles

    # ---- 失敗時整個回合要撤回 ----
    before = len(session.messages)

    def broken(request):
        return httpx2.Response(500, json={"type": "error", "error": {"type": "api_error", "message": "boom"}})

    llm._client = anthropic.Anthropic(
        api_key="test-key",
        max_retries=0,
        http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(broken)),
    )
    events = list(llm.judge_turn(session, store.get_game(game["id"]), "再問一題", None))
    assert events[-1]["type"] == "error", events
    assert len(session.messages) == before, "失敗的回合應該被撤回"
    print("錯誤訊息：", events[-1]["text"])

    print("\nALL PASSED")


if __name__ == "__main__":
    main()

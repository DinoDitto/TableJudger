"""不需要 API 金鑰的離線測試：用假的 Gemini HTTP 回應，驗證 Gemini 後端的整個流程。

驗證項目：
- 出處記號【S1】被切在兩段串流中間也能正確轉成 cite 事件；模型亂編的編號會被拿掉
- 裁判：第一則訊息帶有家規 [H#] 與對局狀態；呼叫 search_rules → 回傳編號過的段落
- 模型回覆（含思考簽章 thoughtSignature）原封不動送回下一次請求
- 模型在同一次回覆呼叫好幾次 search_rules：同一輪全部查完、依序回傳結果
- 失敗（500、429）時整個回合撤回，對話紀錄不變
- MALFORMED_FUNCTION_CALL 會 rollback 後重試
- 教學用 JSON schema 結構化輸出；RECITATION、SAFETY 會變成看得懂的錯誤
- 圖片辨識送出 JPEG 與高解析度設定；聽不懂串流

執行：uv run python tests/test_gemini_mock.py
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
# 不管 .env 怎麼設，都固定用 Gemini 後端與預設值（已存在的環境變數優先於 .env）；
# 測試全程用假的 HTTP 回應，不會用到 .env 裡的真金鑰。
os.environ["TJ_PROVIDER"] = "gemini"
os.environ["TJ_MODEL"] = "gemini-3.8-flash"
for k, v in {"JUDGE": "medium", "TUTORIAL": "medium", "EXPLAIN": "low", "OCR": "low"}.items():
    os.environ[f"TJ_EFFORT_{k}"] = v

import httpx2  # noqa: E402
from google import genai  # noqa: E402
from google.genai import types  # noqa: E402

from app import config, llm, store  # noqa: E402
from app import llm_gemini as gm  # noqa: E402
from app.llm_common import Session, TurnError  # noqa: E402
from app.retrieval import GameIndex  # noqa: E402

failures: list[str] = []


def check(cond, label):
    print(("PASS " if cond else "FAIL ") + label)
    if not cond:
        failures.append(label)


# ---------------------------------------------------------------- 假的 Gemini
def chunk(parts, finish=None):
    cand = {"content": {"role": "model", "parts": parts}}
    if finish:
        cand["finishReason"] = finish
    return {"candidates": [cand], "modelVersion": "gemini-test", "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5}}


def sse(*chunks) -> httpx2.Response:
    body = "".join(f"data: {json.dumps(c, ensure_ascii=False)}\n\n" for c in chunks)
    return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=body.encode())


def error(code, status, message):
    return httpx2.Response(code, json={"error": {"code": code, "status": status, "message": message}})


queue: list = []
requests: list[dict] = []


def handler(request: httpx2.Request) -> httpx2.Response:
    requests.append({"url": str(request.url), "body": json.loads(request.content)})
    if not queue:
        return error(500, "INTERNAL", "queue empty")
    r = queue.pop(0)
    return r() if callable(r) else r


def use_fake_client():
    gm._client = genai.Client(
        api_key="test-key", http_options=types.HttpOptions(httpx_client=httpx2.Client(transport=httpx2.MockTransport(handler)))
    )


# ---------------------------------------------------------------- 測試
def thinking_level(body):
    t = body["generationConfig"].get("thinkingConfig", {})
    return t.get("thinkingLevel") or t.get("thinking_level")  # 兩種寫法 API 都接受


def merged(events):
    """相鄰的文字事件合併，方便比較不同切法的結果。"""
    out = []
    for e in events:
        if e["type"] == "text" and out and out[-1]["type"] == "text":
            out[-1] = {"type": "text", "text": out[-1]["text"] + e["text"]}
        else:
            out.append(dict(e))
    return out


def test_cite_stream():
    refs = {"S1": {"source": "rule:0:3"}, "H2": {"source": "house:2"}}

    def lookup(label, ctx):
        return dict(refs[label]) if label in refs else None

    text = "可以【S1】。不行【S1、H2】，亂編【S9】。[規則書 p.3] 保留【註】也保留。結尾【S"

    def run(pieces):
        cs = gm.CiteStream(lookup)
        out = []
        for p in pieces:
            out += cs.feed(p)
        out += cs.flush()
        return merged(out)

    whole = run([text])
    check("".join(e["text"] for e in whole if e["type"] == "text") == "可以。不行，亂編。[規則書 p.3] 保留【註】也保留。結尾【S",
          "記號被拿掉、一般括號與未完成的記號原樣保留")
    check([e["citations"] for e in whole if e["type"] == "cite"] == [[refs["S1"]], [refs["S1"], refs["H2"]]],
          "【S1、H2】拆成兩個出處，亂編的【S9】被丟掉")
    check(all(run(list(text)) == whole for _ in [0]), "一個字一個字送進來，結果和一次送完相同")
    for cut in range(1, len(text)):
        if run([text[:cut], text[cut:]]) != whole:
            check(False, f"在第 {cut} 個字切開時結果不同")
            break
    else:
        check(True, "在任何位置切成兩段，結果都相同")
    # 出處記號要接在它前面的文字之後
    first_cite = next(i for i, e in enumerate(whole) if e["type"] == "cite")
    check(whole[first_cite - 1]["text"].endswith("可以"), "cite 事件緊接在被引用的那句話之後")


def test_best_excerpt():
    text = "建造太空港：支付 1 礦石、1 香料、1 晶片。每回合最多只能建造一個太空港。蓋好後立刻得 1 分。"
    got = gm.best_excerpt(text, "判定：不行，一回合只能蓋一個太空港")
    check(got == "每回合最多只能建造一個太空港。", f"挑出最相關的句子（得到：{got}）")
    check(gm.best_excerpt("短。", "完全無關") == "短。", "沒有相關句子時退回段落開頭")


def make_game():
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
    rule = store.add_house_rule(game["id"], "抽牌階段可以先看下一張")
    return store.get_game(game["id"]), rule


def test_judge(game, rule):
    hid = rule["id"]
    queue[:] = [
        sse(chunk([{"functionCall": {"name": "search_rules", "args": {"query": "建造 太空港 每回合"}}, "thoughtSignature": "c2lnMQ=="}], "STOP")),
        sse(
            chunk([{"text": "判定：不行，一回合只能蓋一個太空港【S"}]),
            chunk([{"text": f"1】\n信心：高\n規則重點：每回合最多只能建造一個太空港【S1】；可以先看牌【H{hid}】【S9】\n"}]),
            chunk([{"text": "解釋：建造有上限 [規則書 p.3]。\n建議：改做別的。", "thoughtSignature": "c2lnMg=="}], "STOP"),
        ),
    ]
    requests.clear()
    session = Session(game_id=game["id"])
    match = {"players": ["小明", "小華"], "current": 1, "round": 2, "log": [{"round": 2, "player": "小明", "text": "蓋了一個太空港"}]}
    events = list(llm.judge_turn(session, game, "一回合可以蓋兩個太空港嗎", match))
    types_ = [e["type"] for e in events]
    print("  events:", types_)

    check(llm.PROVIDER == "gemini" and llm.judge_turn is gm.judge_turn, "TJ_PROVIDER=gemini 時 llm 指向 Gemini 後端")
    check({"type": "status", "text": "查規則書中…"} in events, "看到工具呼叫時顯示「查規則書中…」")
    search = next((e for e in events if e["type"] == "search"), None)
    check(search and search["query"] == "建造 太空港 每回合" and search["hits"], "search 事件帶有關鍵字與命中段落")
    text = "".join(e["text"] for e in events if e["type"] == "text")
    check("【" not in text and "[規則書 p.3]" in text and text.startswith("判定：不行"), "回答文字乾淨、一般括號保留")
    cites = [c for e in events if e["type"] == "cite" for c in e["citations"]]
    check([c["source"] for c in cites] == ["rule:0:3", "rule:0:3", f"house:{hid}"], f"出處正確（{[c['source'] for c in cites]}）")
    check(cites[0]["cited_text"] == "每回合最多只能建造一個太空港。" and cites[0]["title"] == "規則書 p.3｜行動階段",
          "規則書出處挑出相關句子與標題")
    check(cites[2]["cited_text"] == "抽牌階段可以先看下一張", "家規出處帶家規全文")
    check(events[-1]["type"] == "done" and events[-1]["model"] == "gemini-test" and not events[-1]["truncated"], "最後是 done")

    check(len(requests) == 2, "共送出兩次請求（查規則 → 回答）")
    first = requests[0]["body"]
    check("streamGenerateContent" in requests[0]["url"], "裁判用串流")
    check("出處編號" in json.dumps(first["systemInstruction"], ensure_ascii=False), "系統提示含出處編號規則")
    check(first["tools"][0]["functionDeclarations"][0]["name"] == "search_rules", "宣告 search_rules 工具")
    check(thinking_level(first) == "MEDIUM", "effort=medium → thinkingLevel=MEDIUM")
    user_text = first["contents"][0]["parts"][0]["text"]
    check(f"[H{hid}] 抽牌階段可以先看下一張" in user_text and "<對局狀態>" in user_text and "小華" in user_text,
          "第一則訊息帶有家規編號與對局狀態")
    second = requests[1]["body"]["contents"]
    check([c["role"] for c in second] == ["user", "model", "user"], "第二次請求的對話順序是 user → model → user")
    check(second[1]["parts"][0].get("thoughtSignature") == "c2lnMQ==", "思考簽章原封不動送回")
    fr = second[2]["parts"][0]["functionResponse"]
    check(fr["name"] == "search_rules" and "[S1] 規則書 p.3｜行動階段" in fr["response"]["result"], "工具結果帶有段落編號")
    check(len(session.messages) == 4 and session.messages[-1].role == "model", "對話紀錄有 4 則，最後是模型回答")
    return session


def test_failures(game, session):
    n = len(session.messages)
    queue[:] = [error(500, "INTERNAL", "boom")]
    events = list(llm.judge_turn(session, game, "再問一題", None))
    check(events[-1] == {"type": "error", "text": "Gemini API 暫時有問題（500），請稍後再試。"}, f"500 顯示友善錯誤（{events[-1]}）")
    check(len(session.messages) == n, "失敗的回合整個撤回")

    queue[:] = [error(429, "RESOURCE_EXHAUSTED", "quota")]
    events = list(llm.judge_turn(session, game, "再問一題", None))
    check("額度" in events[-1].get("text", ""), "429 提示額度用完")

    queue[:] = [error(429, "RESOURCE_EXHAUSTED", "Quota exceeded for metric: "
                      "generativelanguage.googleapis.com/generate_content_free_tier_requests, limit: 0, model: gemini-x")]
    events = list(llm.judge_turn(session, game, "再問一題", None))
    check("沒有免費額度" in events[-1].get("text", ""), "模型沒有免費額度（limit: 0）時提示換模型")

    queue[:] = [error(400, "INVALID_ARGUMENT", "API key not valid. Please pass a valid API key.")]
    events = list(llm.judge_turn(session, game, "再問一題", None))
    check("金鑰無效" in events[-1].get("text", ""), "金鑰錯誤提示檢查 GEMINI_API_KEY")

    queue[:] = [error(404, "NOT_FOUND", "models/x is not found")]
    events = list(llm.judge_turn(session, game, "再問一題", None))
    check("app.cli models" in events[-1].get("text", ""), "找不到模型時提示用 models 指令查")

    queue[:] = [sse(chunk([{"text": ""}], "SAFETY"))]
    events = list(llm.judge_turn(session, game, "再問一題", None))
    check("安全機制" in events[-1].get("text", ""), "SAFETY 顯示被擋下")
    check(len(session.messages) == n, "這些失敗都沒有留下對話紀錄")

    queue[:] = [
        sse(chunk([{"text": ""}], "MALFORMED_FUNCTION_CALL")),
        sse(chunk([{"text": "判定：可以\n信心：高"}], "STOP")),
    ]
    events = list(llm.judge_turn(session, game, "事件卡算行動嗎", None))
    types_ = [e["type"] for e in events]
    check("rollback" in types_ and types_[-1] == "done", f"格式錯誤的工具呼叫會 rollback 後重試（{types_}）")
    check(len(session.messages) == n + 2, "成功的回合加入 2 則紀錄")


def test_parallel_search(game):
    """提示詞要模型把要查的事放在同一次回覆一起查：同一輪查完、依序回傳，整題只送兩次請求。"""
    queue[:] = [
        sse(chunk([
            {"functionCall": {"id": "call_a", "name": "search_rules", "args": {"query": "建造 太空港"}}, "thoughtSignature": "c2lnUA=="},
            {"functionCall": {"id": "call_b", "name": "search_rules", "args": {"query": "事件卡 打出"}}},
        ], "STOP")),
        sse(chunk([{"text": "判定：可以打事件卡，但不能再蓋太空港【S1】【S2】\n信心：高"}], "STOP")),
    ]
    requests.clear()
    session = Session(game_id=game["id"])
    events = list(llm.judge_turn(session, game, "蓋完太空港還能打事件卡嗎", None))
    print("  events:", [e["type"] for e in events])

    first = requests[0]["body"]
    check("一起呼叫" in json.dumps(first["systemInstruction"], ensure_ascii=False)
          and "一起呼叫" in first["tools"][0]["functionDeclarations"][0]["description"],
          "系統提示與工具說明都要求同一次回覆一起查")
    check(len(requests) == 2, f"兩件事在同一輪查完，整題只送兩次請求（實際 {len(requests)} 次）")
    check([e["query"] for e in events if e["type"] == "search"] == ["建造 太空港", "事件卡 打出"], "依呼叫順序產生兩個 search 事件")
    check(sum(e == {"type": "status", "text": "查規則書中…"} for e in events) == 1, "同一輪只顯示一次「查規則書中…」")
    check(events[-1]["type"] == "done", "最後是 done")

    model, results = requests[1]["body"]["contents"][1:3]
    calls = [p["functionCall"] for p in model["parts"]]
    check([c["args"]["query"] for c in calls] == ["建造 太空港", "事件卡 打出"]
          and model["parts"][0].get("thoughtSignature") == "c2lnUA==" and "thoughtSignature" not in model["parts"][1],
          "兩個呼叫原樣送回，思考簽章留在第一個")
    frs = [p["functionResponse"] for p in results["parts"]]
    check([f.get("id") for f in frs] == ["call_a", "call_b"] and [f["name"] for f in frs] == ["search_rules"] * 2,
          f"兩個工具結果依序回傳，id 對得上（{[f.get('id') for f in frs]}）")
    check("[S1] 規則書 p.3｜行動階段" in frs[0]["response"]["result"] and "[S2] 規則書 p.4｜事件卡" in frs[1]["response"]["result"],
          "各自帶回自己的段落與編號")
    check(len(session.messages) == 4, "對話紀錄有 4 則")


def test_tutorial_ocr_explain(game):
    gm.tutorial_texts = lambda g: ["<規則書全文>\n內容\n</規則書全文>", "請依照指示產生 5 分鐘教學。"]
    tutorial = {"steps": [], "terms": []}
    queue[:] = [httpx2.Response(200, json=chunk([{"text": json.dumps(tutorial)}], "STOP"))]
    requests.clear()
    check(llm.generate_tutorial(game) == tutorial, "教學 JSON 解析成功")
    cfg = requests[0]["body"]["generationConfig"]
    check(cfg.get("responseMimeType") == "application/json" and cfg.get("responseJsonSchema", {}).get("required"),
          "教學用 JSON schema 結構化輸出")
    check("generateContent" in requests[0]["url"] and "stream" not in requests[0]["url"], "教學不用串流")

    for finish, words in (("RECITATION", "著作權"), ("MAX_TOKENS", "截斷")):
        queue[:] = [httpx2.Response(200, json=chunk([{"text": "{"}], finish))]
        try:
            llm.generate_tutorial(game)
            check(False, f"{finish} 應該丟出錯誤")
        except TurnError as e:
            check(words in str(e), f"{finish} 變成看得懂的錯誤（{e}）")

    queue[:] = [httpx2.Response(200, json=chunk([{"text": "  爆炸貓 規則\n第一段  "}], "STOP"))]
    requests.clear()
    check(llm.ocr_page(b"\xff\xd8fakejpeg", "規則書", 2) == "爆炸貓 規則\n第一段", "圖片辨識回傳文字")
    body = requests[0]["body"]
    parts = body["contents"][0]["parts"]
    check((parts[0]["inlineData"].get("mimeType") or parts[0]["inlineData"].get("mime_type")) == "image/jpeg" and "第 2 頁" in parts[1]["text"], "送出 JPEG 與頁碼說明")
    check(body["generationConfig"].get("mediaResolution") == "MEDIA_RESOLUTION_HIGH", "圖片辨識用高解析度")
    check(thinking_level(body) == "LOW", "圖片辨識 effort=low")

    gm.explain_text = lambda g, s, t: "請重講"
    queue[:] = [sse(chunk([{"text": "想像"}]), chunk([{"text": "成一副牌。"}], "STOP"))]
    events = list(llm.explain_stream(game, {"title": "目標"}, 1))
    check([e["type"] for e in events] == ["text", "text", "done"] and "".join(e.get("text", "") for e in events) == "想像成一副牌。",
          "聽不懂串流")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    use_fake_client()
    test_cite_stream()
    test_best_excerpt()
    game, rule = make_game()
    session = test_judge(game, rule)
    test_failures(game, session)
    test_parallel_search(game)
    test_tutorial_ocr_explain(game)
    print()
    if failures:
        print(f"{len(failures)} FAILED")
        sys.exit(1)
    print("ALL PASSED")


if __name__ == "__main__":
    main()

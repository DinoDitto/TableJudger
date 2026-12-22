"""不需要 API 金鑰的離線測試：公開試用模式（TJ_PUBLIC=1）的權限、額度與金鑰處理。

驗證項目：
- 每一條帶 game_id 的路由：別人的遊戲一律 404；示範遊戲改不了；家規不互通
- 每人、每 IP、每日、累計上限；同時送出很多題也擠不過去；中斷時保留預扣；API 沒計費的失敗不扣次數；1/1 換價
- 自備金鑰：不扣試用、失敗不會改用伺服器的金鑰、不寫進 log 和 data/、換金鑰就換對話
- 上傳限制：沒金鑰、太大、太多頁、錄音、太多款；過期清除只刪訪客的遊戲

執行：uv run python tests/test_public.py
"""

import io
import json
import logging
import os
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
DATA = Path(tempfile.mkdtemp(prefix="tj-public-"))
TRIAL_KEY = "TRIALKEY-server-secret-000000"
SERVER_KEY = "SERVERKEY-must-never-be-used-1"
KEY_A = "OWNKEY-visitor-a-0000000000001"
KEY_A2 = "OWNKEY-visitor-a-0000000000002"
KEY_B = "OWNKEY-visitor-b-0000000000001"
for k in [k for k in os.environ if k.startswith("TJ_")]:
    del os.environ[k]
os.environ.update(
    TJ_DATA_DIR=str(DATA), TJ_USE_EMBEDDINGS="0", TJ_PROVIDER="gemini", TJ_MODEL="gemini-3.8-flash", TJ_PUBLIC="1",
    TJ_TRIAL_API_KEY=TRIAL_KEY, GEMINI_API_KEY=SERVER_KEY, TJ_COOKIE_SECURE="0",
)

import httpx2  # noqa: E402
import pymupdf  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from google import genai  # noqa: E402
from google.genai import types  # noqa: E402

from app import config, llm, main, store, usage  # noqa: E402
from app import llm_gemini as gm  # noqa: E402
from app.retrieval import GameIndex  # noqa: E402

# .env 可能有設定，測試固定用這些值
config.TRIAL_PER_VISITOR, config.TRIAL_PER_IP_DAY = 5, 20
config.TRIAL_DAILY_TWD, config.TRIAL_TOTAL_TWD, config.TRIAL_RESERVE_TWD = 15.0, 80.0, 2.0
config.TRIAL_CONCURRENT = 2

logs = io.StringIO()
logging.getLogger().addHandler(logging.StreamHandler(logs))
failures: list[str] = []


def check(cond, label):
    print(("PASS " if cond else "FAIL ") + label)
    if not cond:
        failures.append(label)


# ---------------------------------------------------------------- 假的 Gemini：記下每次用哪把金鑰
keys_used: list[str] = []
bodies: list[dict] = []
reply: dict = {"fn": None}


def answer(text="判定：可以【S1】\n信心：高", tin=3000, tout=300, thinking=200, with_usage=True):
    data = {"candidates": [{"content": {"role": "model", "parts": [{"text": text}]}, "finishReason": "STOP"}]}
    if with_usage:
        data["usageMetadata"] = {"promptTokenCount": tin, "candidatesTokenCount": tout, "thoughtsTokenCount": thinking}
    return data


def respond(request, data):
    if "stream" in str(request.url):
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=f"data: {json.dumps(data)}\n\n".encode())
    return httpx2.Response(200, json=data)


def handler(request):
    keys_used.append(request.headers.get("x-goog-api-key", ""))
    bodies.append(json.loads(request.content))
    if reply["fn"]:
        r = reply["fn"](request)
        if r is not None:
            return r
    if "responseJsonSchema" in bodies[-1].get("generationConfig", {}):
        return respond(request, answer(json.dumps({"steps": [], "terms": []})))
    return respond(request, answer())


def api_error(code, message="boom"):
    return lambda request: httpx2.Response(code, json={"error": {"code": code, "status": "X", "message": message}})


gm._keyed_client = lambda key: genai.Client(
    api_key=key, http_options=types.HttpOptions(httpx_client=httpx2.Client(transport=httpx2.MockTransport(handler)))
)


# ---------------------------------------------------------------- 工具
def new_client(ip="1.1.1.1"):
    c = TestClient(main.app, client=(ip, 5000))
    c.get("/api/access")
    return c


def own(key):
    return {"X-Gemini-Key": key}


def ask(c, game_id, key=None, question="可以嗎", **extra):
    r = c.post("/api/chat", json={"game_id": game_id, "question": question, **extra}, headers=own(key) if key else {})
    events = [json.loads(line[6:]) for line in r.text.splitlines() if line.startswith("data: ")] if r.status_code == 200 else []
    return r, events


def left(c):
    return c.get("/api/access").json()["trial"]["left"]


def pdf(pages=1):
    doc = pymupdf.open()
    for i in range(pages):
        doc.new_page().insert_textbox((50, 50, 500, 700), f"Rule {i}. " + "Each player draws one card per turn and may play it. " * 8)
    return doc.tobytes()


def upload(c, key, data=None, name="我的遊戲", filename="r.pdf", headers=None):
    return c.post("/api/games", data={"name": name}, files={"files": (filename, data or pdf())}, headers={**own(key), **(headers or {})} if key else headers)


def wait_ready(game_id, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        try:
            if store.get_game(game_id)["status"] != "indexing" and store.get_tutorial(game_id)["status"] in ("ready", "error"):
                return store.get_game(game_id)
        except KeyError:
            pass
        time.sleep(0.05)
    raise TimeoutError(game_id)


def reset_usage():
    with usage._db() as con:
        con.execute("DELETE FROM usage")


def rows():
    with usage._db() as con:
        return con.execute("SELECT open, counted, twd FROM usage ORDER BY id").fetchall()


def make_demo():
    game = store.create_game("示範遊戲")
    chunks = [{"id": "0-1-0", "file_index": 0, "file": "規則書", "page": 1, "section": "行動", "text": "每回合可以抽一張牌。"}]
    GameIndex.build(store.game_dir(game["id"]), chunks)
    store.save_pages(game["id"], [{"file": "規則書", "page": 1, "text": "每回合可以抽一張牌。", "ocr": False}])
    store.set_tutorial(game["id"], status="ready", data={"steps": [{"title": "目標", "say": "贏", "refs": []}], "terms": []})
    store.update_game(game["id"], status="ready", demo=True)
    return game["id"]


# ---------------------------------------------------------------- 測試
def test_gate(demo):
    raw = TestClient(main.app, client=("9.9.9.9", 1))
    r = raw.get("/")
    cookie = r.headers.get("set-cookie", "")
    check("tj_vid=" in cookie and "HttpOnly" in cookie and "SameSite=Lax" in cookie, "首頁發給訪客 HttpOnly cookie")
    check("script-src 'self' 'sha256-" in r.headers.get("content-security-policy", ""), "首頁帶有 CSP")
    config.COOKIE_SECURE = True
    r2 = TestClient(main.app).get("/")
    check("; Secure" in r2.headers.get("set-cookie", ""), "預設 cookie 只走 HTTPS")
    config.COOKIE_SECURE = False
    check(raw.get("/docs").status_code == 404 and raw.get("/openapi.json").status_code == 404, "API 文件頁關閉")
    check(raw.get("/api/access", headers=own("bad key!")).status_code == 400, "格式不對的金鑰直接退回")
    check(raw.post("/api/chat", content=b"x" * 70_000, headers={"content-type": "application/json"}).status_code == 413, "過大的請求被擋")

    def stream():
        for _ in range(80):
            yield b"x" * 1024

    check(raw.post("/api/chat", content=stream(), headers={"content-type": "application/json"}).status_code in (400, 413),
          "沒標示長度的過大請求也被擋")


def test_isolation(demo):
    a, b = new_client("2.0.0.1"), new_client("2.0.0.2")
    r = upload(a, KEY_A)
    check(r.status_code == 200 and "owner" not in r.json() and r.json()["can_edit"], "有金鑰可以上傳；回應不含擁有者代號")
    gid = r.json()["id"]
    game = wait_ready(gid)
    check(game["status"] == "ready" and store.get_tutorial(gid)["status"] == "ready", f"背景工作用自備金鑰完成（{game.get('error')}）")
    check(set(keys_used) == {KEY_A}, "讀規則書、產生教學只用上傳者的金鑰")

    check({g["id"] for g in a.get("/api/games").json()} == {gid, demo}, "A 看得到自己的和示範遊戲")
    check({g["id"] for g in b.get("/api/games").json()} == {demo}, "B 只看得到示範遊戲")
    check("owner" not in a.get("/api/games").text and "owner" not in a.get(f"/api/games/{gid}").text, "清單與內容都不含擁有者代號")

    # 自動列舉所有帶 game_id 的路由：以後新增路由忘了檢查權限，這裡會失敗
    fill = {"game_id": gid, "filename": "r.pdf", "name": "x.m4a", "label": "規則書", "page": "1", "rule_id": "1"}
    payload = {"explain": {"step": 0}, "house_rules": {"text": "x"}, "{rule_id}": {"text": "x"}}
    seen, leaks, demo_writes = 0, [], []
    writes_ok = ("explain", "house_rules", "{rule_id}")
    for route in main.app.routes:
        if "{game_id}" not in getattr(route, "path", ""):
            continue
        tail = route.path.rsplit("/", 1)[-1]
        for method in route.methods - {"HEAD", "OPTIONS"}:
            seen += 1
            kw = {"files": {"files": ("r.pdf", pdf())}} if tail == "files" else {"json": payload[tail]} if tail in payload and method != "GET" and method != "DELETE" else {}
            url = route.path.format(**fill) + ("?q=draw" if tail == "search" else "")
            code = b.request(method, url, headers=own(KEY_B), **kw).status_code
            if code != 404:
                leaks.append((method, route.path, code))
            if method != "GET" and tail not in writes_ok:
                durl = route.path.format(**{**fill, "game_id": demo})
                code = b.request(method, durl, headers=own(KEY_B), **kw).status_code
                if code != 403:
                    demo_writes.append((method, route.path, code))
    check(seen >= 18 and not leaks, f"別人的遊戲：{seen} 條路由全部 404 {leaks}")
    check(not demo_writes, f"示範遊戲不能改、不能刪 {demo_writes}")
    check(ask(b, gid, KEY_B)[0].status_code == 404, "不能對別人的遊戲提問")
    check(b.post("/api/feedback", json={"game_id": gid, "verdict": "ok"}).status_code == 404, "不能對別人的遊戲送回饋")
    check(store.get_game(gid)["status"] == "ready" and store.get_game(demo)["demo"], "被攻擊後兩款遊戲都還在")

    a.post(f"/api/games/{demo}/house_rules", json={"text": "A 的家規"})
    check(len(a.get(f"/api/games/{demo}/house_rules").json()) == 1 and b.get(f"/api/games/{demo}/house_rules").json() == [],
          "示範遊戲的家規各自獨立")
    a.post("/api/feedback", json={"game_id": demo, "verdict": "wrong"})
    check(b.get(f"/api/games/{demo}").json()["feedback"]["wrong"] == 0 and a.get(f"/api/games/{demo}").json()["feedback"]["wrong"] == 1,
          "回饋統計各自獨立")
    bodies.clear()
    ask(a, demo, KEY_A)
    ask(b, demo, KEY_B)
    texts = [json.dumps(x["contents"], ensure_ascii=False) for x in bodies]
    check("A 的家規" in texts[0] and "A 的家規" not in texts[1], "提問時只帶入自己的家規")
    check(a.post(f"/api/games/{demo}/house_rules", json={"text": "長" * 201}).status_code == 400, "家規有長度上限")
    return a, gid


def test_trial(demo, a, gid):
    reset_usage()
    c = new_client("3.0.0.1")
    keys_used.clear()
    bodies.clear()
    big = {"players": ["名" * 99] * 50, "round": "文" * 999, "log": [{"text": "字" * 300}] * 20, "junk": "x" * 100}
    r, ev = ask(c, demo, match=big)
    check(ev and ev[-1]["type"] == "done" and keys_used == [TRIAL_KEY], "沒有金鑰時用試用金鑰回答示範遊戲")
    cfg = bodies[0]["generationConfig"]
    level = cfg["thinkingConfig"].get("thinkingLevel") or cfg["thinkingConfig"].get("thinking_level")
    check(cfg["maxOutputTokens"] == config.TRIAL_MAX_OUTPUT and level == "LOW", "試用限制輸出長度與思考深度")
    check(len(json.dumps(bodies[0]["contents"], ensure_ascii=False)) < 3000, "塞很長的對局狀態會被截短")
    expect = usage.cost_twd(types.GenerateContentResponseUsageMetadata(prompt_token_count=3000, candidates_token_count=300, thoughts_token_count=200), config.MODEL)
    check(abs(rows()[0][2] - expect) < 1e-9 and rows()[0][0] == 0, f"依實際 token（含思考）結算 NT${expect:.3f}")
    U = types.GenerateContentResponseUsageMetadata
    check(usage._tokens(U(prompt_token_count=100, candidates_token_count=20, total_token_count=500)) == (100, 400),
          "思考 token 沒單獨回報時，用總數回推")
    check(ask(c, demo, question="長" * 301)[0].status_code == 400 and left(c) == 4, "問題太長被擋，不扣次數")
    check(ask(c, gid)[0].status_code == 404, "試用不能碰別人的遊戲")
    r, _ = ask(a, gid)
    check(r.status_code == 401 and r.headers["x-tj-code"] == "key_required", "自己上傳的遊戲沒帶金鑰，不能用試用額度")
    check(upload(c, None).status_code == 401, "沒有金鑰不能上傳")

    r = c.post(f"/api/games/{demo}/tutorial/explain", json={"step": 0, "times": 1})
    check('"done"' in r.text and left(c) == 3, "「聽不懂」也算一次")
    for _ in range(3):
        ask(c, demo)
    n = len(keys_used)
    r, _ = ask(c, demo)
    check(r.status_code == 429 and r.headers["x-tj-code"] == "key_required" and len(keys_used) == n, "第 6 次被擋，沒有送出請求")
    _, ev = ask(c, demo, KEY_A)
    check(ev and ev[-1]["type"] == "done" and keys_used[-1] == KEY_A, "用完後填自己的金鑰就能繼續")

    # 失敗與中斷
    reset_usage()
    c = new_client("3.0.0.2")
    reply["fn"] = api_error(400, "API key not valid. secret-detail")
    _, ev = ask(c, demo)
    check(ev[-1]["type"] == "error" and "secret-detail" not in ev[-1]["text"] and ".env" not in ev[-1]["text"], "試用失敗的訊息不洩漏細節")
    check(left(c) == 5 and rows()[0][2] == 0, "API 沒計費的失敗不扣次數也不扣錢")
    reply["fn"] = lambda req: respond(req, answer(with_usage=False))
    ask(c, demo)
    check(left(c) == 4 and rows()[-1][2] == 2.0, "拿不到用量時保留預扣")
    reply["fn"] = None
    meter = usage.reserve("f" * 32, "3.0.0.9", "judge")
    caller = llm.Caller(visitor="f" * 32, key=TRIAL_KEY, meter=meter)
    gen = llm.judge_turn(llm.Session(game_id=demo), store.get_game(demo), "可以嗎", None, caller)
    while next(gen)["type"] != "text":
        pass
    gen.close()  # 玩家中途關掉頁面
    caller.finish()
    check(rows()[-1] == (0, 1, 2.0), "串流中途斷線：保留預扣、釋出名額")


def test_limits(demo):
    reset_usage()
    # 同時送出：同一位訪客 12 題一起來，最多同時 2 題，總數不會超過 5
    gate = threading.Event()
    reply["fn"] = lambda req: gate.wait(5) and None
    c = new_client("4.0.0.1")
    vid = c.cookies["tj_vid"]

    def one(_):
        t = TestClient(main.app, client=("4.0.0.1", 1), cookies={"tj_vid": vid})
        return ask(t, demo)[0].status_code

    with ThreadPoolExecutor(12) as ex:
        futures = [ex.submit(one, i) for i in range(12)]
        time.sleep(1.5)
        gate.set()
        codes = [f.result() for f in futures]
    reply["fn"] = None
    check(codes.count(200) == 2 and codes.count(429) == 10, f"12 題同時送出，只有 2 題通過（{codes.count(200)}）")

    # 預扣搶名額：直接對帳本開 40 條執行緒
    reset_usage()
    config.TRIAL_CONCURRENT = 999

    def grab(i):
        try:
            usage.reserve(f"{i:032x}", f"5.0.{i}.1", "judge")
            return True
        except usage.LimitError:
            return False

    with ThreadPoolExecutor(40) as ex:
        got = sum(ex.map(grab, range(40)))
    check(got == 7, f"每日 15 元、每次預扣 2 元：40 人同時搶只放行 7 個（{got}）")
    r, _ = ask(new_client("4.0.0.2"), demo)
    check(r.status_code == 429 and "今天" in r.json()["detail"], "超過每日上限就停止試用")

    with usage._db() as con:
        con.execute("DELETE FROM usage")
        con.execute("INSERT INTO usage (at,day,visitor,ip,kind,open,counted,twd) VALUES (0,'2026-01-01','x','x','judge',0,1,78.5)")
    r, _ = ask(new_client("4.0.0.3"), demo)
    check(r.status_code == 429 and "總額度" in r.json()["detail"], "超過累計上限就停止試用")

    reset_usage()
    config.TRIAL_PER_IP_DAY = 3
    codes = [ask(new_client("4.0.0.4"), demo)[0].status_code for _ in range(4)]
    check(codes == [200, 200, 200, 429], f"清掉 cookie 也過不了同 IP 每日上限（{codes}）")
    with usage._db() as con:
        same = usage._ip_tag(con, "2001:db8:1:2::1") == usage._ip_tag(con, "2001:db8:1:2:ffff::9")
        diff = usage._ip_tag(con, "2001:db8:1:2::1") != usage._ip_tag(con, "2001:db8:1:3::1")
    check(same and diff, "IPv6 以 /64 為單位計算")
    config.TRIAL_PER_IP_DAY, config.TRIAL_CONCURRENT = 20, 2

    check(usage.price_for(config.MODEL, "2026-12-31") == (0.75, 0.075, 3.75) and usage.price_for(config.MODEL, "2027-01-01") == (1.5, 0.15, 7.5),
          "2027/1/1 起自動換新單價")
    old, config.MODEL = config.MODEL, "gemini-unknown"
    check(not usage.trial_status("a" * 32)["enabled"], "單價表沒有的模型會停用試用")
    config.MODEL = old

    reset_usage()
    usage.reserve("a" * 32, "6.0.0.1", "judge")
    usage.close_stale()
    check(rows() == [(0, 1, 2.0)], "伺服器重啟：未結算的保留預扣、釋出名額")


def test_own_key(demo):
    reset_usage()
    c = new_client("7.0.0.1")
    keys_used.clear()
    _, ev = ask(c, demo, KEY_B)
    sid = ev[0]["session_id"]
    check(rows() == [] and left(c) == 5, "自備金鑰不扣試用")
    bodies.clear()
    ask(c, demo, KEY_B, session_id=sid)
    check(len(bodies[0]["contents"]) == 3, "同一把金鑰接著聊")
    bodies.clear()
    ask(c, demo, KEY_A2, session_id=sid)
    check(len(bodies[0]["contents"]) == 1, "換金鑰就開新對話")
    bodies.clear()
    ask(new_client("7.0.0.2"), demo, KEY_B, session_id=sid)
    check(len(bodies[0]["contents"]) == 1, "別的訪客拿到 session_id 也接不上")

    for code, words in ((400, "無效"), (402, "儲值"), (429, "額度"), (403, "不能使用")):
        reply["fn"] = api_error(code, "API key not valid" if code == 400 else "nope")
        keys_used.clear()
        _, ev = ask(c, demo, KEY_B)
        check(words in ev[-1].get("text", "") and set(keys_used) == {KEY_B}, f"{code}：直接報錯，沒有改用伺服器的金鑰（{ev[-1].get('text')}）")
    reply["fn"] = None
    try:
        gm.client()
        check(False, "公開模式沒有金鑰時不該有 client")
    except llm.TurnError:
        check(True, "公開模式不會默默用 GEMINI_API_KEY")


def test_upload_limits():
    c = new_client("8.0.0.1")
    check(upload(c, KEY_A, pdf(41)).status_code == 400, "超過 40 頁被擋")
    check(upload(c, KEY_A, b"%PDF-garbage").status_code == 400, "壞掉的 PDF 被擋")
    r = c.post("/api/games", data={"name": "x"}, files=[("files", ("r.pdf", pdf())), ("files", ("a.m4a", b"audio"))], headers=own(KEY_A))
    check(r.status_code == 400 and "錄音" in r.json()["detail"], "公開版不收錄音")
    check(upload(c, KEY_A, b"%PDF" + b"0" * (21 * 1024 * 1024)).status_code == 413, "超過 20MB 被擋")
    check(len(c.get("/api/games").json()) == 1, "被擋的上傳沒有留下遊戲")
    ids = []
    for _ in range(3):
        ids.append(upload(c, KEY_A).json()["id"])
        wait_ready(ids[-1])
    check(upload(c, KEY_A).status_code == 400, "第 4 款被擋")
    r = c.post(f"/api/games/{ids[0]}/files", files={"files": ("more.pdf", pdf(40))}, headers=own(KEY_A))
    check(r.status_code == 400, "分次加檔也不能超過 40 頁")
    return ids


def test_expire(demo, ids):
    local = store.create_game("本機建立的")["id"]
    for g in (demo, local, ids[0]):
        store.update_game(g, created_at=time.time() - 15 * 86400)
    gone = store.purge_expired(14 * 86400)
    left_ids = {g["id"] for g in store.list_games()}
    check(gone == [ids[0]] and {demo, local, *ids[1:]} <= left_ids, "過期清除只刪訪客上傳的遊戲")


def test_restart(ids):
    from app import jobs

    store.update_game(ids[1], status="indexing")
    store.set_tutorial(ids[2], status="generating")
    jobs.start()
    check(store.get_game(ids[1])["status"] == "error" and store.get_tutorial(ids[2])["status"] == "error", "重啟後未完成的工作標成請重試")


def test_no_key_leak():
    found = [str(p) for p in DATA.rglob("*") if p.is_file() and any(k.encode() in p.read_bytes() for k in (KEY_A, KEY_A2, KEY_B, TRIAL_KEY))]
    check(not found, f"data/ 裡找不到任何金鑰 {found}")
    check(not any(k in logs.getvalue() for k in (KEY_A, KEY_A2, KEY_B, TRIAL_KEY, SERVER_KEY)), "log 裡找不到任何金鑰")
    check("OWNKEY" not in repr(llm.Caller(key=KEY_A)), "Caller 印出來不含金鑰")


def run():
    sys.stdout.reconfigure(encoding="utf-8")
    main.access.RateLimit.allow, allow = (lambda self, ip: True), main.access.RateLimit.allow
    demo = make_demo()
    with TestClient(main.app):  # 啟動 lifespan（背景工作）
        test_gate(demo)
        a, gid = test_isolation(demo)
        test_trial(demo, a, gid)
        test_limits(demo)
        test_own_key(demo)
        ids = test_upload_limits()
        test_expire(demo, ids)
        test_restart(ids)
        main.access.RateLimit.allow = allow
        c = new_client("10.0.0.1")
        codes = [c.get(f"/api/games/{demo}/search?q=a").status_code for _ in range(45)]
        check(codes[:40] == [200] * 40 and codes[-1] == 429, "同一 IP 操作太頻繁會被限速")
    test_no_key_leak()
    check(SERVER_KEY not in keys_used, "從頭到尾沒用過 GEMINI_API_KEY")
    print()
    if failures:
        print(f"{len(failures)} FAILED")
        sys.exit(1)
    print("ALL PASSED")


if __name__ == "__main__":
    run()

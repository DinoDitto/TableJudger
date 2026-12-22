"""命令列工具：不開網頁也能匯入規則書、測試檢索。

uv run python -m app.cli add "遊戲名稱" rule_book/xxx.pdf [更多.pdf]
uv run python -m app.cli list
uv run python -m app.cli search <game_id> "這張跟這張可以同時出嗎"
uv run python -m app.cli tutorial <game_id>
uv run python -m app.cli models          列出你的金鑰能用的模型
uv run python -m app.cli demo <game_id>  設成公開版的示範遊戲（加 --off 取消）
uv run python -m app.cli usage           看試用金鑰花了多少
"""

import argparse
import json
import os
import sys
from pathlib import Path

from . import config, jobs, llm, store, usage
from .retrieval import get_index


def _caller() -> llm.Caller:
    """命令列是主人自己在用：公開模式下也明確用 .env 的金鑰（優先用自己的，沒有才用試用金鑰）。"""
    if not config.PUBLIC:
        return llm.LOCAL
    return llm.Caller(key=os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or config.TRIAL_API_KEY)


def set_demo(game_id: str, on: bool) -> None:
    game = store.get_game(game_id)
    if on:
        if game.get("media"):
            sys.exit("這款遊戲有教學錄音。示範遊戲是公開的，錄音和逐字稿會被所有人看到；請另外建一款只有規則書的。")
        if game.get("owner"):
            sys.exit("這是訪客上傳的遊戲，不能拿來當示範。")
        if game["status"] != "ready" or store.get_tutorial(game_id).get("status") != "ready":
            sys.exit("索引或教學還沒完成。先執行 app.cli tutorial <game_id>。")
    store.update_game(game_id, demo=on)
    print(f"{game['name']}（{game_id}）{'已設成示範遊戲' if on else '不再是示範遊戲'}")


def show_usage() -> None:
    s = usage.summary()
    print(f"試用累計 NT${s['total_twd']:.2f} / {config.TRIAL_TOTAL_TWD:g}（每日上限 {config.TRIAL_DAILY_TWD:g}）")
    for day, n, people, twd, tin, tout in s["days"]:
        print(f"  {day}  {n:>3} 次  {people:>3} 人  NT${twd:.2f}  輸入 {tin}  輸出 {tout}")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    config.GAMES_DIR.mkdir(parents=True, exist_ok=True)
    ap = argparse.ArgumentParser(prog="tablejudger")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="建立遊戲並匯入規則書 PDF（含建立索引，不產生教學）")
    a.add_argument("name")
    a.add_argument("pdfs", nargs="+", type=Path)
    sub.add_parser("list")
    s = sub.add_parser("search")
    s.add_argument("game_id")
    s.add_argument("query")
    s.add_argument("-k", type=int, default=config.TOP_K)
    t = sub.add_parser("tutorial", help="產生 5 分鐘教學（需要 API 金鑰）")
    t.add_argument("game_id")
    sub.add_parser("models", help="列出目前的金鑰能用的模型（依 TJ_PROVIDER）")
    w = sub.add_parser("transcribe", help="把教學錄音轉成逐字稿（本機 Whisper，結果會快取給網頁版使用）")
    w.add_argument("audio", nargs="+", type=Path)
    d = sub.add_parser("demo", help="設成公開版的示範遊戲")
    d.add_argument("game_id")
    d.add_argument("--off", action="store_true")
    sub.add_parser("usage", help="看試用金鑰花了多少")
    args = ap.parse_args()

    if args.cmd == "demo":
        return set_demo(args.game_id, not args.off)
    if args.cmd == "usage":
        return show_usage()

    if args.cmd == "transcribe":
        from . import transcribe as tr

        for audio in args.audio:
            last = [-1]

            def progress(p, last=last):
                if int(p * 10) > last[0]:
                    last[0] = int(p * 10)
                    print(f"  {audio.name}: {p:.0%}", flush=True)

            result = tr.transcribe(audio, progress=progress)
            segs = result["segments"]
            print(f"{audio.name}: {tr.fmt_time(result['duration'])}，{len(segs)} 段，"
                  f"{sum(len(s['text']) for s in segs)} 字（{result['device']}）")
        return

    if args.cmd == "models":
        list_models()
        return

    if args.cmd == "add":
        game = store.create_game(args.name)
        for pdf in args.pdfs:
            store.add_file(game["id"], pdf.name, pdf.read_bytes())
        jobs.run_index(game["id"], _caller())
        meta = store.get_game(game["id"])
        print(json.dumps(meta, ensure_ascii=False, indent=2))
    elif args.cmd == "list":
        for g in store.list_games():
            print(f"{g['id']}  {g['status']:<8} {g['chunk_count']:>4} chunks  {g['name']}")
    elif args.cmd == "search":
        index = get_index(args.game_id, store.game_dir(args.game_id))
        if index is None:
            sys.exit("索引尚未建立")
        for h in index.search(args.query, k=args.k):
            print(f"\n[{h['score']}] {llm.chunk_title(h)}\n{h['text'][:200]}")
    elif args.cmd == "tutorial":
        jobs.run_tutorial(args.game_id, _caller())
        print(json.dumps(store.get_tutorial(args.game_id), ensure_ascii=False, indent=2))


def list_models() -> None:
    print(f"目前使用：{config.PROVIDER} / {config.MODEL}\n")
    if config.PROVIDER == "gemini":
        from .llm_gemini import client

        api = client(_caller())
        for m in api.models.list():
            actions = m.supported_actions or []
            if "generateContent" in actions:
                print(f"{m.name.removeprefix('models/'):<40} {m.display_name or ''}")
    else:
        from .llm_claude import client

        for m in client().models.list():
            print(f"{m.id:<40} {m.display_name}")


if __name__ == "__main__":
    main()

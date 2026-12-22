"""以資料夾存每款遊戲的資料（不需要資料庫）。

data/games/<game_id>/
  meta.json          遊戲名稱、檔案清單、索引狀態
  files/*.pdf        上傳的規則書（可多份：基本規則、擴充、FAQ；截圖會合併成一份 PDF）
  media/*            教學錄音（m4a、mp3…），逐字稿快取在 data/cache/transcripts/
  pages.json         逐頁文字（教學生成用全文）
  chunks.json        檢索切塊
  embeddings.npy     切塊向量
  tutorial.json      5 分鐘教學（快取）
  house_rules.json   本桌家規
  feedback.jsonl     「OK / 判錯了」紀錄（之後可算判定正確率）

公開模式的示範遊戲大家共用，所以家規和回饋改存在各訪客自己的資料夾：
data/visitors/<訪客>/<game_id>/{house_rules.json, feedback.jsonl}
"""

from __future__ import annotations

import json
import re
import shutil
import threading
import time
import uuid
from pathlib import Path

from . import config

_lock = threading.RLock()


def _now() -> float:
    return round(time.time(), 3)


def _retry(fn, tries: int = 20, delay: float = 0.02):
    """Windows：背景索引在替換 meta.json 的同時網頁剛好在讀，open／replace 會短暫 PermissionError，稍等重試。"""
    for i in range(tries):
        try:
            return fn()
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(delay)


def _read(path: Path, default):
    if not path.exists():
        return default
    return json.loads(_retry(lambda: path.read_text(encoding="utf-8")))


def _write(path: Path, data) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    _retry(lambda: tmp.replace(path))


def game_dir(game_id: str) -> Path:
    if not re.fullmatch(r"[a-f0-9]{8,32}", game_id):
        raise KeyError(game_id)
    return config.GAMES_DIR / game_id


def side_owner(game: dict, visitor: str) -> str:
    """這款遊戲的家規、回饋要存在誰名下。空字串 = 跟著遊戲走（本機模式、自己上傳的遊戲）。"""
    return visitor if game.get("demo") and visitor else ""


def _side_dir(game_id: str, owner: str = "") -> Path:
    d = game_dir(game_id)
    if not owner:
        return d
    if not re.fullmatch(r"[a-f0-9]{32}", owner):
        raise KeyError(owner)
    return config.DATA_DIR / "visitors" / owner / game_id


# ---------------- games ----------------
def list_games() -> list[dict]:
    if not config.GAMES_DIR.exists():
        return []
    games = []
    for d in config.GAMES_DIR.iterdir():
        meta = _read(d / "meta.json", None)
        if meta:
            games.append(meta)
    return sorted(games, key=lambda g: g["created_at"], reverse=True)


def get_game(game_id: str) -> dict:
    meta = _read(game_dir(game_id) / "meta.json", None)
    if meta is None:
        raise KeyError(game_id)
    return meta


def create_game(name: str, owner: str = "") -> dict:
    game_id = uuid.uuid4().hex[:12]
    d = game_dir(game_id)
    (d / "files").mkdir(parents=True)
    meta = {
        "id": game_id,
        "name": name.strip(),
        "created_at": _now(),
        "files": [],
        "media": [],
        "status": "empty",  # empty | indexing | ready | error
        "status_detail": "",
        "error": None,
        "chunk_count": 0,
        "page_count": 0,
        "embed_model": None,
    }
    if owner:
        meta["owner"] = owner
    _write(d / "meta.json", meta)
    return meta


def update_game(game_id: str, **fields) -> dict:
    with _lock:
        meta = get_game(game_id)
        meta.update(fields)
        _write(game_dir(game_id) / "meta.json", meta)
        return meta


def delete_game(game_id: str) -> None:
    shutil.rmtree(game_dir(game_id), ignore_errors=True)


def safe_filename(name: str, ext: str = ".pdf") -> str:
    name = Path(name).name
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name).strip() or f"file{ext}"
    if not name.lower().endswith(ext):
        name += ext
    return name


def _unique(filename: str, existing: set[str]) -> str:
    p = Path(filename)
    n = 2
    while filename in existing:
        filename, n = f"{p.stem}_{n}{p.suffix}", n + 1
    return filename


def add_file(game_id: str, filename: str, data: bytes) -> dict:
    """加入一份規則書 PDF。"""
    with _lock:
        meta = get_game(game_id)
        filename = _unique(safe_filename(filename), {f["name"] for f in meta["files"]})
        (game_dir(game_id) / "files" / filename).write_bytes(data)
        # 第一份檔案在出處上顯示為「規則書」，其他用檔名
        label = "規則書" if not meta["files"] else Path(filename).stem
        meta["files"].append({"name": filename, "label": label, "pages": 0, "uploaded_at": _now()})
        _write(game_dir(game_id) / "meta.json", meta)
        return meta


def remove_file(game_id: str, filename: str) -> dict:
    with _lock:
        meta = get_game(game_id)
        meta["files"] = [f for f in meta["files"] if f["name"] != filename]
        p = game_dir(game_id) / "files" / safe_filename(filename)
        if p.exists():
            p.unlink()
        _write(game_dir(game_id) / "meta.json", meta)
        return meta


def add_media(game_id: str, filename: str, data: bytes) -> dict:
    """加入一個教學錄音檔。"""
    with _lock:
        meta = get_game(game_id)
        meta.setdefault("media", [])
        ext = Path(filename).suffix.lower() or ".m4a"
        filename = _unique(safe_filename(filename, ext), {m["name"] for m in meta["media"]})
        d = game_dir(game_id) / "media"
        d.mkdir(exist_ok=True)
        (d / filename).write_bytes(data)
        meta["media"].append(
            {"name": filename, "label": Path(filename).stem, "duration": 0, "segments": 0, "uploaded_at": _now()}
        )
        _write(game_dir(game_id) / "meta.json", meta)
        return meta


def remove_media(game_id: str, filename: str) -> dict:
    with _lock:
        meta = get_game(game_id)
        meta["media"] = [m for m in meta.get("media", []) if m["name"] != filename]
        p = game_dir(game_id) / "media" / Path(filename).name
        if p.exists():
            p.unlink()
        _write(game_dir(game_id) / "meta.json", meta)
        return meta


def media_path(game_id: str, filename: str) -> Path:
    return game_dir(game_id) / "media" / Path(filename).name


def save_pages(game_id: str, pages: list[dict]) -> None:
    _write(game_dir(game_id) / "pages.json", pages)


def load_pages(game_id: str) -> list[dict]:
    return _read(game_dir(game_id) / "pages.json", [])


# ---------------- tutorial ----------------
def get_tutorial(game_id: str) -> dict:
    return _read(game_dir(game_id) / "tutorial.json", {"status": "none"})


def set_tutorial(game_id: str, **fields) -> dict:
    with _lock:
        t = get_tutorial(game_id)
        t.update(fields, updated_at=_now())
        _write(game_dir(game_id) / "tutorial.json", t)
        return t


# ---------------- house rules ----------------
def list_house_rules(game_id: str, owner: str = "") -> list[dict]:
    return _read(_side_dir(game_id, owner) / "house_rules.json", [])


def add_house_rule(game_id: str, text: str, note: str = "", source: str = "manual", owner: str = "") -> dict:
    with _lock:
        rules = list_house_rules(game_id, owner)
        rule = {
            "id": max((r["id"] for r in rules), default=0) + 1,
            "text": text.strip(),
            "note": note.strip(),
            "source": source,  # manual | correction | not_in_rulebook
            "enabled": True,
            "created_at": _now(),
        }
        rules.append(rule)
        d = _side_dir(game_id, owner)
        d.mkdir(parents=True, exist_ok=True)
        _write(d / "house_rules.json", rules)
        return rule


def update_house_rule(game_id: str, rule_id: int, owner: str = "", **fields) -> dict:
    with _lock:
        rules = list_house_rules(game_id, owner)
        for r in rules:
            if r["id"] == rule_id:
                r.update({k: v for k, v in fields.items() if v is not None})
                _write(_side_dir(game_id, owner) / "house_rules.json", rules)
                return r
        raise KeyError(rule_id)


def delete_house_rule(game_id: str, rule_id: int, owner: str = "") -> None:
    with _lock:
        before = list_house_rules(game_id, owner)
        rules = [r for r in before if r["id"] != rule_id]
        if len(rules) != len(before):
            _write(_side_dir(game_id, owner) / "house_rules.json", rules)


# ---------------- feedback ----------------
def add_feedback(game_id: str, record: dict, owner: str = "") -> None:
    with _lock:
        d = _side_dir(game_id, owner)
        d.mkdir(parents=True, exist_ok=True)
        with open(d / "feedback.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({**record, "at": _now()}, ensure_ascii=False) + "\n")


def feedback_stats(game_id: str, owner: str = "") -> dict:
    path = _side_dir(game_id, owner) / "feedback.jsonl"
    stats = {"ok": 0, "wrong": 0}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            v = json.loads(line).get("verdict")
            if v in stats:
                stats[v] += 1
    return stats


# ---------------- 公開模式：過期清除 ----------------
def purge_expired(max_age: float) -> list[str]:
    """刪掉訪客上傳超過 max_age 秒的遊戲，以及太久沒動的示範遊戲家規。
    只動有 owner 的遊戲：示範遊戲和本機建立的遊戲不會被刪。"""
    cutoff = time.time() - max_age
    gone = [g["id"] for g in list_games() if g.get("owner") and not g.get("demo") and g["created_at"] < cutoff]
    for game_id in gone:
        delete_game(game_id)
    visitors = config.DATA_DIR / "visitors"
    with _lock:  # 避免剛好有人正在寫家規
        for d in visitors.iterdir() if visitors.exists() else []:
            times = [f.stat().st_mtime for f in d.rglob("*") if f.is_file()]
            if max(times, default=0) < cutoff:
                shutil.rmtree(d, ignore_errors=True)
    return gone

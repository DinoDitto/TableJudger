"""PDF 規則書 → 逐頁文字 → 帶章節標題的段落切塊。

設計重點：
- 切塊不跨頁，這樣每個出處都能精準對應到單一頁碼。
- 用字體大小偵測章節標題，把「目前章節」記在切塊上一起做檢索，
  讓「戰鬥」章節裡沒寫「戰鬥」兩字的段落也找得到（簡化版 contextual retrieval）。
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf

from . import config


class IngestError(Exception):
    pass


@dataclass
class Page:
    file: str
    page: int  # 1-based
    blocks: list[tuple[str, bool]] = field(default_factory=list)  # (段落文字, 是否為標題)
    needs_ocr: bool = False  # 整頁是圖片（掃描檔、手機拍照）、沒有文字層

    @property
    def text(self) -> str:
        return "\n".join(f"## {t}" if h else t for t, h in self.blocks)


_SENT_SPLIT = re.compile(r"(?<=[。！？；!?;])|(?<=\.)\s+")
_PAGE_NUM = re.compile(r"^\s*[-–—]?\s*\d{1,3}\s*[-–—]?\s*$")


def _join_lines(lines: list[str]) -> str:
    """同一段落內的換行：中文直接接，英數之間補空白。"""
    out = ""
    for line in lines:
        line = line.strip()
        if not line:
            continue
        if out and out[-1].isascii() and out[-1].isalnum() and line[0].isascii() and line[0].isalnum():
            out += " "
        out += line
    return out


_SENT_END = tuple("。！？：；」』）.!?:;)")


def _merge_wrapped(blocks: list[tuple[str, float, bool]]) -> list[tuple[str, float, bool]]:
    """有些 PDF 每一行都是獨立區塊：同字級、上一塊沒有句尾標點時，視為同一段落接起來。"""
    merged: list[tuple[str, float, bool]] = []
    for text, size, bold in blocks:
        if merged:
            prev_text, prev_size, prev_bold = merged[-1]
            if abs(prev_size - size) < 0.5 and prev_bold == bold and not prev_text.endswith(_SENT_END):
                merged[-1] = (_join_lines([prev_text, text]), prev_size, prev_bold)
                continue
        merged.append((text, size, bold))
    return merged


def extract_pages(pdf_path: Path, label: str) -> list[Page]:
    doc = pymupdf.open(pdf_path)
    raw: list[list[tuple[str, float, bool]]] = []  # 每頁的 (段落文字, 最大字級, 是否全粗體)
    image_only: list[bool] = []
    size_counter: Counter[float] = Counter()

    for page in doc:
        image_only.append(len(page.get_text().strip()) < 50 and bool(page.get_images()))
        blocks_out = []
        for block in page.get_text("dict", sort=True).get("blocks", []):
            if block.get("type") != 0:  # 0 = 文字區塊
                continue
            lines_text, max_size, all_bold = [], 0.0, True
            for line in block.get("lines", []):
                spans = [s for s in line.get("spans", []) if s.get("text", "").strip()]
                if not spans:
                    continue
                lines_text.append("".join(s["text"] for s in spans))
                for s in spans:
                    size = round(s["size"], 1)
                    size_counter[size] += len(s["text"].strip())
                    max_size = max(max_size, size)
                    all_bold = all_bold and bool(s.get("flags", 0) & 16)
            text = _join_lines(lines_text)
            if text and not _PAGE_NUM.match(text):
                blocks_out.append((text, max_size, all_bold))
        raw.append(_merge_wrapped(blocks_out))
    doc.close()

    body = size_counter.most_common(1)[0][0] if size_counter else 0  # 出現最多的字級 = 內文
    pages = []
    for i, blocks in enumerate(raw):
        if image_only[i]:
            pages.append(Page(file=label, page=i + 1, needs_ocr=True))
            continue
        pages.append(
            Page(
                file=label,
                page=i + 1,
                blocks=[
                    (t, len(t) <= 40 and (size >= body * 1.18 or (bold and size >= body)))
                    for t, size, bold in blocks
                ],
            )
        )
    return pages


def render_page_image(pdf_path: Path, page_no: int, max_edge: int = 2576, max_tokens: int = 4700) -> bytes:
    """把一頁轉成 JPEG 給模型看。

    尺寸取模型能看清楚的上限（長邊 2576px、約 4784 個視覺 token，
    token 數 = ceil(寬/28) × ceil(高/28)），規則書字小，解析度越高辨識越準。
    """
    doc = pymupdf.open(pdf_path)
    page = doc[page_no - 1]
    w, h = page.rect.width, page.rect.height
    scale = max_edge / max(w, h)
    while math.ceil(w * scale / 28) * math.ceil(h * scale / 28) > max_tokens:
        scale *= 0.97
    data = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale)).tobytes("jpeg", jpg_quality=88)
    doc.close()
    return data


def count_pages(path: Path) -> int:
    with pymupdf.open(path) as doc:
        return doc.page_count


def check_uploads(pdfs: list[bytes], images: list[bytes], pages_left: int) -> None:
    """公開模式：寫入之前先確認打得開、頁數沒超過、圖片解開後不會吃光記憶體。"""
    pages = len(images)
    for data in pdfs:
        try:
            with pymupdf.open(stream=data, filetype="pdf") as doc:
                if doc.needs_pass:
                    raise IngestError("這份 PDF 有密碼保護，請先解除再上傳")
                pages += doc.page_count
        except IngestError:
            raise
        except Exception as e:  # noqa: BLE001
            raise IngestError("無法讀取這份 PDF，檔案可能壞了") from e
    if pages > pages_left:
        raise IngestError(f"公開版每款遊戲還能再加 {max(pages_left, 0)} 頁，這次共 {pages} 頁")
    for data in images:
        try:
            info = pymupdf.image_profile(data)
            pixels = info["width"] * info["height"]
        except Exception as e:  # noqa: BLE001
            raise IngestError("無法讀取圖片，請改用 JPG 或 PNG") from e
        if pixels > 60_000_000:
            raise IngestError("圖片太大了，請縮小到 6000 萬畫素以內")


def images_to_pdf(images: list[bytes]) -> bytes:
    """把多張規則書截圖（依上傳順序）合併成一份 PDF，之後走同一條 OCR 流程。"""
    out = pymupdf.open()
    for data in images:
        try:
            img = pymupdf.open(stream=data)
            out.insert_pdf(pymupdf.open("pdf", img.convert_to_pdf()))
            img.close()
        except Exception as e:  # noqa: BLE001
            raise IngestError(f"無法讀取圖片（支援 JPG、PNG、WebP 等）：{e}") from e
    data = out.tobytes()
    out.close()
    return data


def blocks_from_text(text: str) -> list[tuple[str, bool]]:
    """把 OCR 轉寫結果（標題以「## 」開頭、一段一行）轉成段落區塊。"""
    blocks = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("#"):
            blocks.append((line.lstrip("#").strip(), True))
        else:
            blocks.append((line, False))
    return blocks


def _split_long(text: str, limit: int) -> list[str]:
    if len(text) <= limit:
        return [text]
    pieces, buf = [], ""
    for sent in _SENT_SPLIT.split(text):
        if not sent:
            continue
        if len(buf) + len(sent) > limit and buf:
            pieces.append(buf)
            buf = ""
        while len(sent) > limit:  # 沒有標點的超長句，硬切
            pieces.append(sent[:limit])
            sent = sent[limit:]
        buf += sent
    if buf:
        pieces.append(buf)
    return pieces


def chunk_pages(pages: list[Page], file_index: int, limit: int | None = None) -> list[dict]:
    limit = limit or config.CHUNK_CHARS
    chunks: list[dict] = []
    section = ""  # 章節會延續到下一頁，直到遇到新標題
    for page in pages:
        buf: list[str] = []

        def flush():
            text = "\n".join(buf).strip()
            if text:
                chunks.append(
                    {
                        "id": f"{file_index}-{page.page}-{len(chunks)}",
                        "file_index": file_index,
                        "file": page.file,
                        "page": page.page,
                        "section": section,
                        "text": text,
                    }
                )
            buf.clear()

        for text, is_heading in page.blocks:
            if is_heading:
                flush()
                section = text
                continue
            for piece in _split_long(text, limit):
                if buf and sum(len(b) for b in buf) + len(piece) > limit:
                    flush()
                buf.append(piece)
        flush()
    return chunks


def ingest_pdf(
    pdf_path: Path,
    label: str,
    file_index: int,
    ocr: Callable[[Path, int], str] | None = None,
) -> tuple[list[Page], list[dict]]:
    """ocr(pdf_path, page_no) 用來辨識沒有文字層的頁面（掃描檔、拍照）。"""
    pages = extract_pages(pdf_path, label)
    for p in pages:
        if p.needs_ocr:
            if ocr is None:
                raise IngestError(f"「{label}」第 {p.page} 頁是圖片，沒有文字層，需要啟用圖片辨識。")
            p.blocks = blocks_from_text(ocr(pdf_path, p.page))
    total = sum(len(p.text) for p in pages)
    if total < 100:
        raise IngestError(f"「{label}」只抽到 {total} 個字，請確認檔案內容是規則書。")
    return pages, chunk_pages(pages, file_index)

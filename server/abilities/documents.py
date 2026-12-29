"""Read documents (PDF, Word, Excel/CSV, text, web pages), look at images, and gather research fast."""
from __future__ import annotations

import asyncio
import base64
import csv
import io
from pathlib import Path

import httpx

from core.config import DATA, INBOX
from core.tools import tool

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130.0 Safari/537.36"}


def _load(src: str) -> tuple[bytes, str]:
    if src.startswith(("http://", "https://")):
        r = httpx.get(src, headers=UA, follow_redirects=True, timeout=60)
        r.raise_for_status()
        name = src.split("?")[0].rstrip("/").split("/")[-1] or "page.html"
        ctype = r.headers.get("content-type", "")
        if "pdf" in ctype and not name.endswith(".pdf"):
            name += ".pdf"
        elif "html" in ctype and "." not in name:
            name += ".html"
        return r.content, name
    p = Path(src)
    if not p.is_absolute():
        for base in (INBOX, DATA / "workspace", DATA):
            if (base / src).exists():
                p = base / src
                break
    return p.read_bytes(), p.name


def _extract(data: bytes, name: str, pages: str = "") -> str:
    ext = name.lower().rsplit(".", 1)[-1] if "." in name else ""
    if ext == "pdf":
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        n = len(reader.pages)
        idx = range(n)
        if pages:
            a, _, b = pages.partition("-")
            idx = range(max(0, int(a) - 1), min(n, int(b or a)))
        text = "\n".join(f"--- page {i + 1} ---\n{reader.pages[i].extract_text() or ''}" for i in idx)
        return f"[PDF, {n} pages]\n{text}"
    if ext == "docx":
        import docx

        d = docx.Document(io.BytesIO(data))
        parts = [p.text for p in d.paragraphs if p.text.strip()]
        for t in d.tables:
            parts += [" | ".join(c.text for c in row.cells) for row in t.rows]
        return "\n".join(parts)
    if ext in ("xlsx", "xlsm"):
        import openpyxl

        wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
        out = []
        for ws in wb.worksheets:
            out.append(f"--- sheet {ws.title} ---")
            for i, row in enumerate(ws.iter_rows(values_only=True)):
                if i >= 300:
                    out.append("(more rows…)")
                    break
                out.append(" | ".join("" if v is None else str(v) for v in row))
        return "\n".join(out)
    if ext in ("csv", "tsv"):
        rows = list(csv.reader(io.StringIO(data.decode("utf-8", "replace")), delimiter="\t" if ext == "tsv" else ","))
        return f"[{len(rows)} rows]\n" + "\n".join(" | ".join(r) for r in rows[:300])
    if ext in ("html", "htm") or data[:200].lstrip().lower().startswith((b"<!doctype", b"<html")):
        import trafilatura

        return trafilatura.extract(data.decode("utf-8", "replace"), include_tables=True) or ""
    return data.decode("utf-8", "replace")


@tool("Read a document: PDF, Word (.docx), Excel (.xlsx), CSV or text, from a link or a file the user sent.",
      source="URL, or a file path/name (files the user sends are saved in the inbox)",
      pages="For PDFs, optional page range like '3-7'")
def read_document(source: str, pages: str = "") -> str:
    data, name = _load(source)
    text = _extract(data, name, pages)
    if len(text) > 15000:
        text = text[:15000] + "\n…(cut off; ask for specific pages or search within it)"
    return text or "No readable text (it may be a scanned image; try analyze_image on a page screenshot)."


# ---------------- vision ----------------

@tool("Look at an image (photo, screenshot, scanned page) and answer a question about it.",
      source="Image file path/name (photos sent to Jarvis land in the inbox) or URL",
      question="What to find out, e.g. 'what does this error say?' or 'describe this'")
async def analyze_image(source: str, question: str = "Describe this image in detail.") -> str:
    from core.vision import describe

    data, name = await asyncio.to_thread(_load, source)
    return await describe(data, question)


@tool("See what's on the user's PC screen right now and answer a question about it "
      "(what they're working on, an error message, where a button is). With window=..., look at just that app "
      "window, even one that's covered or on Jarvis's background desktop: the vision backup for apps that show "
      "pc_win_app_look almost nothing.",
      question="What to look for", window="Optional: words from one window's title or app name")
async def look_at_screen(question: str = "What is on the screen? Be specific.", window: str = "") -> str:
    from core.bridge import BRIDGE
    from core.vision import describe

    if not BRIDGE.online:
        return "The PC is offline, so I can't see the screen."
    raw = await BRIDGE.call("pc_win_app_capture" if window else "pc_capture_screen", {"window": window} if window else {})
    if not isinstance(raw, str) or not raw.startswith("data:image"):
        return f"Couldn't capture the {'window' if window else 'screen'}: {raw}"
    meta, b64 = raw.split(",", 1)
    fields = dict(p.split("=", 1) for p in meta.split(";") if "=" in p)
    size, at = fields.get("size", ""), fields.get("at", "")
    if at:
        hint = (f"\n(This picture is one window, {size} pixels, whose top-left corner is at screen position {at}. If "
                f"asked where something is, give its x,y on the screen: its position in the picture plus {at}.)")
    elif size:
        hint = (f"\n(Screen is {size} pixels; if asked where something is, give approximate x,y "
                f"pixel coordinates on that full-size screen.)")
    else:
        hint = ""
    return await describe(base64.b64decode(b64), question + hint)


@tool("Look through the PC's webcam and answer a question about what's there: the desk, a part or board he's "
      "holding up, a handwritten note, the room. Use when he says 'look at this', 'what am I holding', "
      "'can you see…'.", question="What to look for")
async def look_at_camera(question: str = "Describe what you see. Be specific.") -> str:
    from core.bridge import BRIDGE
    from core.vision import describe

    if not BRIDGE.online:
        return "The PC is offline, so I can't use its camera."
    raw = await BRIDGE.call("pc_camera_capture", {})
    if not isinstance(raw, str) or not raw.startswith("data:image"):
        return f"Couldn't use the camera: {raw}"
    return await describe(base64.b64decode(raw.split(",", 1)[1]), question)


# ---------------- fast research ----------------

@tool("Research a question fast: searches the web and reads the top sources at the same time. Returns "
      "excerpts with links to build an answer from. Use for anything current or detailed.",
      question="What to research", sources="How many pages to read (3-8)")
async def research(question: str, sources: int = 5) -> str:
    from ddgs import DDGS
    import trafilatura

    def search():
        with DDGS() as d:
            return list(d.text(question, max_results=max(3, min(sources, 8)) + 3))

    results = await asyncio.to_thread(search)
    if not results:
        return "No search results."

    async def grab(client, r):
        url = r.get("href") or r.get("url")
        try:
            resp = await client.get(url, timeout=12)
            text = trafilatura.extract(resp.text, include_tables=True) or ""
        except Exception:
            text = ""
        return url, r.get("title", ""), (text or r.get("body", ""))[:2500]

    async with httpx.AsyncClient(headers=UA, follow_redirects=True) as client:
        pages = await asyncio.gather(*(grab(client, r) for r in results[:max(3, min(sources, 8))]))
    return "\n\n".join(f"[{i + 1}] {title}\n{url}\n{text}" for i, (url, title, text) in enumerate(pages) if text)

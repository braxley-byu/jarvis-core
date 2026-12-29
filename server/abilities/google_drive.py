"""Google Drive, Docs, Sheets and Slides through the same Google sign-in as Gmail and Calendar (free, no hub).

Needs the Drive permission: if the saved Google sign-in predates it, the tools say so and the user
reconnects Google once in Setup (Connections > Apps > Google).
"""
from __future__ import annotations

import io

from core.config import DATA
from core.tools import tool

TOKEN = DATA / "google_token.json"
DRIVE = "https://www.googleapis.com/auth/drive"
_svc: dict = {}

KINDS = {"application/vnd.google-apps.document": "Doc", "application/vnd.google-apps.spreadsheet": "Sheet",
         "application/vnd.google-apps.presentation": "Slides", "application/vnd.google-apps.folder": "Folder",
         "application/pdf": "PDF"}


def _svc_for(api: str, version: str):
    key = f"{api}/{version}"
    if key in _svc:
        return _svc[key]
    if not TOKEN.exists():
        raise RuntimeError("Google isn't connected yet. Connect Google in Connections > Apps.")
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    creds = Credentials.from_authorized_user_file(str(TOKEN))   # whatever was granted, nothing more
    if not creds.has_scopes([DRIVE]):
        raise RuntimeError("Google is connected without Drive access. Reconnect Google once (Connections > Apps > "
                           "Google > Reconnect) to let Jarvis open Docs, Sheets, Slides and Drive files.")
    if not creds.valid and creds.refresh_token:
        creds.refresh(Request())
        from core.fileio import save_text
        save_text(TOKEN, creds.to_json(), private=True)
    _svc[key] = build(api, version, credentials=creds, cache_discovery=False)
    return _svc[key]


def _clip(s: str, n: int) -> str:
    return s if len(s) <= n else s[:n] + f"\n… ({len(s) - n} more characters)"


@tool("Search Google Drive (Docs, Sheets, Slides, PDFs, folders) by name or text inside.",
      text="Words to look for", kind="Optional: doc, sheet, slides, pdf or folder", max_results="Up to 25")
def drive_search(text: str = "", kind: str = "", max_results: int = 10) -> str:
    q = ["trashed = false"]
    if text:
        t = text.replace("\\", "\\\\").replace("'", "\\'")
        q.append(f"(name contains '{t}' or fullText contains '{t}')")
    mime = {"doc": "application/vnd.google-apps.document", "docs": "application/vnd.google-apps.document",
            "sheet": "application/vnd.google-apps.spreadsheet", "sheets": "application/vnd.google-apps.spreadsheet",
            "slides": "application/vnd.google-apps.presentation", "slide": "application/vnd.google-apps.presentation",
            "pdf": "application/pdf", "folder": "application/vnd.google-apps.folder"}.get(kind.strip().lower())
    if mime:
        q.append(f"mimeType = '{mime}'")
    r = _svc_for("drive", "v3").files().list(q=" and ".join(q), pageSize=max(1, min(25, int(max_results))),
                                             **({} if text else {"orderBy": "modifiedTime desc"}),
                                             fields="files(id,name,mimeType,modifiedTime,webViewLink)").execute()
    files = r.get("files", [])
    if not files:
        return "Nothing in Drive matches that."
    return "\n".join(f"{f['name']} ({KINDS.get(f['mimeType'], f['mimeType'].split('/')[-1])}, edited "
                     f"{f['modifiedTime'][:10]}) id={f['id']} {f.get('webViewLink', '')}" for f in files)


@tool("Read a Drive file as text: a Doc's text, a Sheet as CSV (first tab), Slides' text, or a PDF/text file.",
      file_id="id from drive_search", max_chars="How much to return (default 20000)")
def drive_read(file_id: str, max_chars: int = 20000) -> str:
    d = _svc_for("drive", "v3")
    meta = d.files().get(fileId=file_id, fields="name,mimeType").execute()
    mt = meta["mimeType"]
    export = {"application/vnd.google-apps.document": "text/plain",
              "application/vnd.google-apps.spreadsheet": "text/csv",
              "application/vnd.google-apps.presentation": "text/plain"}.get(mt)
    if export:
        data = d.files().export(fileId=file_id, mimeType=export).execute()
    else:
        from googleapiclient.http import MediaIoBaseDownload
        buf = io.BytesIO()
        dl = MediaIoBaseDownload(buf, d.files().get_media(fileId=file_id))
        done = False
        while not done:
            _, done = dl.next_chunk()
        data = buf.getvalue()
        if mt == "application/pdf":
            try:
                from pypdf import PdfReader
                data = "\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(data)).pages).encode()
            except Exception:
                return f"{meta['name']} is a PDF I can't read as text here."
    text = data.decode("utf-8", "replace") if isinstance(data, bytes) else str(data)
    return f"{meta['name']}\n\n" + _clip(text, int(max_chars))


@tool("Create a new Google Doc with the given text and return its link.", sensitive=True,
      title="Document title", text="The content (plain text; blank lines between paragraphs)")
def doc_create(title: str, text: str = "") -> str:
    doc = _svc_for("docs", "v1").documents().create(body={"title": title}).execute()
    if text:
        _svc_for("docs", "v1").documents().batchUpdate(documentId=doc["documentId"], body={
            "requests": [{"insertText": {"location": {"index": 1}, "text": text}}]}).execute()
    return f"Created \"{title}\": https://docs.google.com/document/d/{doc['documentId']}/edit"


@tool("Add text to the end of an existing Google Doc.", sensitive=True,
      doc_id="id from drive_search", text="Text to add")
def doc_append(doc_id: str, text: str) -> str:
    docs = _svc_for("docs", "v1")
    end = docs.documents().get(documentId=doc_id, fields="body(content(endIndex))").execute()["body"]["content"][-1]["endIndex"]
    docs.documents().batchUpdate(documentId=doc_id, body={
        "requests": [{"insertText": {"location": {"index": max(1, end - 1)}, "text": "\n" + text}}]}).execute()
    return "Added to the doc."


@tool("Read cells from a Google Sheet.", sheet_id="id from drive_search",
      cells="A1 range, e.g. 'Sheet1!A1:F40' or just 'A:D' (default: the first tab)")
def sheet_read(sheet_id: str, cells: str = "") -> str:
    s = _svc_for("sheets", "v4").spreadsheets()
    if not cells:
        first = s.get(spreadsheetId=sheet_id, fields="sheets(properties(title))").execute()["sheets"][0]["properties"]["title"]
        cells = f"'{first}'!A1:Z200"
    rows = s.values().get(spreadsheetId=sheet_id, range=cells).execute().get("values", [])
    if not rows:
        return "Those cells are empty."
    return _clip("\n".join(" | ".join(str(c) for c in r) for r in rows), 20000)


@tool("Write or append rows in a Google Sheet.", sensitive=True, sheet_id="id from drive_search",
      cells="Where: an A1 range like 'Sheet1!A2' (write) or 'Sheet1' (append below the last row)",
      rows="Rows to write, each a list of cell values", append="True to add below the existing rows")
def sheet_write(sheet_id: str, cells: str, rows: list[list[str]], append: bool = False) -> str:
    v = _svc_for("sheets", "v4").spreadsheets().values()
    body = {"values": rows}
    if append:
        v.append(spreadsheetId=sheet_id, range=cells, valueInputOption="USER_ENTERED", body=body).execute()
        return f"Added {len(rows)} row(s)."
    r = v.update(spreadsheetId=sheet_id, range=cells, valueInputOption="USER_ENTERED", body=body).execute()
    return f"Updated {r.get('updatedCells', 0)} cell(s)."

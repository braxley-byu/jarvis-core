"""Gemini through Google Cloud (Vertex AI), so it is paid from the Google Cloud credits instead of a card.

Google's $300 trial credit (and Cloud developer credits) cover Vertex AI but not the Gemini API in AI Studio, which
bills a card. Same models, same request format: this module signs in as the server itself (the VM's service account,
or a service-account key saved in data/vertex_sa.json), finds the newest Gemini Flash and Pro on Vertex, and gives
the brain an OpenAI-style endpoint for them.

Setup (once): enable the Vertex AI API on the server's project, and give the VM "Allow full access to all Cloud
APIs" (stop the VM, Edit, Access scopes) or save a service-account key in Settings > AI brain."""
import json
import logging
import re
import time

import asyncio
import httpx

from .config import CFG, DATA
from .memory import MEMORY

log = logging.getLogger("jarvis.vertex")
SCOPES = ["https://www.googleapis.com/auth/cloud-platform"]
KEY_FILE = DATA / "vertex_sa.json"
HOST = "https://aiplatform.googleapis.com"
# used only if the model list can't be read; checked by the status call
FALLBACK = {"fast": "gemini-2.5-flash", "deep": "gemini-2.5-pro", "lite": "gemini-2.5-flash-lite"}

_state: dict = {"creds": None, "project": None, "models": {}, "models_at": 0.0, "ok": None, "why": "", "checked": 0.0}


def _creds():
    if _state["creds"] is None:
        import google.auth
        if KEY_FILE.exists():
            from google.oauth2 import service_account
            c = service_account.Credentials.from_service_account_file(str(KEY_FILE), scopes=SCOPES)
            proj = json.loads(KEY_FILE.read_text()).get("project_id")
        else:
            c, proj = google.auth.default(scopes=SCOPES)
        _state["creds"] = c
        _state["project"] = CFG.get_path("vertex.project", "") or MEMORY.get("vertex_project") or proj
    return _state["creds"]


def reset():
    _state.update(creds=None, project=None, models={}, models_at=0.0, ok=None, why="", checked=0.0)


def project() -> str:
    _creds()
    return _state["project"] or ""


def location() -> str:
    return CFG.get_path("vertex.location", "global")


def token() -> str:
    import google.auth.transport.requests
    c = _creds()
    if not c.valid or (getattr(c, "expiry", None) and c.expiry.timestamp() - time.time() < 300):
        c.refresh(google.auth.transport.requests.Request())
    return c.token


def _host() -> str:
    loc = location()
    return HOST if loc == "global" else f"https://{loc}-aiplatform.googleapis.com"


def openai_base() -> str:
    return f"{_host()}/v1/projects/{project()}/locations/{location()}/endpoints/openapi"


def _version(name: str) -> tuple:
    m = re.match(r"gemini-(\d+)(?:\.(\d+))?", name)
    return (int(m.group(1)), int(m.group(2) or 0)) if m else (0, 0)


def pick(names: list[str]) -> dict:
    """Newest stable Gemini Pro, Flash and Flash-Lite from a list of model ids (previews only if nothing stable)."""
    out = {}
    for kind, pat in (("deep", r"^gemini-[\d.]+-pro(-preview[\w-]*)?$"), ("fast", r"^gemini-[\d.]+-flash(-preview[\w-]*)?$"),
                      ("lite", r"^gemini-[\d.]+-flash-lite(-preview[\w-]*)?$")):
        c = [n for n in names if re.match(pat, n) and not re.search(r"image|tts|audio|live|thinking|exp", n)]
        if c:
            c.sort(key=lambda n: (_version(n), "preview" not in n), reverse=True)
            stable = [n for n in c if "preview" not in n]
            best_stable, best_any = (stable[0] if stable else None), c[0]
            # a stable model of the newest generation beats its preview; an older generation loses to a newer preview
            out[kind] = best_stable if best_stable and _version(best_stable) >= _version(best_any) else best_any
    return out


async def discover() -> dict:
    """Read Google's model list once a day; remember the picks."""
    if _state["models"] and time.time() - _state["models_at"] < 86400:
        return _state["models"]
    try:
        names, page = [], ""
        async with httpx.AsyncClient(timeout=30) as c:
            for _ in range(5):
                r = await c.get(f"{HOST}/v1beta1/publishers/google/models",
                                params={"pageSize": 200, **({"pageToken": page} if page else {})},
                                headers={"Authorization": f"Bearer {token()}", "x-goog-user-project": project()})
                r.raise_for_status()
                d = r.json()
                names += [m["name"].rsplit("/", 1)[-1] for m in d.get("publisherModels", [])]
                page = d.get("nextPageToken", "")
                if not page:
                    break
        found = pick(names)
        if found:
            _state["models"], _state["models_at"] = found, time.time()
            MEMORY.set("vertex_models", found)
    except Exception as e:
        log.info("vertex model list: %s", str(e)[:200])
    return _state["models"] or MEMORY.get("vertex_models") or {}


def model(kind: str) -> str:
    """'fast' | 'deep' | 'lite' (or a real model id) -> the id Vertex's OpenAI endpoint wants."""
    if kind.startswith("google/"):
        return kind
    if kind not in ("fast", "deep", "lite"):
        return "google/" + kind
    picked = _state["models"] or MEMORY.get("vertex_models") or {}
    return "google/" + (CFG.get_path(f"vertex.models.{kind}", "") or picked.get(kind) or FALLBACK[kind])


def ready() -> bool:
    """Set up and answering (checked at start and then every 30 minutes; a billing or permission error turns it off)."""
    if CFG.get_path("vertex.enabled", True) is False:
        return False
    return bool(_state["ok"])


def _explain(status: int, text: str) -> str:
    t = text.lower()
    if "scope" in t:
        return ("The server's VM doesn't have permission to use Google Cloud AI yet. In Google Cloud Console: Compute "
                "Engine > VM instances > the Jarvis VM > Stop > Edit > Access scopes: Allow full access to all Cloud "
                "APIs > Save > Start. Or save a service-account key in Settings > AI brain.")
    if "has not been used" in t or "is disabled" in t or "service_disabled" in t:
        return "The Vertex AI API is off for this project. Turn it on: console.cloud.google.com/apis/library/aiplatform.googleapis.com"
    if "billing" in t or "credit" in t:
        return "Google Cloud says there's no billing or credit left on this project, so Gemini on Vertex is paused."
    if status == 403:
        return "Google Cloud refused (403): the service account needs the Vertex AI User role. " + text[:160]
    if status == 404:
        return "That Gemini model isn't on Vertex in this region. " + text[:160]
    return f"{status}: {text[:200]}"


async def check(force: bool = False) -> dict:
    """One tiny request to see if Vertex works. Never raises."""
    if not force and time.time() - _state["checked"] < 1800 and _state["ok"] is not None:
        return status()
    _state["checked"] = time.time()
    try:
        _creds()
        if not project():
            raise RuntimeError("no Google Cloud project found")
        await discover()
        body = {"contents": [{"role": "user", "parts": [{"text": "Reply with the word ready."}]}],
                "generationConfig": {"maxOutputTokens": 20, "temperature": 0}}
        m = model("fast").removeprefix("google/")
        async with httpx.AsyncClient(timeout=40) as c:
            r = await c.post(f"{_host()}/v1/projects/{project()}/locations/{location()}/publishers/google/models/{m}:generateContent",
                             json=body, headers={"Authorization": f"Bearer {token()}"})
        if r.status_code >= 400:
            _state.update(ok=False, why=_explain(r.status_code, r.text))
        else:
            _state.update(ok=True, why="")
            _record(m, r.json())
    except Exception as e:
        why = str(e)
        if "could not automatically determine credentials" in why.lower() or "default credentials" in why.lower():
            why = "No Google Cloud sign-in on this server: save a service-account key in Settings > AI brain."
        _state.update(ok=False, why=why[:300])
    if not _state["ok"]:
        log.info("vertex not ready: %s", _state["why"])
    return status()


def status() -> dict:
    return {"ready": bool(_state["ok"]), "why": _state["why"], "project": _state["project"] or "",
            "location": location(), "models": _state["models"] or MEMORY.get("vertex_models") or {},
            "key_file": KEY_FILE.exists()}


def mark_failed(why: str):
    """The brain hit a billing or permission error: stop leading with Vertex until the next check."""
    _state.update(ok=False, why=_explain(403, why) if "403" in why or "permission" in why.lower() else why[:300],
                  checked=time.time())


def _record(m: str, data: dict):
    try:
        from . import usage
        um = data.get("usageMetadata") or {}
        usage.record("vertex", m, um.get("promptTokenCount", 0),
                     um.get("candidatesTokenCount", 0) + um.get("thoughtsTokenCount", 0))
    except Exception:
        pass


async def generate(body: dict, kind: str = "fast", timeout: float = 120) -> dict:
    """Gemini generateContent on Vertex (same body as AI Studio). Raises on failure."""
    if not ready():
        await check()
        if not ready():
            raise RuntimeError("Gemini on Google Cloud isn't set up: " + (_state["why"] or "unknown"))
    for c in body.get("contents", []):
        c.setdefault("role", "user")
    m = model(kind).removeprefix("google/")
    async with httpx.AsyncClient(timeout=timeout) as c:
        r = await c.post(f"{_host()}/v1/projects/{project()}/locations/{location()}/publishers/google/models/{m}:generateContent",
                         json=body, headers={"Authorization": f"Bearer {token()}"})
    if r.status_code in (401, 403) or "billing" in r.text[:400].lower():
        mark_failed(f"{r.status_code} {r.text[:300]}")
    r.raise_for_status()
    data = r.json()
    _record(m, data)
    return data


def save_key(raw: str) -> dict:
    """A service-account key (JSON) pasted in Settings. Checked for shape, saved privately."""
    try:
        d = json.loads(raw)
    except ValueError:
        return {"error": "That isn't the key file's text. Open the .json file and paste all of it."}
    if d.get("type") != "service_account" or not d.get("private_key") or not d.get("project_id"):
        return {"error": "That's not a service-account key. In Google Cloud: IAM > Service accounts > Keys > Add key > JSON."}
    from .fileio import save_text
    save_text(KEY_FILE, json.dumps(d), private=True)
    reset()
    return {"ok": True, "project": d["project_id"], "account": d.get("client_email", "")}


STUDIO = "https://generativelanguage.googleapis.com/v1beta/models"


def _why(e: Exception) -> str:
    """A plain reason, also for errors with no text (a timeout's message is empty)."""
    if isinstance(e, (httpx.TimeoutException, asyncio.TimeoutError)):
        return "it took too long to answer"
    return str(e)[:160] or type(e).__name__


async def gemini_call(body: dict, kind: str = "fast", studio_models: tuple = ("gemini-flash-latest", "gemini-flash-lite-latest"),
                      timeout: float = 120) -> dict:
    """generateContent wherever it doesn't cost a card: Gemini on Google Cloud (credits) first, then the AI Studio key
    only while it's a free-tier key. Returns Google's JSON answer; raises with a plain reason."""
    from . import usage
    from .config import secret
    errors = []
    if not ready():
        await check()
    if ready():
        try:
            return await generate(body, kind, timeout)
        except Exception as e:
            errors.append(f"Google Cloud: {_why(e)}")
    if not usage.over_cap("gemini") and secret("GEMINI_API_KEY"):
        for m in studio_models:
            async with httpx.AsyncClient(timeout=timeout) as c:
                r = await c.post(f"{STUDIO}/{m}:generateContent", json=body, headers={"x-goog-api-key": secret("GEMINI_API_KEY")})
            if r.status_code in (400, 404, 429, 500, 503):
                errors.append(f"{m}: {r.status_code}")
                continue
            r.raise_for_status()
            data = r.json()
            um = data.get("usageMetadata") or {}
            usage.record("gemini", m, um.get("promptTokenCount", 0),
                         um.get("candidatesTokenCount", 0) + um.get("thoughtsTokenCount", 0))
            return data
    elif secret("GEMINI_API_KEY"):
        errors.append("the AI Studio key is paid and its cap is $0")
    raise RuntimeError("No Gemini available: " + ("; ".join(errors) or "not set up"))


def text_of(data: dict) -> str:
    cand = (data.get("candidates") or [{}])[0]
    return "".join(p.get("text", "") for p in (cand.get("content") or {}).get("parts", []) if not p.get("thought"))

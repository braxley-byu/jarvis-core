"""Code Mode: look up any app's API, then call it, without a hand-written ability for that app.

Two places Jarvis can find an app's actions:
  - OpenAPI (or Swagger 2) specs he's been given: data/api_specs/<name>.json keeps a compact index of every
    operation (method, path, inputs) plus the base URL and the key to send. The full spec isn't kept.
  - The tools of every connected MCP connector, including hubs like Pipedream, Composio and Zapier.

abilities/code_mode.py turns this into tools: api_search finds an action, api_execute calls it.

Safety (the brain enforces it, see brain._acts):
  - An action that only reads (GET/HEAD/OPTIONS, or an MCP tool the app marks readOnlyHint) runs freely.
  - Anything else counts as acting, so after Jarvis has read outside content in a turn it needs the owner's tap,
    exactly like email_send or http_request. In autonomy: confirm it always asks.
  - Hard lines, whoever asks: no moving money, no sign-in/password/token/secret endpoints, calls go only to the
    base URL saved with the spec, redirects aren't followed (the key never travels to another host), and the
    caller can't set Authorization, Cookie or Host.
"""
from __future__ import annotations

import contextlib
import ipaddress
import json
import logging
import re
from pathlib import Path
from urllib.parse import quote, urljoin, urlparse

from .config import DATA

log = logging.getLogger("api_specs")
STORE = DATA / "api_specs"
# >>> SAFETY LOCK api-rules: changes here need the owner's approval (see core/safety_lock.py)
READ_METHODS = {"GET", "HEAD", "OPTIONS"}
METHODS = ("get", "put", "post", "delete", "patch", "head", "options")
MAX_SPEC_BYTES = 20_000_000
MAX_OPS = 4000

# Never callable through Code Mode, read or write: sign-in, passwords, keys and secrets.
BLOCK_ALWAYS = re.compile(r"(password|passkey|passwd|oauth|/tokens?\b|access[_-]?token|api[_-]?keys?\b|secrets?\b|"
                          r"credentials?|/login|/logout|/auth/|two[_-]?factor|2fa|mfa)", re.I)
# Never as a write: moving money (Jarvis's standing hard line), trades and crypto.
BLOCK_WRITE = re.compile(r"(payouts?|transfers?|payments?|charges?|refunds?|withdraw\w*|wire|ach\b|remit\w*|"
                         r"send[_-]?money|trades?|orders?/.*(buy|sell)|crypto|wallets?|invoices?/[^/]+/pay)", re.I)
NO_HEADERS = {"authorization", "cookie", "host", "proxy-authorization", "x-api-key"}
# <<< SAFETY LOCK api-rules


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9_]+", "_", str(name).lower()).strip("_")[:40] or "api"


# ---------------------------------------------------------------- storage

def _path(name: str) -> Path:
    return STORE / f"{slug(name)}.json"


def load(name: str) -> dict | None:
    p = _path(name)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        log.exception("bad api spec file %s", p)
        return None


def save(entry: dict):
    STORE.mkdir(parents=True, exist_ok=True)
    p = _path(entry["name"])
    from .fileio import save_json
    save_json(p, entry, private=True)   # it holds the key


def remove(name: str) -> bool:
    p = _path(name)
    if p.exists():
        p.unlink()
        return True
    return False


def all_specs() -> list[dict]:
    if not STORE.exists():
        return []
    out = []
    for p in sorted(STORE.glob("*.json")):
        with contextlib.suppress(Exception):
            out.append(json.loads(p.read_text(encoding="utf-8")))
    return out


# ---------------------------------------------------------------- parsing

def parse_text(text: str) -> dict:
    text = text.strip()
    if text.startswith("{"):
        return json.loads(text)
    import yaml
    d = yaml.safe_load(text)
    if not isinstance(d, dict):
        raise ValueError("that isn't an OpenAPI document")
    return d


def _resolve(spec: dict, node, hops: int = 0, seen: frozenset = frozenset(), level: int = 0):
    """Inline local $refs (#/components/...), a few hops deep, so the stored schema stands on its own."""
    if hops > 5 or level > 14:
        return {"type": "object", "description": "(nested deeper; see the app's docs)"}
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str):
            if not ref.startswith("#/") or ref in seen:
                return {"description": f"(see {ref})"}
            target = spec
            for part in ref[2:].split("/"):
                part = part.replace("~1", "/").replace("~0", "~")
                target = target.get(part, {}) if isinstance(target, dict) else {}
            return _resolve(spec, target, hops + 1, seen | {ref}, level + 1)
        return {k: _resolve(spec, v, hops, seen, level + 1) for k, v in node.items()
                if k not in ("example", "examples", "xml", "externalDocs")}
    if isinstance(node, list):
        return [_resolve(spec, v, hops, seen, level + 1) for v in node[:60]]
    return node


def _clip(schema, limit: int = 4000):
    s = json.dumps(schema, default=str)
    if len(s) <= limit:
        return schema
    return {"type": schema.get("type", "object") if isinstance(schema, dict) else "object",
            "description": "(large schema, shortened)",
            "properties": {k: {"type": (v or {}).get("type", "")} for k, v in
                           ((schema or {}).get("properties") or {}).items()} if isinstance(schema, dict) else {}}


def _base_url(spec: dict, spec_url: str) -> str:
    if spec.get("swagger"):    # Swagger 2
        host = spec.get("host", "")
        scheme = (spec.get("schemes") or ["https"])[0]
        base = f"{scheme}://{host}{spec.get('basePath', '')}" if host else spec.get("basePath", "")
    else:
        servers = spec.get("servers") or [{}]
        s = servers[0] if isinstance(servers[0], dict) else {}
        base = s.get("url", "")
        for k, v in (s.get("variables") or {}).items():
            base = base.replace("{" + k + "}", str((v or {}).get("default", "")))
    if base and spec_url and not urlparse(base).scheme:
        base = urljoin(spec_url, base)
    return base.rstrip("/")


def index(spec: dict) -> list[dict]:
    """Every operation as a small dict: key, method, path, summary, params, body schema, read-only flag."""
    if not isinstance(spec.get("paths"), dict):
        raise ValueError("no paths found; is this an OpenAPI or Swagger document?")
    ops, used = [], set()
    for path, item in spec["paths"].items():
        if not isinstance(item, dict):
            continue
        item = _resolve(spec, item) if "$ref" in item else item
        shared = item.get("parameters") or []
        for m in METHODS:
            op = item.get(m)
            if not isinstance(op, dict):
                continue
            params, body = [], None
            for p in [*shared, *(op.get("parameters") or [])]:
                p = _resolve(spec, p)
                if not isinstance(p, dict) or not p.get("name"):
                    continue
                if p.get("in") == "body":        # Swagger 2 body
                    body = _clip(_resolve(spec, p.get("schema") or {}))
                    continue
                if p.get("in") not in ("path", "query", "header"):
                    continue
                params = [x for x in params if not (x["name"] == p["name"] and x["in"] == p["in"])]
                sch = _resolve(spec, p.get("schema") or {k: p[k] for k in ("type", "enum", "items") if k in p})
                params.append({"name": p["name"], "in": p["in"], "required": bool(p.get("required") or p["in"] == "path"),
                               "description": str(p.get("description", ""))[:200], "schema": _clip(sch, 600)})
            rb = op.get("requestBody")
            if rb:
                rb = _resolve(spec, rb)
                content = (rb or {}).get("content") or {}
                media = content.get("application/json") or next(iter(content.values()), {}) if content else {}
                body = _clip(_resolve(spec, (media or {}).get("schema") or {}))
            key = re.sub(r"[^A-Za-z0-9_.-]+", "_", op.get("operationId") or f"{m}_{path}").strip("_")[:80]
            while key in used:
                key += "_"
            used.add(key)
            ops.append({"key": key, "method": m.upper(), "path": path,
                        "summary": str(op.get("summary") or "")[:200],
                        "description": str(op.get("description") or "")[:600],
                        "tags": [str(t) for t in (op.get("tags") or [])][:5],
                        "params": params, "body": body,
                        "read_only": m.upper() in READ_METHODS})
            if len(ops) >= MAX_OPS:
                return ops
    return ops


def build_entry(name: str, spec: dict, spec_url: str = "", base_url: str = "", header_name: str = "",
                header_value: str = "", query_name: str = "", query_value: str = "") -> dict:
    base = (base_url or _base_url(spec, spec_url)).rstrip("/")
    check_base(base)
    title = ((spec.get("info") or {}).get("title") or name)[:100]
    return {"name": slug(name), "title": title, "spec_url": spec_url, "base_url": base,
            "auth": {"header": header_name.strip(), "value": header_value, "query": query_name.strip(),
                     "query_value": query_value},
            "ops": index(spec)}


def check_base(base: str):
    u = urlparse(base)
    if u.scheme not in ("https", "http") or not u.hostname:
        raise ValueError(f"the API's base URL ({base or 'none'}) isn't a full web address; give base_url")
    if u.scheme == "http" and not _local(u.hostname):
        raise ValueError("plain http is only allowed for this network (localhost, LAN, Tailscale); use https")


def _local(host: str) -> bool:
    if host in ("localhost",) or host.endswith((".local", ".ts.net", ".lan", ".home.arpa")):
        return True
    with contextlib.suppress(ValueError):
        ip = ipaddress.ip_address(host)
        return ip.is_private or ip.is_loopback or ip in ipaddress.ip_network("100.64.0.0/10")
    return False


# ---------------------------------------------------------------- ids and lookups
# An action's id is "<spec>/<operation key>" for a saved API, or "mcp:<connector>/<tool>" for a connected app.

def split_id(op_id: str) -> tuple[str, str, str]:
    op_id = str(op_id or "").strip()
    if op_id.startswith("mcp:"):
        conn, _, tool = op_id[4:].partition("/")
        return "mcp", conn, tool
    spec, _, key = op_id.partition("/")
    return "api", spec, key


def find_op(op_id: str) -> tuple[dict | None, dict | None]:
    kind, spec_name, key = split_id(op_id)
    if kind != "api":
        return None, None
    entry = load(spec_name)
    if not entry:
        return None, None
    return entry, next((o for o in entry["ops"] if o["key"] == key), None)


def _mcp_tool(conn: str, tool: str):
    from .connectors import CONNECTORS, slug as cslug
    c = CONNECTORS.items.get(cslug(conn))
    return c, (c.tools.get(tool) if c else None)


# >>> SAFETY LOCK api-read-check: changes here need the owner's approval (see core/safety_lock.py)
def mcp_read_only(t) -> bool:
    ann = getattr(t, "annotations", None)
    if ann is None:
        return False
    v = ann.get("readOnlyHint") if isinstance(ann, dict) else getattr(ann, "readOnlyHint", None)
    return v is True


def is_read(op_id: str) -> bool:
    """True only when we're sure the action just reads. Anything unknown counts as acting."""
    kind, a, b = split_id(op_id)
    if kind == "mcp":
        try:
            _, t = _mcp_tool(a, b)
        except Exception:
            return False
        return bool(t) and mcp_read_only(t)
    _, op = find_op(op_id)
    return bool(op) and op["method"] in READ_METHODS


def blocked(method: str, text: str) -> str:
    """Why this action is off limits, or '' if it's fine."""
    if BLOCK_ALWAYS.search(text):
        return "sign-in, passwords, keys and secrets stay off limits"
    if method not in READ_METHODS and BLOCK_WRITE.search(text):
        return "moving money (payments, transfers, payouts, refunds, trades) stays off limits"
    return ""
# <<< SAFETY LOCK api-read-check


# ---------------------------------------------------------------- search

def _words(s: str) -> list[str]:
    return [w for w in re.split(r"[^a-z0-9]+", re.sub(r"([a-z])([A-Z])", r"\1 \2", s).lower()) if len(w) > 1]


def _score(q: list[str], hay: str, name: str) -> int:
    h = set(_words(hay))
    n = set(_words(name))
    return sum(3 if w in n else 1 if w in h or any(x.startswith(w) for x in h) else 0 for w in q)


def search(query: str, app: str = "", limit: int = 15) -> list[dict]:
    q = _words(query)
    app = slug(app) if app else ""
    hits = []
    for e in all_specs():
        if app and e["name"] != app:
            continue
        for o in e["ops"]:
            hay = " ".join([o["path"], o["summary"], o["description"], " ".join(o["tags"]), e["title"]])
            s = _score(q, hay, o["key"] + " " + o["path"]) if q else 1
            if s:
                hits.append({"id": f"{e['name']}/{o['key']}", "score": s, "read_only": o["read_only"],
                             "line": f"{o['method']} {o['path']}: {o['summary'] or o['description'][:120]}"})
    try:
        from .connectors import CONNECTORS
        conns = list(CONNECTORS.items.values())
    except Exception:
        conns = []
    for c in conns:
        if app and c.name != app:
            continue
        for n, t in c.tools.items():
            desc = (t.description or "")
            s = _score(q, desc + " " + c.name, n) if q else 1
            if s:
                hits.append({"id": f"mcp:{c.name}/{n}", "score": s, "read_only": mcp_read_only(t),
                             "line": desc.strip().split("\n")[0][:160]})
    hits.sort(key=lambda h: -h["score"])
    return hits[:limit]


def describe(op_id: str) -> str:
    kind, a, b = split_id(op_id)
    if kind == "mcp":
        c, t = _mcp_tool(a, b)
        if not c:
            return f"No connected app named {a}."
        if not t:
            return f"{a} has no tool {b}."
        schema = getattr(t, "inputSchema", None) or getattr(t, "input_schema", None) or {}
        return (f"mcp:{c.name}/{t.name} ({'reads only' if mcp_read_only(t) else 'can change things'})\n"
                f"{(t.description or '').strip()[:1500]}\nInputs (JSON schema): {json.dumps(schema)[:5000]}")
    entry, op = find_op(op_id)
    if not entry:
        return f"No saved API named {a}. Saved: {', '.join(e['name'] for e in all_specs()) or 'none'}."
    if not op:
        return f"{a} has no action {b}. Use api_search with app='{a}'."
    lines = [f"{entry['name']}/{op['key']}: {op['method']} {entry['base_url']}{op['path']} "
             f"({'reads only' if op['read_only'] else 'changes things'})"]
    if op["summary"]:
        lines.append(op["summary"])
    if op["description"] and op["description"] != op["summary"]:
        lines.append(op["description"])
    for p in op["params"]:
        lines.append(f"- {p['name']} ({p['in']}{', required' if p['required'] else ''}): "
                     f"{json.dumps(p['schema'])[:300]} {p['description']}".rstrip())
    if op["body"]:
        lines.append(f"Body (JSON schema): {json.dumps(op['body'])[:5000]}")
    why = blocked(op["method"], op["path"] + " " + op["key"])
    if why:
        lines.append(f"OFF LIMITS: {why}.")
    return "\n".join(lines)


# ---------------------------------------------------------------- building a call

def build_request(entry: dict, op: dict, args: dict) -> dict:
    """Turn flat arguments into method, URL, query, headers and body. Raises ValueError with a plain reason."""
    args = dict(args or {})
    url_path = op["path"]
    query, headers = {}, {}
    for p in op["params"]:
        n = p["name"]
        if n not in args:
            if p["in"] == "path" or p["required"]:
                raise ValueError(f"missing required input {n} ({p['in']})")
            continue
        v = args.pop(n)
        if p["in"] == "path":
            url_path = url_path.replace("{" + n + "}", quote(str(v), safe=""))
        elif p["in"] == "query":
            query[n] = json.dumps(v) if isinstance(v, dict) else v
        elif p["in"] == "header":
            if n.lower() in NO_HEADERS:
                raise ValueError(f"the {n} header is set by Jarvis, not by the call")
            headers[n] = str(v)
    if "{" in url_path:
        raise ValueError(f"unfilled path inputs in {url_path}")
    body = None
    if "body" in args and (op["body"] is not None or op["method"] not in READ_METHODS):
        body = args.pop("body")
    elif args and op["body"] is not None:
        body, args = args, {}
    if args:
        raise ValueError(f"unknown inputs: {', '.join(args)}. Use api_search with op='{entry['name']}/{op['key']}' "
                         f"to see what it takes")
    auth = entry.get("auth") or {}
    if auth.get("header") and auth.get("value"):
        headers[auth["header"]] = auth["value"]
    if auth.get("query") and auth.get("query_value"):
        query[auth["query"]] = auth["query_value"]
    url = entry["base_url"].rstrip("/") + "/" + url_path.lstrip("/")
    base = urlparse(entry["base_url"])
    u = urlparse(url)
    if (u.scheme, u.hostname, u.port) != (base.scheme, base.hostname, base.port) or ".." in u.path.split("/"):
        raise ValueError("that call would leave the API's own address")
    return {"method": op["method"], "url": url, "params": query, "headers": headers, "json": body}


def redact(text: str, entry: dict) -> str:
    auth = entry.get("auth") or {}
    for s in (auth.get("value"), auth.get("query_value")):
        if s and len(s) >= 6:
            text = text.replace(s, "[key hidden]")
    return text

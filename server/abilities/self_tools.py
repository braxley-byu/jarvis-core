"""Jarvis writes his own tools.

When there's no tool for a job, Jarvis writes one: a small Python function, tested in a separate process
before it's trusted, then loaded live and kept for good in data/custom_tools/. Tools that must run on the
PC (things on the home network, files, hardware) are sent to the PC as plugins the same way.
"""
from __future__ import annotations

import ast
import asyncio
import json
import logging
import re
import subprocess
import sys
import textwrap
import time

from core.config import DATA
from core.tools import REGISTRY, Tool, build_parameters

log = logging.getLogger("self_tools")
DIR = DATA / "custom_tools"
DIR.mkdir(parents=True, exist_ok=True)
NAME = re.compile(r"^[a-z][a-z0-9_]{2,40}$")

from core.tools import tool  # noqa: E402


def _meta(path) -> dict:
    first = path.read_text(encoding="utf-8").split("\n", 1)[0]
    try:
        return json.loads(first.removeprefix("# jarvis-tool: "))
    except Exception:
        return {"name": path.stem, "description": ""}


def _check(code: str) -> str | None:
    """Static check: valid Python that defines run(...). Returns an error message or None."""
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return f"Syntax error on line {e.lineno}: {e.msg}"
    runs = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == "run"]
    if not runs:
        return "The code must define a top-level function called run(...)."
    for a in runs[0].args.args:
        if a.annotation is None:
            return f"Give every parameter of run() a type hint (str, int, float, bool, list or dict): '{a.arg}' has none."
    return None


def _trial(code: str, test_args: dict, timeout: int = 45) -> tuple[bool, str]:
    """Run the tool once in a separate process so a bad tool can't hurt the server."""
    harness = textwrap.dedent("""
        import asyncio, inspect, json, sys
        ns = {"__name__": "jarvis_custom_tool"}
        exec(compile(open(sys.argv[1], encoding="utf-8").read(), sys.argv[1], "exec"), ns)
        r = ns["run"](**json.loads(sys.argv[2]))
        if inspect.iscoroutine(r):
            r = asyncio.run(r)
        print("\\n__RESULT__" + json.dumps(r, default=str)[:4000])
    """)
    tmp = DIR / f"_trial_{int(time.time() * 1000)}.py"
    tmp.write_text(code, encoding="utf-8")
    try:
        p = subprocess.run([sys.executable, "-c", harness, str(tmp), json.dumps(test_args or {})],
                           capture_output=True, text=True, timeout=timeout, cwd=str(DATA))
    except subprocess.TimeoutExpired:
        return False, f"The test run took longer than {timeout} s and was stopped."
    finally:
        tmp.unlink(missing_ok=True)
    if p.returncode != 0 or "__RESULT__" not in p.stdout:
        return False, (p.stderr or p.stdout)[-1800:]
    return True, p.stdout.split("__RESULT__", 1)[1][:1500]


def _register(path) -> str:
    meta = _meta(path)
    ns: dict = {"__name__": f"custom_{path.stem}"}
    exec(compile(path.read_text(encoding="utf-8"), str(path), "exec"), ns)
    fn = ns["run"]
    name = f"x_{path.stem}"
    REGISTRY.add(Tool(name=name, description=meta.get("description", "") or (fn.__doc__ or "").strip(),
                      parameters=build_parameters(fn, meta.get("params", {})), func=fn, tags={"custom"}))
    return name


def load_custom_tools() -> int:
    n = 0
    for p in sorted(DIR.glob("*.py")):
        if p.name.startswith("_"):
            continue
        try:
            _register(p)
            n += 1
        except Exception as e:
            log.error("custom tool %s failed to load: %s", p.name, e)
    return n


def custom_summary() -> str:
    lines = [f"- x_{p.stem}: {_meta(p).get('description', '')}" for p in sorted(DIR.glob("*.py"))
             if not p.name.startswith("_")]
    return "\n".join(lines) or "(none yet)"


@tool("Write yourself a NEW TOOL when nothing you have can do a job (an API to call, data to crunch, a site to "
      "check, a calculation). It runs on the cloud server. The code is tested once before it's kept; if the "
      "test fails you get the error back: fix the code and call this again. Once created, the tool is yours "
      "for good as x_<name>.",
      name="snake_case name, e.g. 'stock_price'",
      description="One line: what it does and when to use it",
      code="Python source that defines run(...) with type-hinted parameters and returns a string or JSON-able "
           "value. Standard library plus httpx/requests are available. Keep secrets out of the code.",
      test_args="Arguments for one real test call, as an object, e.g. {\"symbol\": \"AAPL\"}",
      params="Optional: descriptions of each parameter, e.g. {\"symbol\": \"Ticker symbol\"}",
      pip="Optional: extra pip packages the code needs (small, pure-Python ones)")
async def create_tool(name: str, description: str, code: str, test_args: dict = None, params: dict = None,
                      pip: list[str] = None) -> str:
    name = re.sub(r"^x_", "", name.strip().lower())
    if not NAME.match(name):
        return "Error: the name must be snake_case letters/digits (3-40 characters)."
    err = _check(code)
    if err:
        return f"Not saved. {err}"
    for pkg in (pip or [])[:5]:
        if not re.match(r"^[A-Za-z0-9_.\-]+(==[\w.]+)?$", pkg):
            return f"Not saved: '{pkg}' doesn't look like a package name."
        p = await asyncio.to_thread(subprocess.run, [sys.executable, "-m", "pip", "install", "-q", pkg],
                                    capture_output=True, text=True, timeout=300)
        if p.returncode != 0:
            return f"Not saved: couldn't install {pkg}: {p.stderr[-400:]}"
    ok, out = await asyncio.to_thread(_trial, code, test_args or {})
    if not ok:
        return f"Not saved: the test run failed. Fix the code and try again.\n{out}"
    path = DIR / f"{name}.py"
    meta = {"name": name, "description": description.strip(), "params": params or {}, "created": int(time.time()),
            "test_args": test_args or {}}
    path.write_text(f"# jarvis-tool: {json.dumps(meta)}\n{code.strip()}\n", encoding="utf-8")
    try:
        tool_name = _register(path)
    except Exception as e:
        path.unlink(missing_ok=True)
        return f"Not saved: it passed its test but failed to load: {e!r}"
    return f"Tool {tool_name} is live and saved. Test result: {out}\nUse it now with the same arguments."


@tool("List the tools you have written for yourself.")
def list_custom_tools() -> str:
    return custom_summary()


@tool("Show the source of one of your self-written tools (to improve or fix it).", name="Tool name")
def read_custom_tool(name: str) -> str:
    p = DIR / f"{re.sub(r'^x_', '', name)}.py"
    return p.read_text(encoding="utf-8") if p.exists() else f"No such tool. You have:\n{custom_summary()}"


@tool("Delete one of your self-written tools.", name="Tool name")
def delete_custom_tool(name: str) -> str:
    stem = re.sub(r"^x_", "", name)
    p = DIR / f"{stem}.py"
    if not p.exists():
        return "No such tool."
    p.unlink()
    REGISTRY.remove(f"x_{stem}")
    return "Deleted."


@tool("Write yourself a new tool that runs ON THE USER'S PC (for things on his home network, USB/serial "
      "hardware, local files and apps). Same rules as create_tool: define run(...) with type hints. It is "
      "tested on the PC before it's kept, then available as pc_x_<name>.",
      name="snake_case name", description="One line: what it does and when to use it",
      code="Python source defining run(...); standard library plus httpx are available on the PC",
      test_args="Arguments for one real test call, as an object")
async def create_pc_tool(name: str, description: str, code: str, test_args: dict = None) -> str:
    name = re.sub(r"^(pc_)?x_", "", name.strip().lower())
    if not NAME.match(name):
        return "Error: the name must be snake_case letters/digits (3-40 characters)."
    err = _check(code)
    if err:
        return f"Not saved. {err}"
    from core.bridge import BRIDGE
    if not BRIDGE.online:
        return "The PC is offline, so the tool can't be installed there right now."
    if not REGISTRY.get("pc_install_tool"):
        return "The PC app is too old to accept new tools; it updates itself within a few hours."
    return str(await BRIDGE.call("pc_install_tool", {"name": name, "description": description, "code": code,
                                                     "test_args": json.dumps(test_args or {})}))


load_custom_tools()

"""2.4: code as action (CodeAct). Jarvis writes one short Python script that calls his own tools as functions,
loops over the results, does the math, and prints only the answer. Twenty tool calls become one step, and the big
raw results never fill up the conversation.

The script runs in the sealed sandbox (core/sandbox.py). Each tool it calls is passed back to the server and run
the normal way, so the safety gate, the stand-down switch and the activity log all still apply call by call.
"""
import asyncio
import json

from core.tools import REGISTRY, tool

MAGIC = "\x1ejv-call "
MAX_CALLS = 60
NO = {"run_code_with_tools", "run_python", "server_shell", "create_tool", "create_pc_tool", "delegate",
      "delegate_parallel", "unlock_tools"}

PRELUDE = r'''
import json as _json, sys as _sys
_MAGIC = "\x1ejv-call "
class _Tools:
    """tools.web_search(query="...") or tools.call("web_search", query="...") -> the tool's text result."""
    def call(self, _name, **kw):
        _sys.stdout.write(_MAGIC + _json.dumps({"tool": _name, "args": kw}) + "\n"); _sys.stdout.flush()
        line = _sys.stdin.readline()
        if not line:
            raise SystemExit("server went away")
        r = _json.loads(line)
        if r.get("error"):
            raise RuntimeError(r["error"])
        return r["result"]
    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return lambda **kw: self.call(name, **kw)
tools = _Tools()
del _Tools
'''


@tool("Write one Python script that calls your tools as functions, for jobs with many steps: loops (check every "
      "assignment, every email from a sender, every day this month), math across results, filtering, building a "
      "table. Call a tool as tools.NAME(arg=value); each returns its text result. print() only the final answer. "
      "Runs sealed: no internet except through your tools, files go to the workspace sandbox/ folder.",
      code="Python source using tools.<tool_name>(...)", timeout="Seconds before giving up (max 600)")
async def run_code_with_tools(code: str, timeout: int = 180) -> str:
    from core import sandbox
    from core.brain import BRAIN, CALLER, JARVIS
    profile = CALLER.get() or JARVIS
    timeout = max(10, min(int(timeout or 180), 600))
    p = await sandbox.start_python(PRELUDE + "\n" + code, internet=False, timeout=timeout)
    out: list[str] = []
    calls = 0

    async def pump():
        nonlocal calls
        while True:
            raw = await p.stdout.readline()
            if not raw:
                return
            line = raw.decode(errors="replace")
            if not line.startswith(MAGIC):
                out.append(line)
                continue
            try:
                req = json.loads(line[len(MAGIC):])
                name, args = str(req.get("tool", "")), req.get("args") or {}
                calls += 1
                if calls > MAX_CALLS:
                    reply = {"error": f"too many tool calls (limit {MAX_CALLS})"}
                elif name in NO or not REGISTRY.get(name):
                    reply = {"error": f"tool {name} isn't available inside a script"}
                else:
                    reply = {"result": await BRAIN.run_tool(name, args, profile)}
            except Exception as e:
                reply = {"error": f"{type(e).__name__}: {e}"}
            p.stdin.write((json.dumps(reply) + "\n").encode())
            await p.stdin.drain()

    try:
        await asyncio.wait_for(asyncio.gather(pump(), p.wait()), timeout + 15)
    except asyncio.TimeoutError:
        p.kill()
        out.append(f"\n(stopped after {timeout} s)")
    err = (await p.stderr.read()).decode(errors="replace").strip()
    text = "".join(out).strip()
    if err:
        text += "\n[stderr]\n" + err[-3000:]
    note = f"\n({calls} tool call{'s' if calls != 1 else ''})" if calls else ""
    return (text[-10000:] or "(no output)") + note

"""Jarvis's own workspace on the cloud server: shell, Python, files."""
import subprocess
import sys
from pathlib import Path

from core import channel
from core.config import DATA, ROOT, WORKSPACE
from core.tools import tool


def _p(path: str) -> Path:
    p = Path(path).expanduser()
    return p if p.is_absolute() else WORKSPACE / p


def _in_own_code(p: Path) -> bool:
    """True for paths in the git checkout Jarvis runs from, outside his data folder."""
    try:
        r = p.resolve()
        repo, data = ROOT.parent.resolve(), DATA.resolve()
    except OSError:
        return False
    return (r == repo or repo in r.parents) and not (r == data or data in r.parents)


_SHELL = "Windows cmd" if sys.platform == "win32" else "Linux bash"


@tool(f"Run a {_SHELL} command on the machine you run on. Working folder is your workspace.", sensitive=True,
      command="Bash command", timeout="Seconds before giving up")
def server_shell(command: str, timeout: int = 120) -> str:
    r = subprocess.run(command, shell=True, cwd=WORKSPACE, capture_output=True, text=True, timeout=timeout)
    out = (r.stdout + ("\n[stderr]\n" + r.stderr if r.stderr.strip() else "")).strip()
    return f"exit {r.returncode}\n{out[-10000:]}" if out else f"exit {r.returncode}"


@tool("Run Python code in a sealed sandbox on your cloud server and get what it prints. Good for math, data, "
      "charts, file conversions. Files it writes land in your workspace's sandbox/ folder (send them with "
      "send_file_to_user('sandbox/name')). No internet unless internet=true.",
      code="Python source; print() what you need", internet="True only if the code must download something",
      timeout="Seconds before giving up (max 600)")
async def run_python(code: str, internet: bool = False, timeout: int = 120) -> str:
    from core import sandbox
    return await sandbox.run_python(code, bool(internet), max(5, min(int(timeout or 120), 600)))


@tool("Write a text file in your workspace (or an absolute path).", path="File path", content="Full file content")
def write_file(path: str, content: str) -> str:
    p = _p(path)
    if _in_own_code(p):
        return ("Not written: that's inside your own code folder. Changes to your code go through "
                "self_propose_change (tested, reviewed by the safety lock, then shipped), never straight onto disk.")
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.exists():  # keep the old version so changes can be rolled back
        import time

        hist = WORKSPACE / ".history"
        hist.mkdir(exist_ok=True)
        (hist / f"{p.name}.{time.strftime('%Y%m%d-%H%M%S')}").write_bytes(p.read_bytes())
    p.write_text(content, encoding="utf-8")
    return f"Wrote {p} ({len(content)} chars). Earlier versions are kept in .history/."


@tool("Read a text file from your workspace (or an absolute path).", path="File path")
def read_file(path: str) -> str:
    return _p(path).read_text(encoding="utf-8", errors="ignore")[:15000]


@tool("List files in a folder of your workspace.", path="Folder ('' = workspace root)")
def list_files(path: str = "") -> str:
    p = _p(path) if path else WORKSPACE
    items = sorted((i for i in p.iterdir() if i.name != ".history"), key=lambda x: (x.is_file(), x.name.lower()))
    return "\n".join(f"{'📄' if i.is_file() else '📁'} {i.name}" + (f" ({i.stat().st_size} B)" if i.is_file() else "")
                     for i in items[:200]) or "(empty)"


@tool("Send a file from the server to the user on Telegram.", path="File path", caption="Optional caption")
async def send_file_to_user(path: str, caption: str = "") -> str:
    p = _p(path)
    if not p.exists():
        return "No such file."
    await channel.current().send_file(p, caption)
    return "Sent."


@tool("Send the user a message right now, before your final answer (progress updates on long jobs).",
      text="Message")
async def message_user(text: str) -> str:
    await channel.current().send_text(text)
    return "Sent."

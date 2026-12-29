"""2.4: a sealed room for code Jarvis writes (bubblewrap), now that the server has room for it.

Code runs as its own little Linux: it can see the system's programs and Python, read and write only Jarvis's
workspace (as /tmp/work), has no internet unless asked, can't see the repo, .env, config, sign-in tokens or app data,
and is capped on memory and CPU time. If bubblewrap isn't installed (the updater installs it), code still runs with
the memory and time caps, but without the walls, and the safety gate treats it as unsealed.
"""
import asyncio
import os
import resource
import shutil
import subprocess
import sys
from pathlib import Path

from .config import DATA, ROOT, WORKSPACE

_OK: dict = {}


def total_mem_mb() -> int:
    try:
        for line in open("/proc/meminfo"):
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) // 1024
    except OSError:
        pass
    return 1024


def roomy() -> bool:
    """The server has the bigger machine (3 GB or more): allow heavier work."""
    return total_mem_mb() >= 3000


def available() -> bool:
    """bubblewrap is installed and actually works here (some kernels block it)."""
    if "ok" not in _OK:
        b = shutil.which("bwrap")
        ok = False
        if b and sys.platform.startswith("linux"):
            try:
                ok = subprocess.run([b, "--ro-bind", "/", "/", "--unshare-all", "--die-with-parent", "--dev", "/dev",
                                     "--proc", "/proc", "true"], capture_output=True, timeout=10).returncode == 0
            except Exception:
                ok = False
        _OK["ok"] = ok
    return _OK["ok"]


def _python() -> str:
    return sys.executable or "python3"


def command(argv: list[str], internet: bool = False) -> list[str]:
    """The bwrap command line around argv (or argv itself when there's no sandbox)."""
    if not available():
        return argv
    work = WORKSPACE / "sandbox"
    work.mkdir(parents=True, exist_ok=True)
    venv = Path(_python()).parent.parent   # the venv (or Python install) has to stay visible to run Python
    cmd = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp"]
    # hide the shallow paths before the deep ones, then put back only what's needed
    for p in sorted({str(ROOT.parent), str(ROOT), str(DATA), "/home", "/root", "/var/tmp"}, key=len):
        if Path(p).exists():
            cmd += ["--tmpfs", p]
    if str(venv) not in ("/", "/usr", "/usr/local"):
        cmd += ["--ro-bind", str(venv), str(venv)]
    cmd += ["--bind", str(work), "/tmp/work", "--chdir", "/tmp/work", "--setenv", "HOME", "/tmp/work",
            "--unshare-all", "--die-with-parent", "--new-session"]
    if internet:
        cmd += ["--share-net"]
    return cmd + argv


def _limits(mem_mb: int, cpu_s: int):
    def apply():
        try:
            resource.setrlimit(resource.RLIMIT_AS, (mem_mb * 1024 * 1024,) * 2)
            resource.setrlimit(resource.RLIMIT_CPU, (cpu_s, cpu_s + 5))
            resource.setrlimit(resource.RLIMIT_FSIZE, (200 * 1024 * 1024,) * 2)
        except Exception:
            pass
    return apply


def mem_cap() -> int:
    return 1536 if roomy() else 384


def clean_env() -> dict:
    """No secrets in the environment either."""
    keep = {"PATH", "LANG", "LC_ALL", "TZ"}
    env = {k: v for k, v in os.environ.items() if k in keep}
    env.update(PYTHONUNBUFFERED="1", PYTHONDONTWRITEBYTECODE="1", MPLBACKEND="Agg")
    return env


async def start_python(script: str, internet: bool = False, timeout: int = 120):
    """Start a sandboxed Python process running `script` (source). Returns the asyncio process."""
    work = WORKSPACE / "sandbox"
    work.mkdir(parents=True, exist_ok=True)
    f = work / "_run.py"
    f.write_text(script, encoding="utf-8")
    path = "/tmp/work/_run.py" if available() else str(f)
    argv = command([_python(), "-I", "-u", path], internet)
    return await asyncio.create_subprocess_exec(
        *argv, cwd=str(work), env=clean_env(), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, preexec_fn=_limits(mem_cap(), timeout), limit=2 ** 22)


async def run_python(code: str, internet: bool = False, timeout: int = 120) -> str:
    p = await start_python(code, internet, timeout)
    try:
        out, err = await asyncio.wait_for(p.communicate(), timeout + 10)
    except asyncio.TimeoutError:
        p.kill()
        return f"(stopped after {timeout} s)"
    text = out.decode(errors="replace") + (("\n[stderr]\n" + err.decode(errors="replace")) if err.strip() else "")
    return text[-10000:] or "(no output)"


def status() -> str:
    return (f"{total_mem_mb()} MB server; code sandbox {'on' if available() else 'off (bubblewrap not installed)'}; "
            f"memory cap {mem_cap()} MB per run")

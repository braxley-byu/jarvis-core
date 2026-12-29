"""Start Jarvis: Telegram + routines + connected apps, all in one process.

    python main.py          # normal (runs forever)
    python main.py --cli    # chat in the terminal (good for a first try, no Telegram needed)
"""
import asyncio
import logging
import os
import signal
import sys
import time
from logging.handlers import RotatingFileHandler

from core.config import CFG, DATA, secret

# Run in the owner's time zone: servers are usually on UTC, and "at 9:40 PM" should mean the owner's 9:40 PM.
os.environ["TZ"] = CFG.get_path("owner.timezone", "UTC") or "UTC"
if hasattr(time, "tzset"):
    time.tzset()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    handlers=[RotatingFileHandler(DATA / "jarvis.log", maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"),
              logging.StreamHandler()],
)
for _n in ("httpx", "httpcore", "openai", "mcp", "apscheduler"):
    logging.getLogger(_n).setLevel(logging.WARNING)
log = logging.getLogger("main")

import abilities  # noqa: E402
from core import channel, scheduler  # noqa: E402
from core.brain import BRAIN, MAIN_CHAT  # noqa: E402
from core.connectors import CONNECTORS  # noqa: E402
from core.tools import REGISTRY  # noqa: E402

abilities.load_all()


def _tidy_memory():
    try:
        from core.memory import MEMORY
        n = MEMORY.dedupe_facts()
        if n:
            log.info("retired %d duplicate memories", n)
    except Exception as e:
        log.warning("memory clean-up skipped: %s", e)


class TerminalChannel(channel.Channel):
    """The terminal: prints, and asks you y/n before a sensitive action (instead of approving it by itself)."""

    async def display_approval(self, key: str, summary: str):
        answer = await asyncio.to_thread(input, f"\n[approve?] {summary} (y/n) ")
        channel.resolve_approval(key, answer.strip().lower().startswith("y"))


async def run_cli():
    term = TerminalChannel()
    channel.OWNER.add(term)
    channel.CURRENT.set(term)
    _tidy_memory()
    scheduler.SCHED.start()
    scheduler.drop_retired()
    await CONNECTORS.start_all()
    name = CFG.get_path("assistant.name", "Jarvis")
    print(f"{name} (terminal) with {len(REGISTRY.tools)} tools. Type 'exit' to quit.")
    try:
        while True:
            text = await asyncio.to_thread(input, "\nyou> ")
            if text.strip().lower() in {"exit", "quit"}:
                break
            if text.strip():
                print(f"\n{name.lower()}>", await BRAIN.run(MAIN_CHAT, text, source="cli"))
    finally:
        await CONNECTORS.stop_all()
        scheduler.SCHED.shutdown(wait=False)


async def run_service():
    tg = None
    if secret("TELEGRAM_BOT_TOKEN"):
        from core.telegram_bot import TelegramChannel, allowed_ids, build_app

        tg = build_app()
        owners = sorted(allowed_ids())
        if owners:
            channel.OWNER.add(TelegramChannel(tg, owners[0]))
        else:
            log.warning("telegram.allowed_user_ids is empty: message the bot once to learn your id.")
    else:
        log.error("No TELEGRAM_BOT_TOKEN in server/.env. Add one, or try it in the terminal: python main.py --cli")
        raise SystemExit(1)

    _tidy_memory()
    scheduler.SCHED.start()
    scheduler.drop_retired()
    try:
        from abilities.routines import ensure_defaults
        ensure_defaults()
    except Exception as e:
        log.warning("default routines: %s", e)
    await CONNECTORS.start_all()
    stop = asyncio.Event()
    for s in (signal.SIGINT, signal.SIGTERM):
        try:
            asyncio.get_running_loop().add_signal_handler(s, stop.set)
        except NotImplementedError:  # Windows
            pass

    await tg.initialize()
    await tg.start()
    await tg.updater.start_polling(drop_pending_updates=False)
    log.info("Online with %d tools.", len(REGISTRY.tools))
    if CFG.get_path("telegram.announce_startup", True):
        await channel.OWNER.send_text(f"🟢 {CFG.get_path('assistant.name', 'Jarvis')} is online.")
    await stop.wait()

    await tg.updater.stop()
    await tg.stop()
    await tg.shutdown()
    await CONNECTORS.stop_all()
    scheduler.SCHED.shutdown(wait=False)


if __name__ == "__main__":
    asyncio.run(run_cli() if "--cli" in sys.argv else run_service())

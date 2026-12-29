"""Telegram: the main way you talk to Jarvis from your phone.

Text, voice notes (transcribed for free with Groq Whisper), photos and
files all work. Only the Telegram user ids in config can use the bot.
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler,
                          filters)

from . import channel
from .brain import BRAIN, DELTA_SINK, MAIN_CHAT
from .config import CFG, INBOX, secret
from .memory import MEMORY
from .voice import speak, transcribe

log = logging.getLogger("telegram")
MAX = 4000


def allowed_ids() -> set[int]:
    from .memory import MEMORY
    ids = {int(x) for x in CFG.get_path("telegram.allowed_user_ids", []) or []}
    if MEMORY.get("telegram_owner"):
        ids.add(int(MEMORY.get("telegram_owner")))
    return ids


async def start_live():
    """Start the bot without restarting Jarvis (after the token is set from the app)."""
    from . import channel
    global LIVE_APP
    if globals().get("LIVE_APP"):
        return
    app = build_app()
    await app.initialize()
    await app.start()
    await app.updater.start_polling(drop_pending_updates=True)
    LIVE_APP = app
    owners = sorted(allowed_ids())
    if owners:
        channel.OWNER.add(TelegramChannel(app, owners[0]))


class TelegramChannel(channel.Channel):
    name = "telegram"

    def __init__(self, app: Application, chat_id: int):
        self.app, self.chat_id = app, chat_id

    async def send_text(self, text: str):
        text = text or "…"
        for i in range(0, len(text), MAX):
            await self.app.bot.send_message(self.chat_id, text[i:i + MAX], disable_web_page_preview=True)

    async def send_file(self, path, caption: str = ""):
        path = Path(path)
        with open(path, "rb") as f:
            if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}:
                await self.app.bot.send_photo(self.chat_id, f, caption=caption[:1000])
            else:
                await self.app.bot.send_document(self.chat_id, f, caption=caption[:1000])

    async def typing(self):
        try:
            await self.app.bot.send_chat_action(self.chat_id, ChatAction.TYPING)
        except Exception:
            pass

    async def display_approval(self, key: str, summary: str):
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("✅ Approve", callback_data=f"ok:{key}"),
                                    InlineKeyboardButton("❌ Deny", callback_data=f"no:{key}")]])
        await self.app.bot.send_message(self.chat_id, f"Approve this?\n{summary[:3500]}", reply_markup=kb)


class LiveReply:
    """Shows the reply growing in one Telegram message while the AI is still writing it."""

    def __init__(self, ch: "TelegramChannel"):
        self.ch, self.msg, self.text, self.shown, self.last = ch, None, "", "", 0.0

    async def push(self, piece):
        import time

        self.text = "" if piece is None else self.text + piece
        if time.monotonic() - self.last < 1.0 or len(self.text.strip()) < 25:
            return
        await self._show(self.text.strip() + " ▍")

    async def _show(self, text: str):
        import time

        text = text[:MAX]
        if text == self.shown:
            return
        self.last = time.monotonic()
        try:
            if self.msg is None:
                self.msg = await self.ch.app.bot.send_message(self.ch.chat_id, text, disable_web_page_preview=True)
            else:
                await self.msg.edit_text(text, disable_web_page_preview=True)
            self.shown = text
        except Exception as e:  # rate limits or "message not modified": the final answer still gets sent
            log.debug("live reply update skipped: %s", e)

    async def finish(self, answer: str):
        if self.msg is None or len(answer) > MAX:
            if self.msg is not None:
                try:
                    await self.msg.delete()
                except Exception:
                    pass
            await self.ch.send_text(answer)
            return
        self.shown = ""
        await self._show(answer)
        if self.shown != answer[:MAX]:
            await self.ch.send_text(answer)


def build_app() -> Application:
    token = secret("TELEGRAM_BOT_TOKEN")
    if not token:
        raise RuntimeError("Add TELEGRAM_BOT_TOKEN=... to server/.env (get one from @BotFather).")
    app = Application.builder().token(token).concurrent_updates(True).build()

    async def guard(update: Update) -> bool:
        uid = update.effective_user.id if update.effective_user else None
        if uid in allowed_ids():
            return True
        from .memory import MEMORY
        import time as _t
        if uid and not allowed_ids() and _t.time() < float(MEMORY.get("telegram_claim_until") or 0):
            MEMORY.set("telegram_owner", int(uid))   # the first person to message the new bot right after setup is the owner
            MEMORY.set("telegram_claim_until", 0)
            from . import channel
            channel.OWNER.add(TelegramChannel(app, int(uid)))
            if update.effective_message:
                await update.effective_message.reply_text("Got it, sir. This chat is now yours. Message me any time.")
            return True
        log.warning("Telegram message from a user not on the allowed list: id=%s name=%s", uid,
                    update.effective_user.full_name if update.effective_user else "?")
        if update.effective_message:
            await update.effective_message.reply_text(
                f"I only work for my owner. If that's you, put {uid} under telegram.allowed_user_ids "
                f"in server/config.yaml and restart me.")
        return False

    async def handle(update: Update, text: str, voice_in: bool = False):
        chat_id = update.effective_chat.id
        ch = TelegramChannel(app, chat_id)
        token = channel.CURRENT.set(ch)
        stop = asyncio.Event()

        async def keep_typing():
            while not stop.is_set():
                await ch.typing()
                try:
                    await asyncio.wait_for(stop.wait(), 4.5)
                except asyncio.TimeoutError:
                    pass

        typer = asyncio.create_task(keep_typing())
        live = LiveReply(ch)
        sink_token = DELTA_SINK.set(live.push)
        try:
            answer = await BRAIN.run(MAIN_CHAT, text, source="telegram")
        except Exception as e:
            log.exception("brain failed")
            if "All brains failed" in str(e):
                answer = ("⚠️ My AI providers are all busy or out of free requests right now. "
                          "Give me a few minutes and try again.")
            else:
                answer = f"Something broke on my end: {e}"
        finally:
            stop.set()
            await typer
            DELTA_SINK.reset(sink_token)
            channel.CURRENT.reset(token)
        await live.finish(answer)
        mode = MEMORY.get("voice_replies", "auto")  # auto = voice reply when you sent a voice note
        if mode == "on" or (mode == "auto" and voice_in):
            audio = await speak(answer)
            if audio:
                with open(audio, "rb") as f:
                    if audio.suffix == ".ogg":
                        await app.bot.send_voice(chat_id, f)
                    else:
                        await app.bot.send_audio(chat_id, f)

    async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        if await guard(update):
            await handle(update, update.message.text)

    async def on_voice(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        if not await guard(update):
            return
        v = update.message.voice or update.message.audio
        path = INBOX / f"voice-{v.file_unique_id}.ogg"
        await (await v.get_file()).download_to_drive(path)
        text = await transcribe(path)
        if not text:
            await update.message.reply_text("I couldn't make that out (or no GROQ_API_KEY for transcription).")
            return
        await update.message.reply_text(f"🎙️ {text}")
        await handle(update, text, voice_in=True)

    async def on_file(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        if not await guard(update):
            return
        m = update.message
        if m.photo:
            f, name = m.photo[-1], f"photo-{m.photo[-1].file_unique_id}.jpg"
        else:
            f, name = m.document, m.document.file_name or f"file-{m.document.file_unique_id}"
        path = INBOX / name
        await (await f.get_file()).download_to_drive(path)
        note = f"[The user sent a file, saved on the server at {path}]"
        await handle(update, f"{note}\n{m.caption or 'What should I do with this?'}")

    async def cmd_start(update: Update, ctx):
        if await guard(update):
            await update.message.reply_text(
                "Online. Text me or send a voice note.\n\n/new fresh conversation\n/memory what I remember\n"
                "/routines scheduled jobs\n/team your agents\n/log recent actions\n/voice on|off|auto voice replies\n"
                "/brain which AI model answers (/brain gemini, /brain groq)")

    async def cmd_new(update: Update, ctx):
        if await guard(update):
            MEMORY.clear_history(MAIN_CHAT)
            await update.message.reply_text("Fresh start. (Long-term memories are kept.)")

    async def cmd_memory(update: Update, ctx):
        if await guard(update):
            facts = MEMORY.facts()
            await update.message.reply_text("\n".join(f"#{r['id']} {r['text']}" for r in facts)[:MAX]
                                            or "Nothing saved yet.")

    async def cmd_routines(update: Update, ctx):
        if await guard(update):
            from abilities.routines import list_routines

            await update.message.reply_text(list_routines()[:MAX])

    async def cmd_log(update: Update, ctx):
        if await guard(update):
            import datetime as dt

            rows = MEMORY.recent_audit(20)
            await update.message.reply_text("\n".join(
                f"{dt.datetime.fromtimestamp(r['ts']):%m/%d %H:%M} {'✓' if r['ok'] else '✗'} {r['tool']} "
                f"{r['args'][:80]}" for r in rows)[:MAX] or "No actions yet.")

    async def cmd_voice(update: Update, ctx):
        if await guard(update):
            mode = (ctx.args[0].lower() if ctx.args else "auto")
            mode = mode if mode in {"on", "off", "auto"} else "auto"
            MEMORY.set("voice_replies", mode)
            await update.message.reply_text(f"Voice replies: {mode}")

    async def cmd_brain(update: Update, ctx):
        if await guard(update):
            from .brain import set_brain_preset
            from .config import CFG

            if ctx.args and set_brain_preset(ctx.args[0].lower()):
                pass
            elif ctx.args:
                await update.message.reply_text("Use /brain gemini or /brain groq")
                return
            b = CFG.get("brain", {})
            backups = ", ".join(f"{f['provider']}/{f['model']}" for f in b.get("fallbacks", []))
            await update.message.reply_text(f"🧠 Main: {b.get('provider')}/{b.get('model')}\nBackups: {backups}\n"
                                            f"Switch with /brain gemini or /brain groq")

    async def cmd_team(update: Update, ctx):
        if await guard(update):
            from abilities.team_tools import list_agents

            await update.message.reply_text(list_agents()[:MAX])

    async def on_button(update: Update, ctx):
        q = update.callback_query
        if q.from_user.id not in allowed_ids():
            return await q.answer("Not yours.")
        verdict, key = q.data.split(":", 1)
        handled = channel.resolve_approval(key, verdict == "ok")
        await q.answer("" if handled else "Already answered")
        await q.edit_message_text(q.message.text + ("\n\n✅ Approved" if verdict == "ok" else "\n\n❌ Denied"))

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_start))
    app.add_handler(CommandHandler("new", cmd_new))
    app.add_handler(CommandHandler("memory", cmd_memory))
    app.add_handler(CommandHandler("routines", cmd_routines))
    app.add_handler(CommandHandler("log", cmd_log))
    app.add_handler(CommandHandler("voice", cmd_voice))
    app.add_handler(CommandHandler("brain", cmd_brain))
    app.add_handler(CommandHandler("team", cmd_team))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(MessageHandler(filters.VOICE | filters.AUDIO, on_voice))
    app.add_handler(MessageHandler(filters.PHOTO | filters.Document.ALL, on_file))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    return app

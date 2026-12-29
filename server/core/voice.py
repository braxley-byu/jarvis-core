"""Speech in and out, shared by Telegram voice notes and the web app's voice mode.

Speech-to-text: Groq Whisper (free) or OpenAI Whisper.
Text-to-speech: Microsoft Edge voices (free, no key).
"""
from __future__ import annotations

import asyncio
import re
import shutil
import subprocess
import uuid
from pathlib import Path

from .config import CFG, DATA, secret


async def transcribe(path: Path, prompt: str = "") -> str:
    """Speech to text: Groq Whisper (free) first, else OpenAI. prompt: words to expect, like names (Groq/OpenAI
    both take it; it steers spelling only)."""
    from openai import AsyncOpenAI

    key = secret("GROQ_API_KEY")
    if key:
        client = AsyncOpenAI(base_url="https://api.groq.com/openai/v1", api_key=key)
        model = "whisper-large-v3-turbo"
    elif secret("OPENAI_API_KEY"):
        client, model = AsyncOpenAI(api_key=secret("OPENAI_API_KEY")), "whisper-1"
    else:
        return ""
    with open(path, "rb") as f:
        extra = {"prompt": prompt[:800]} if prompt else {}
        r = await client.audio.transcriptions.create(model=model, file=(path.name, f.read()), **extra)
    return r.text.strip()


VOICES = {  # free Microsoft voices; Ryan tuned slightly lower and brisker is the closest to JARVIS
    "jarvis": ("en-GB-RyanNeural", "+6%", "-3Hz"),
    "thomas": ("en-GB-ThomasNeural", "+4%", "-2Hz"),
    "ryan": ("en-GB-RyanNeural", "+0%", "+0Hz"),
    "guy": ("en-US-GuyNeural", "+4%", "-2Hz"),
}


def voice_settings() -> tuple[str, str, str]:
    from .memory import MEMORY

    name = MEMORY.get("tts_voice", "") or CFG.get_path("voice.preset", "jarvis")
    if name in VOICES:
        return VOICES[name]
    return CFG.get_path("voice.tts_voice", "en-GB-RyanNeural"), "+6%", "-3Hz"


_GREEK = "alpha beta gamma delta epsilon theta lambda mu pi sigma tau phi omega".split()
_SYM = {r"\\cdot": " times ", r"\\times": " times ", r"\\div": " divided by ", r"\\pm": " plus or minus ",
        r"\\le(q)?": " is at most ", r"\\ge(q)?": " is at least ", r"\\neq": " is not ", r"\\infty": " infinity ",
        r"\\to": " goes to ", r"\\approx": " is about ", r"\\int": " the integral of ", r"\\sum": " the sum of ",
        r"\\lim": " the limit ", r"\\ln": " natural log of ", r"\\sin": " sine ", r"\\cos": " cosine ", r"\\tan": " tangent "}


def spoken_math(text: str) -> str:
    """Turn LaTeX in a reply into words, so '\\frac{y}{4}' is read as 'y over 4'."""
    import re

    def say(tex: str) -> str:
        t = re.sub(r"\\(left|right|displaystyle|,|;|!)", " ", tex)
        t = re.sub(r"\\q?quad", ", ", t)
        t = re.sub(r"\\(text|mathrm|mathbf)\{([^{}]*)\}", r" \2 ", t)
        for _ in range(3):
            t = re.sub(r"\\[dt]?frac\{([^{}]*)\}\{([^{}]*)\}", r" (\1) over (\2) ", t)
            t = re.sub(r"\\sqrt\{([^{}]*)\}", r" the square root of (\1) ", t)
        t = re.sub(r"\^\{?2\}?", " squared ", t)
        t = re.sub(r"\^\{?3\}?", " cubed ", t)
        t = re.sub(r"\^\{([^{}]*)\}|\^(\S)", lambda m: f" to the {m.group(1) or m.group(2)} ", t)
        t = re.sub(r"_\{([^{}]*)\}|_(\S)", lambda m: f" sub {m.group(1) or m.group(2)} ", t)
        for k, v in _SYM.items():
            t = re.sub(k + r"(?![a-zA-Z])", v, t)
        t = re.sub(r"\\(" + "|".join(_GREEK) + r")(?![a-zA-Z])", r" \1 ", t)
        t = t.replace("=", " equals ").replace("+", " plus ").replace(" - ", " minus ").replace("<", " is less than ").replace(">", " is greater than ")
        t = re.sub(r"\(\s*([\w.]+)\s*\)", r"\1", t)
        t = re.sub(r"[{}\\]", " ", t)
        return re.sub(r"\s+", " ", t).strip()

    text = re.sub(r"\$\$([\s\S]+?)\$\$|\\\[([\s\S]+?)\\\]", lambda m: ". " + say(m.group(1) or m.group(2)) + ". ", text or "")
    text = re.sub(r"\\\(([\s\S]+?)\\\)|\$(?=[^\s$\d])([^$\n]*?[^\s$\\])\$(?!\d)", lambda m: say(m.group(1) or m.group(2)), text)
    return text


def speakable(text: str) -> str:
    """Strip what sounds bad read aloud: markdown, links, emoji, tool notes."""
    import re

    text = re.sub(r"\n?\[tools used:[^\]]*\]\s*$", "", text or "")
    text = re.sub(r"```.*?```", " I've put the code in the chat. ", text, flags=re.S)
    text = spoken_math(text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"https?://\S+", "the link in the chat", text)
    text = re.sub(r"[*_#>`|~]", "", text)
    text = re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]", "", text)
    return re.sub(r"\s+", " ", text).strip()


SAY_AS: dict[str, str] = {}   # names the voice says wrong, spelled how they sound: {"siobhan": "Shiv-awn"}


def say_as(text: str) -> str:
    """Spoken only: names spelled the way they sound. Never used for text anyone reads."""
    return re.sub(r"\b(" + "|".join(SAY_AS) + r")\b", lambda m: SAY_AS[m.group(1).lower()], text or "", flags=re.I)


async def tts_stream(text: str):
    """Yield MP3 bytes as they're made, so playback can start in a few hundred milliseconds."""
    text = say_as(speakable(text)[:3000])
    if not text:
        return
    el_key, el_voice = secret("ELEVENLABS_API_KEY"), CFG.get_path("voice.elevenlabs_voice_id", "")
    if el_key and el_voice:  # optional premium voice
        import httpx

        url = f"https://api.elevenlabs.io/v1/text-to-speech/{el_voice}/stream?optimize_streaming_latency=3"
        async with httpx.AsyncClient(timeout=30) as c:
            async with c.stream("POST", url, headers={"xi-api-key": el_key},
                                json={"text": text, "model_id": CFG.get_path("voice.elevenlabs_model",
                                                                             "eleven_flash_v2_5")}) as r:
                if r.status_code == 200:
                    async for chunk in r.aiter_bytes():
                        yield chunk
                    return
    import edge_tts

    voice, rate, pitch = voice_settings()
    async for chunk in edge_tts.Communicate(text, voice, rate=rate, pitch=pitch).stream():
        if chunk["type"] == "audio":
            yield chunk["data"]


async def speak(text: str, voice_note: bool = True) -> Path | None:
    """Voice reply with free Microsoft Edge voices. Needs ffmpeg for a proper voice-note bubble."""
    try:
        import edge_tts  # noqa: F401  (only checks it is installed)
    except ImportError:
        return None
    out = DATA / "voice"
    out.mkdir(exist_ok=True)
    for old in sorted(out.glob("*"), key=lambda f: f.stat().st_mtime)[:-20]:  # keep the folder small
        old.unlink(missing_ok=True)
    mp3 = out / f"{uuid.uuid4().hex[:10]}.mp3"
    with open(mp3, "wb") as f:
        async for chunk in tts_stream(text):
            f.write(chunk)
    if not mp3.stat().st_size:
        return None
    if voice_note and shutil.which("ffmpeg"):
        ogg = mp3.with_suffix(".ogg")
        # in a thread: ffmpeg takes a moment, and running it here would stall every other chat and page meanwhile
        await asyncio.to_thread(subprocess.run, ["ffmpeg", "-y", "-loglevel", "error", "-i", str(mp3), "-c:a", "libopus",
                                                 "-b:a", "48k", str(ogg)], check=False)
        if ogg.exists():
            return ogg
    return mp3



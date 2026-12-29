# Jarvis Core

An always-on personal AI agent you run on your own server and talk to over Telegram (text or voice notes) or the
terminal. It uses tools instead of just chatting: it remembers what matters, runs routines on a schedule, leads a small
team of agents, browses the web in its own headless browser, connects to apps through MCP, writes itself new tools when
nothing fits, and checks its own work before it says something is done.

It runs on free AI tiers out of the box (Groq and Gemini), and any OpenAI-compatible provider works.

This is the core of a larger personal assistant, published on its own. It's a working base to build your own
assistant on, not a finished product.

## What it does

| Part | What you get |
|---|---|
| Brain loop | Think, use tools, answer; falls back through a list of models when one is busy or out of free requests |
| Plan, act, check | Several-step jobs get a short plan, and a reply may only claim what a tool actually did |
| Memory | Dated facts in SQLite: a newer fact retires the old one, every change can be undone, a weekly "are these still right?" check, search by meaning |
| Learning loop | After each turn, a small model quietly saves new memories and reusable skills; repeated multi-step jobs become saved skills |
| Routines | Cron-style routines and one-time reminders that run a prompt and send you the result |
| Team | Delegate jobs to named agents (research, builder, and more from a built-in library), in parallel or in the background |
| Connectors | Any MCP server (Notion, Linear, GitHub, Todoist and 60+ in the catalog), plus Code Mode: call an app's API from its spec, no hand-written tool needed |
| Cloud browser | A headless Chromium it can open, read, click and type in |
| Write its own tools | `create_tool` writes, tests and loads a new tool when nothing it has fits |
| Safety | Money moves and passwords are hard lines; after reading outside content (an email, a web page), actions that change something are checked against your own words, and you can freeze everything with "stand down" |
| Extras | Google Drive/Docs/Sheets, documents and images, notes and to-dos, people and project notes, web search, weather, stock prices, electronics maths, a sealed Python sandbox |

```
 phone ── Telegram ──►  your server
                        ├─ the lead agent ──► team: research · builder · helper · your own
                        ├─ memory · skills · routines · learning loop
                        ├─ connectors (MCP) · Code Mode · cloud browser · sandbox
                        └─ Google Drive (optional)
```

## Setup (about 30 minutes)

### 1. Free AI keys (5 minutes)
- **Groq** (main brain and voice-note transcription): [console.groq.com](https://console.groq.com) → API Keys → Create.
- **Gemini** (backup brain, reading images, the safety check): [aistudio.google.com](https://aistudio.google.com) → Get API key.

Free tiers have daily limits; check your current limits in each console. Paid or local brains (OpenRouter, OpenAI,
Anthropic, Ollama) can be added in `config.yaml` under `brain`.

### 2. Try it on your own computer first (5 minutes)
Needs Python 3.11 or newer.
```
git clone <this repo's URL> jarvis-core
cd jarvis-core/server
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m playwright install chromium
cp config.example.yaml config.yaml # Windows: copy config.example.yaml config.yaml
cp .env.example .env               # then paste your keys into .env
python main.py --cli
```
Type a message, like `remember that I like aisle seats` or `every weekday at 8am send me the weather`. Type `exit` to quit.

### 3. A Telegram bot (2 minutes)
1. In Telegram, message **@BotFather**, send `/newbot` and follow the steps. Copy the token it gives you.
2. Put it in `server/.env` as `TELEGRAM_BOT_TOKEN=...`.
3. Run `python main.py`, message your bot, and it replies with your user id.
4. Put that id under `telegram.allowed_user_ids` in `config.yaml` and restart. Only ids on that list can use it.

### 4. Always on: a small server (15 minutes)
Any Ubuntu 22.04 or 24.04 machine works (a small cloud VM with 2 GB of memory is comfortable).
```
git clone <this repo's URL> ~/jarvis-core
cd ~/jarvis-core/server && bash deploy/install.sh
nano .env            # GROQ_API_KEY, GEMINI_API_KEY, TELEGRAM_BOT_TOKEN
nano config.yaml     # your name, time zone, city, Telegram id
sudo systemctl start jarvis
journalctl -u jarvis -f    # live log
```
It starts on boot and restarts itself if it crashes.

### 5. Optional extras
- **Google Drive, Docs and Sheets:** in [console.cloud.google.com](https://console.cloud.google.com) make a project,
  enable the Google Drive API, set up the OAuth consent screen (add yourself as a test user, then publish it), and
  create an OAuth client ID of type Desktop app. Download it as `server/client_secret.json`, run
  `python google_auth.py` on a computer with a browser, and copy the `google_token.json` it makes to `server/data/`.
- **Apps:** ask it to "connect Notion" (or any app in `core/catalog.json`), or add any MCP server by URL.
- **Gemini on Google Cloud (Vertex AI):** set `provider: vertex` to bill Gemini to a Google Cloud project.

## Settings

Everything is in `server/config.yaml` (copied from `config.example.yaml`, which explains each setting). Keys and
tokens go only in `server/.env`. Both files, and everything it remembers (`server/data/`), stay on your machine and
are ignored by git.

The most important one is `autonomy`:
- `confirm` (the default here): Approve/Deny buttons in Telegram before sensitive actions like sending things or
  running server commands.
- `full`: it acts without asking and logs everything (`/log` in Telegram).

It can run shell commands and Python on the server it lives on. Run it on a machine or VM that holds nothing else you
care about, and keep `autonomy: confirm` until you trust your setup.

## Telegram commands
`/new` fresh conversation · `/memory` what it remembers · `/routines` scheduled jobs · `/team` your agents ·
`/log` recent actions · `/voice on|off|auto` voice replies · `/brain` which model answers

## Adding abilities
Drop a `.py` file in `server/abilities/` and it loads at start-up. A tool is a function with a decorator:
```python
from core.tools import tool

@tool("Roll dice and give the total.", sides="Sides per die", count="How many dice")
def roll_dice(sides: int = 6, count: int = 1) -> str:
    import random
    rolls = [random.randint(1, sides) for _ in range(count)]
    return f"{rolls} = {sum(rolls)}"
```
Then add its name to a group in `server/core/tool_catalog.py` (or to `ALWAYS_TOOLS`) so the agent sees it.
Skills (step-by-step playbooks it follows) are Markdown files in `server/skills/`.

## Tests
```
cd server && python -m pytest tests -q
```
The tests use their own empty data folder and never touch `server/data/`.

## Layout
- `server/main.py`: starts everything (Telegram, routines, connectors), or the terminal chat with `--cli`
- `server/core/`: the brain loop, tool registry, memory, routines, team, connectors, safety checks
- `server/abilities/`: the tools, one file per area
- `server/skills/`: starter skills
- `server/tests/`: tests

## License
GNU Affero General Public License v3.0 (AGPL-3.0). You can use, change and share this code, but if you
distribute a changed version or run it as a service for others, you have to publish your changes under the same
license. See [LICENSE](LICENSE).

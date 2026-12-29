"""Jarvis's own cloud browser (headless Chromium via Playwright).

Logins persist in data/browser-profile, so once you sign in to a site
(ask Jarvis to screenshot the login page and walk it through, or log in
during a `browser_live` session), it stays signed in.

Pages are shown to the AI as text plus its accessibility tree: a numbered list of the controls it can use, by
role, name and state, grouped by where they are: [12] button "Sign in" (disabled). When that isn't enough (a
chart, a map, a page drawn on a canvas), browser_look takes a screenshot and a vision model answers a question
about it (master plan 10: the tree first, a screenshot only when needed).
"""
import asyncio
import json
import re
import time

from core import channel
from core.config import DATA
from core.events import EVENTS
from core.tools import tool

_state = {"pw": None, "ctx": None, "page": None, "frames": {}}
_lock = asyncio.Lock()

# Master plan 10: the page as its accessibility tree. Each control is listed by its role and accessible name (the
# name a screen reader would say: aria-label, the <label> it belongs to, alt text...) with its state (checked,
# expanded, disabled, required, current value), grouped by the part of the page it's in (navigation, a form, a
# dialog). When a dialog is open only its controls are listed, since the page behind it can't be clicked anyway.
# Open shadow roots and frames are included. Password fields only say whether they're filled, never what's in them.
_MARK_JS = r"""
([start, limit]) => {
  const SEL = 'a[href], button, input:not([type=hidden]), textarea, select, summary, [role=button], [role=link], ' +
    '[role=tab], [role=menuitem], [role=menuitemcheckbox], [role=menuitemradio], [role=option], [role=checkbox], ' +
    '[role=radio], [role=switch], [role=combobox], [role=textbox], [role=searchbox], [role=slider], [role=treeitem], ' +
    '[contenteditable=true], [onclick], [tabindex="0"]';
  const GROUP = 'dialog, [role=dialog], [role=alertdialog], nav, [role=navigation], form, [role=form], [role=search], ' +
    'header, [role=banner], footer, [role=contentinfo], aside, [role=complementary], main, [role=main]';
  const clean = t => (t || '').trim().replace(/\s+/g, ' ');
  const text = el => clean(el.innerText || el.textContent);
  const roots = [];
  (function walk(root) {
    roots.push(root);
    for (const el of root.querySelectorAll('*')) if (el.shadowRoot) walk(el.shadowRoot);
  })(document);
  for (const r of roots) r.querySelectorAll('[data-jv]').forEach(e => e.removeAttribute('data-jv'));
  const byId = (el, id) => { const r = el.getRootNode(); return (r.getElementById ? r.getElementById(id) : null) || document.getElementById(id); };
  const INPUT = {checkbox: 'checkbox', radio: 'radio', range: 'slider', submit: 'button', button: 'button', reset: 'button',
                 image: 'button', search: 'searchbox', file: 'file upload', email: 'textbox', tel: 'textbox',
                 url: 'textbox', number: 'spinbutton', date: 'date', time: 'time', color: 'color'};
  function role(el) {
    const r = clean(el.getAttribute('role')).split(' ')[0];
    if (r) return r;
    const tag = el.tagName.toLowerCase();
    if (tag === 'input') return INPUT[(el.type || '').toLowerCase()] || 'textbox';
    return {a: 'link', button: 'button', select: 'combobox', textarea: 'textbox', summary: 'button'}[tag]
      || (el.isContentEditable ? 'textbox' : 'clickable');
  }
  function name(el) {
    const by = el.getAttribute('aria-labelledby');
    if (by) { const s = clean(by.split(/\s+/).map(id => { const n = byId(el, id); return n ? text(n) : ''; }).join(' ')); if (s) return s; }
    const al = clean(el.getAttribute('aria-label'));
    if (al) return al;
    if (el.labels && el.labels.length) { const s = clean(Array.from(el.labels).map(text).join(' ')); if (s) return s; }
    const tag = el.tagName.toLowerCase(), t = (el.type || '').toLowerCase();
    if (tag === 'input' && ['submit', 'button', 'reset'].includes(t)) return clean(el.value);
    if (tag === 'input' && t === 'image') return clean(el.alt);
    if (!['input', 'textarea', 'select'].includes(tag)) {
      const s = text(el); if (s) return s;
      const img = el.querySelector('img[alt], svg title'); if (img) { const a = clean(img.alt || img.textContent); if (a) return a; }
    }
    return clean(el.getAttribute('placeholder') || el.getAttribute('title') || el.getAttribute('name'));
  }
  function states(el) {
    const s = [], tag = el.tagName.toLowerCase(), t = (el.type || '').toLowerCase(), a = k => el.getAttribute(k);
    if (el.disabled || a('aria-disabled') === 'true') s.push('disabled');
    if (t === 'checkbox' || t === 'radio') s.push(el.checked ? 'checked' : 'not checked');
    else if (a('aria-checked')) s.push(a('aria-checked') === 'true' ? 'checked' : a('aria-checked') === 'mixed' ? 'partly checked' : 'not checked');
    if (a('aria-pressed')) s.push(a('aria-pressed') === 'true' ? 'pressed' : 'not pressed');
    if (a('aria-expanded')) s.push(a('aria-expanded') === 'true' ? 'expanded' : 'collapsed');
    if (a('aria-selected') === 'true' || (a('aria-current') && a('aria-current') !== 'false')) s.push('current');
    if (el.required || a('aria-required') === 'true') s.push('required');
    if (a('aria-invalid') === 'true' || (el.validity && el.value && !el.validity.valid)) s.push('invalid');
    if (tag === 'select') { const o = el.options[el.selectedIndex]; if (o) s.push('value "' + clean(o.text).slice(0, 40) + '"'); }
    else if (t === 'password') s.push(el.value ? 'filled' : 'empty');
    else if ((tag === 'input' && !['checkbox', 'radio', 'submit', 'button', 'reset', 'image', 'file'].includes(t)) || tag === 'textarea')
      s.push(el.value ? 'value "' + clean(el.value).slice(0, 40) + '"' : 'empty');
    return s;
  }
  const shown = el => {
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2 || r.bottom < 0 || r.top > innerHeight * 3) return false;
    if (el.checkVisibility && !el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})) return false;
    return el.getAttribute('aria-hidden') !== 'true' && !el.closest('[inert]');
  };
  let modal = null;
  try { modal = document.querySelector(':modal'); } catch (e) {}
  if (!modal) modal = Array.from(document.querySelectorAll('[aria-modal=true], [role=alertdialog]')).find(shown) || null;
  const groupName = g => {
    const tag = g.tagName.toLowerCase(), r = g.getAttribute('role') || {dialog: 'dialog', nav: 'navigation', form: 'form',
      header: 'banner', footer: 'footer', aside: 'side panel', main: 'main'}[tag] || tag;
    const n = clean(g.getAttribute('aria-label')) || (g.getAttribute('aria-labelledby') && byId(g, g.getAttribute('aria-labelledby'))
      ? text(byId(g, g.getAttribute('aria-labelledby'))) : '') || (r.includes('dialog') ? text(g.querySelector('h1,h2,h3') || g).slice(0, 50) : '');
    return r + (n ? ' "' + n.slice(0, 50) + '"' : '');
  };
  const out = []; let i = start, last = null, seen = new Set();
  for (const root of roots) {
    for (const el of root.querySelectorAll(SEL)) {
      if (seen.has(el) || !shown(el)) continue;
      if (modal && !modal.contains(el) && !(el.getRootNode().host && modal.contains(el.getRootNode().host))) continue;
      seen.add(el);
      if (el.parentElement && el.parentElement.closest('a[href], button') && !['input', 'select', 'textarea'].includes(el.tagName.toLowerCase())) continue;
      const g = el.closest(GROUP);
      const gn = g ? groupName(g) : '';
      if (gn !== last) { if (gn) out.push('In ' + gn + ':'); last = gn; }
      i += 1; el.setAttribute('data-jv', i);
      const st = states(el);
      out.push(`${gn ? '  ' : ''}[${i}] ${role(el)} "${name(el).slice(0, 80)}"${st.length ? ' (' + st.join(', ') + ')' : ''}`);
      if (i - start >= limit) break;
    }
    if (i - start >= limit) break;
  }
  const visual = document.querySelectorAll('canvas').length > 0 && Array.from(document.querySelectorAll('canvas'))
    .some(c => { const r = c.getBoundingClientRect(); return r.width * r.height > innerWidth * innerHeight * 0.25; });
  return {lines: out, next: i, modal: modal ? groupName(modal) : '', visual,
          textLen: (document.body ? document.body.innerText || '' : '').trim().length};
}
"""
LIMIT = 150


def _mem_free_mb() -> int:
    try:
        for line in open("/proc/meminfo"):
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    except OSError:
        pass
    return 10 ** 6


def _chrome_args() -> list[str]:
    """2.4: on the 4 GB server Chromium gets room for heavy pages (more renderers, a bigger JS heap)."""
    from core.sandbox import roomy
    big = roomy()
    return ["--disable-dev-shm-usage", f"--renderer-process-limit={4 if big else 2}", "--disable-gpu",
            "--no-first-run", "--disable-background-networking",
            f"--js-flags=--max-old-space-size={768 if big else 192}"]


def _idle_limit() -> int:
    from core.sandbox import roomy
    return 1200 if roomy() else 300   # 20 quiet minutes on the big server (logins and long tasks stay open)


async def _page():
    _state["used"] = time.time()
    if _state["page"] and not _state["page"].is_closed():
        return _state["page"]
    # starting Chromium with too little free memory freezes everything (mattered most on the 1 GB server)
    if _mem_free_mb() < 320:
        raise RuntimeError("The server is short on memory right now, so the browser can't start. Try again in a minute.")
    from playwright.async_api import async_playwright

    if not _state["pw"]:
        _state["pw"] = await async_playwright().start()
    if not _state["ctx"]:
        _state["ctx"] = await _state["pw"].chromium.launch_persistent_context(
            str(DATA / "browser-profile"), headless=True, viewport={"width": 1280, "height": 900},
            args=_chrome_args(),
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                       "Chrome/130.0 Safari/537.36")
    pages = _state["ctx"].pages
    _state["page"] = pages[0] if pages else await _state["ctx"].new_page()
    _ensure_reaper()
    return _state["page"]


async def _mark(page) -> dict:
    """Number every control in the page and its frames; remembers which frame each number is in."""
    lines, nxt, frames, modal, visual, text_len = [], 0, {}, "", False, 0
    for fr in [page.main_frame] + [f for f in page.frames if f is not page.main_frame]:
        if fr.is_detached() or nxt >= LIMIT:
            continue
        try:
            got = await fr.evaluate(_MARK_JS, [nxt, LIMIT - nxt])
        except Exception:
            continue
        if fr is not page.main_frame and got["lines"]:
            lines.append(f"In a frame ({(fr.url or '')[:60]}):")
        for n in range(nxt + 1, got["next"] + 1):
            frames[n] = fr
        lines += got["lines"]
        nxt = got["next"]
        if fr is page.main_frame:
            modal, visual, text_len = got["modal"], got["visual"], got["textLen"]
    _state["frames"] = frames
    _state["labels"] = {int(m.group(1)): l.strip() for l in lines if (m := re.match(r"\s*\[(\d+)\]", l))}
    return {"lines": lines, "modal": modal, "visual": visual, "text_len": text_len, "count": nxt}


def control_label(element) -> str:
    """What a numbered control says and which page it's on, for the check on whether he asked for this step."""
    try:
        s = (_state.get("labels") or {}).get(int(element), "")
        return f"{s} at {_state['page'].url[:120]}" if s else ""
    except Exception:
        return ""


def _loc(page, element: int):
    """The numbered control, in whichever frame it was found."""
    fr = (_state.get("frames") or {}).get(int(element)) or page.main_frame
    return fr.locator(f'[data-jv="{int(element)}"]')


async def _snapshot(page, text_limit=6000) -> str:
    await page.wait_for_timeout(800)
    EVENTS.emit("browser", url=page.url)
    try:
        m = await _mark(page)
        elements = "\n".join(m["lines"]) or "(none)"
    except Exception:
        m, elements = {"modal": "", "visual": False, "text_len": 0, "count": 0}, "(couldn't list elements)"
    try:
        text = await page.inner_text("body")
    except Exception:
        text = ""
    text = "\n".join(l for l in (x.strip() for x in text.splitlines()) if l)[:text_limit]
    notes = []
    if m["modal"]:
        notes.append(f"A {m['modal']} is open over the page; only its controls are listed. Close or answer it first.")
    if m["visual"] or (m["count"] < 3 and m["text_len"] < 200):
        notes.append("This page is mostly graphics, so the text may not show what's on it: browser_look can see it.")
    return (f"URL: {page.url}\nTITLE: {await page.title()}\n" + "".join(f"NOTE: {n}\n" for n in notes) +
            f"\nPAGE TEXT:\n{text}\n\nCONTROLS (role \"name\" (state)):\n{elements}")


@tool("Open a URL in your cloud browser and see the page with numbered clickable elements.", url="Full URL")
async def browser_open(url: str) -> str:
    async with _lock:
        page = await _page()
        if not url.startswith("http"):
            url = "https://" + url
        await page.goto(url, wait_until="domcontentloaded", timeout=45000)
        return await _snapshot(page)


@tool("Click a numbered element on the current browser page.", element="Number from the element list")
async def browser_click(element: int) -> str:
    async with _lock:
        page = await _page()
        await _loc(page, element).click(timeout=10000)
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=10000)
        except Exception:
            pass
        return await _snapshot(page)


@tool("Type into a numbered input on the current browser page.", element="Number from the element list",
      text="What to type", press_enter="Press Enter afterwards")
async def browser_type(element: int, text: str, press_enter: bool = False) -> str:
    async with _lock:
        page = await _page()
        loc = _loc(page, element)
        await loc.fill(text, timeout=10000)
        if press_enter:
            await loc.press("Enter")
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=10000)
            except Exception:
                pass
        return await _snapshot(page)


@tool("Pick an option in a numbered dropdown.", element="Number", option="Visible option text")
async def browser_select(element: int, option: str) -> str:
    async with _lock:
        page = await _page()
        await _loc(page, element).select_option(label=option, timeout=10000)
        return await _snapshot(page)


@tool("Scroll the current page and see it again.", direction="'down' or 'up'")
async def browser_scroll(direction: str = "down") -> str:
    async with _lock:
        page = await _page()
        await page.mouse.wheel(0, 900 if direction == "down" else -900)
        return await _snapshot(page)


@tool("Go back to the previous page.")
async def browser_back() -> str:
    async with _lock:
        page = await _page()
        await page.go_back()
        return await _snapshot(page)


@tool("Re-read the current page (text and element numbers).")
async def browser_read() -> str:
    async with _lock:
        return await _snapshot(await _page(), text_limit=15000)


@tool("Send the user a screenshot of what the cloud browser is showing.", caption="Optional caption")
async def browser_screenshot(caption: str = "") -> str:
    async with _lock:
        page = await _page()
        path = DATA / "browser-shot.png"
        await page.screenshot(path=str(path))
    await channel.current().send_file(path, caption or page.url)
    return "Screenshot sent to the user."


@tool("Look at the cloud browser's page as a picture and answer a question about it, for what the page text and "
      "controls don't show: a chart, a map, a picture, where something is on screen, a page drawn on a canvas. "
      "Read the page text first; this costs a vision call.", question="What to find out from how the page looks")
async def browser_look(question: str = "Describe what this page shows. Be specific.") -> str:
    from core.vision import describe
    async with _lock:
        page = await _page()
        shot = await page.screenshot(type="jpeg", quality=80)
        url = page.url
    return f"(From a screenshot of {url})\n" + await describe(shot, question)


# ---------- live view for the web app (you can watch, and take over to log in) ----------

async def live_screenshot() -> bytes | None:
    if not _state["page"] or _state["page"].is_closed():
        return None
    async with _lock:
        return await _state["page"].screenshot(type="jpeg", quality=60)


async def live_action(action: str, x: float = 0, y: float = 0, text: str = "", key: str = "", url: str = "") -> dict:
    """x, y are fractions (0-1) of the visible page, so any screen size works."""
    async with _lock:
        page = await _page()
        vw, vh = page.viewport_size["width"], page.viewport_size["height"]
        if action == "click":
            await page.mouse.click(x * vw, y * vh)
        elif action == "type":
            await page.keyboard.type(text, delay=20)
        elif action == "key":
            await page.keyboard.press(key)
        elif action == "scroll":
            await page.mouse.wheel(0, 700 if y >= 0 else -700)
        elif action == "goto":
            await page.goto(url if url.startswith("http") else "https://" + url, wait_until="domcontentloaded")
        elif action == "back":
            await page.go_back()
        await page.wait_for_timeout(500)
        EVENTS.emit("browser", url=page.url)
        return {"url": page.url, "title": await page.title()}


# ---------- live stream: Chromium's own screencast, pushed as frames over one socket ----------
# Instead of the app asking for a fresh screenshot every 2 s (and every click waiting for the page to finish
# loading), Chromium sends a JPEG each time the page actually repaints, and every input goes straight to the
# page without waiting. Loading state, URL and title are pushed as they change.

_viewers: set = set()
_cast = {"cdp": None, "page": None}


async def _broadcast(msg):
    dead = []
    for ws in list(_viewers):
        try:
            if isinstance(msg, (bytes, bytearray)):
                await ws.send_bytes(msg)
            else:
                await ws.send_json(msg)
        except Exception:
            dead.append(ws)
    for ws in dead:
        _viewers.discard(ws)


async def _status(page, loading=None):
    try:
        title = await page.title()
    except Exception:
        title = ""
    msg = {"t": "status", "url": page.url, "title": title}
    if loading is not None:
        msg["loading"] = loading
    await _broadcast(msg)


async def _start_cast(page):
    """(Re)attach the screencast to the page Jarvis is showing (also after a site opens a new tab)."""
    import base64

    if _cast["page"] is page and _cast["cdp"]:
        return
    if _cast["cdp"]:
        try:
            await _cast["cdp"].send("Page.stopScreencast")
            await _cast["cdp"].detach()
        except Exception:
            pass
    cdp = await page.context.new_cdp_session(page)
    _cast.update(cdp=cdp, page=page)

    def on_frame(p):
        asyncio.ensure_future(cdp.send("Page.screencastFrameAck", {"sessionId": p["sessionId"]}))
        if _viewers:
            asyncio.ensure_future(_broadcast(base64.b64decode(p["data"])))

    cdp.on("Page.screencastFrame", on_frame)
    if not getattr(page, "_jv_hooks", False):
        page._jv_hooks = True
        page.on("framenavigated", lambda f: f == page.main_frame and asyncio.ensure_future(_status(page, True)))
        page.on("domcontentloaded", lambda _: asyncio.ensure_future(_status(page)))
        page.on("load", lambda _: asyncio.ensure_future(_status(page, False)))
    if not getattr(page.context, "_jv_hooks", False):
        page.context._jv_hooks = True

        def popup(p):   # a site opened a new tab: show that one
            _state["page"] = p
            asyncio.ensure_future(_start_cast(p))
        page.context.on("page", popup)
    await cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 62, "maxWidth": 1280, "maxHeight": 900,
                                            "everyNthFrame": 1})


async def _reap():
    """Close Chromium after a quiet spell (5 minutes on the small server, 20 on the big one) to give memory back."""
    while True:
        await asyncio.sleep(60)
        if _state["ctx"] and not _viewers and time.time() - _state.get("used", 0) > _idle_limit():
            try:
                await _state["ctx"].close()
            except Exception:
                pass
            _state.update(ctx=None, page=None)
            _cast.update(cdp=None, page=None)
            return


def _ensure_reaper():
    t = _state.get("reaper")
    if not t or t.done():
        _state["reaper"] = asyncio.ensure_future(_reap())


async def _stop_cast():
    if _cast["cdp"] and not _viewers:
        try:
            await _cast["cdp"].send("Page.stopScreencast")
            await _cast["cdp"].detach()
        except Exception:
            pass
        _cast.update(cdp=None, page=None)


def _as_url(text: str) -> str:
    """What you type in the address bar: a site, or a search."""
    t = text.strip()
    if t.startswith(("http://", "https://")):
        return t
    if " " not in t and "." in t and not t.endswith("."):
        return "https://" + t
    from urllib.parse import quote_plus
    return "https://duckduckgo.com/?q=" + quote_plus(t)   # Google blocks searches from cloud servers


async def _act(page, m: dict):
    vw, vh = page.viewport_size["width"], page.viewport_size["height"]
    a = m.get("a")
    if a == "click":
        await page.mouse.click(float(m.get("x", 0)) * vw, float(m.get("y", 0)) * vh)
    elif a == "move":
        await page.mouse.move(float(m.get("x", 0)) * vw, float(m.get("y", 0)) * vh)
    elif a == "wheel":
        await page.mouse.wheel(float(m.get("dx", 0)), max(-3000.0, min(3000.0, float(m.get("dy", 0)))))
    elif a == "type":
        await page.keyboard.insert_text(str(m.get("text", ""))[:2000])
    elif a == "key":
        await page.keyboard.press(str(m.get("key", ""))[:40])
    elif a == "goto":
        await _status(page, True)
        await page.goto(_as_url(str(m.get("url", ""))), wait_until="commit", timeout=30000)
    elif a == "back":
        await _status(page, True)
        await page.go_back(wait_until="commit", timeout=15000)
    elif a == "forward":
        await _status(page, True)
        await page.go_forward(wait_until="commit", timeout=15000)
    elif a == "reload":
        await _status(page, True)
        await page.reload(wait_until="commit", timeout=30000)
    elif a == "stop":
        await page.evaluate("window.stop()")
        await _status(page, False)


async def live_socket(ws):
    """One viewer of the live browser. Opening the tab doesn't start Chromium; the first page you open does.
    Inputs run in order but never wait for a page to finish loading."""
    import aiohttp

    _viewers.add(ws)
    queue: asyncio.Queue = asyncio.Queue()

    async def worker():
        while True:
            m = await queue.get()
            try:
                if not (_state["page"] and not _state["page"].is_closed()):
                    if m.get("a") != "goto":
                        continue   # nothing open yet: only opening a page starts the browser
                    await _start_cast(await _page())
                    _ensure_reaper()
                _state["used"] = time.time()
                await _act(_state["page"], m)
            except Exception as e:
                await _broadcast({"t": "error", "message": str(e).splitlines()[0][:160]})
                if _state["page"]:
                    await _status(_state["page"], False)

    w = asyncio.ensure_future(worker())
    try:
        page = _state["page"] if _state["page"] and not _state["page"].is_closed() else None
        blank = page is None or (page.url or "about:blank") == "about:blank"
        if page:
            await _start_cast(page)
        await ws.send_json({"t": "status", "url": "" if blank else page.url,
                            "title": "" if blank else await page.title(), "loading": False, "blank": blank})
        if not blank:   # repaint at once so the view isn't empty until something changes
            try:
                await ws.send_bytes(await page.screenshot(type="jpeg", quality=62))
            except Exception:
                pass
        async for msg in ws:
            if msg.type != aiohttp.WSMsgType.TEXT:
                continue
            try:
                m = json.loads(msg.data)
            except ValueError:
                continue
            if m.get("a") == "move" and not queue.empty():
                continue   # don't let hover moves pile up behind real input
            queue.put_nowait(m)
    finally:
        w.cancel()
        _viewers.discard(ws)
        await _stop_cast()
        if _state["ctx"]:
            _ensure_reaper()

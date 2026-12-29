"""Jarvis's memory tools: remember / update / forget a fact, undo the last change, edit the instructions file,
search past conversations, and the weekly "are these still right?" memory check. The memory itself is core/memory.py."""
from core.memory import MEMORY, SECRET_REFUSED, SecretInMemory
from core.tools import tool


@tool("Save a durable fact or preference about the user to long-term memory. Facts are dated, and a newer fact "
      "retires the one it replaces: pass replaces with the old memory's # when it changes something you already "
      "know (a newer fact about the same thing is also caught by itself). The old one stays in the history.",
      fact="One self-contained sentence, e.g. 'Alex's professor for ECE 220 is Dr. Smith'",
      replaces="The # of a saved memory this one replaces, or 0")
def remember(fact: str, replaces: int = 0) -> str:
    from core import facts
    try:
        replaces = int(str(replaces or 0).lstrip("#") or 0)
    except ValueError:
        replaces = 0
    try:
        got = MEMORY.save_fact(fact, replaces or None)
    except SecretInMemory as e:
        return SECRET_REFUSED + str(e)
    if got["known"]:
        return f"Already known as memory #{got['id']} (marked as still right)."
    out = f"Saved as memory #{got['id']}."
    if got["replaced"]:
        oid, otext = got["replaced"][0]
        return out + f" It replaces #{oid} ({otext}), which is retired; undo_memory_change brings it back."
    close = facts.near(fact, skip={got["id"]})
    if close:
        out += " Close to " + "; ".join(f"#{c['key']} ({c['text']})" for c in close[:2]) + \
               ". If the new one replaces it, forget the old one."
    return out


@tool("Change the text of a saved memory.", memory_id="The # number", new_text="Replacement sentence")
def update_memory(memory_id: int, new_text: str) -> str:
    try:
        return "Updated." if MEMORY.update_fact(memory_id, new_text) else "No such memory."
    except SecretInMemory as e:
        return SECRET_REFUSED + str(e)


@tool("Delete a saved memory by its # number.", memory_id="The # number")
def forget(memory_id: int) -> str:
    return "Forgotten." if MEMORY.remove_fact(memory_id) else "No such memory."


@tool("Undo the most recent memory change (add, edit or delete).")
def undo_memory_change() -> str:
    return MEMORY.undo_last()


@tool("Read or rewrite the user's instructions file (standing rules for how they want things done). "
      "To change it: read it first, then pass the complete new text.",
      new_text="Full replacement text; leave empty to just read it")
def edit_instructions(new_text: str = "") -> str:
    from core.config import DATA

    p = DATA / "instructions.md"
    if not new_text:
        return p.read_text(encoding="utf-8") if p.exists() else "(empty)"
    from core.fileio import save_text
    save_text(p, new_text)
    return "Instructions updated."


@tool("Search every past conversation (yours and your agents') for something said earlier.",
      text="Words to look for")
def search_history(text: str) -> str:
    import datetime as dt

    from core import recall
    rows = recall.search(text, 10)   # by meaning and words on the bigger server
    if rows is None:
        rows = MEMORY.search_messages(text, 10)
    if not rows:
        return "Nothing found."
    return "\n".join(f"[{dt.datetime.fromtimestamp(r['ts']):%b %d %H:%M}] ({r['chat']}) {r['role']}: "
                     f"{r['content'][:400]}" for r in rows)


@tool("Look through saved memories, skills and people/project notes, by meaning as well as words (the prompt only "
      "carries the newest memories). Use before saying you don't know something about him.",
      text="What to look for, e.g. 'professor', 'bike lock', 'Sam birthday', 'how I like my notes'")
def recall_memory(text: str) -> str:
    from core import facts
    found, _ = facts.search(text, 15)
    return "\n".join(f["show"] for f in found) or "No saved memory matches that."


@tool("The weekly memory check: show the facts waiting for his answer, or record which are still right. When he "
      "answers the check, pass 'all' for \"all good\", or the numbers he said are right ('1, 3'). For a wrong one, "
      "fix it with update_memory or forget using the # shown, then mark the rest.",
      which="'all', the check's numbers ('1, 3') or memory #s ('#12'); leave empty to see the check")
def confirm_memories(which: str = "") -> str:
    from core import facts
    return facts.answer(which)


@tool("Start a memory check now: up to five saved facts he hasn't confirmed lately, to ask whether they're still "
      "right. Use when he asks you to check or tidy what you remember about him.")
def memory_check_now() -> str:
    from core import facts
    return facts.start_check() or "Everything I remember was saved or confirmed in the last week."

"""Skills: plain markdown playbooks in server/skills/ that Jarvis follows and writes itself.

Each file starts with a short header:
    ---
    name: morning-brief
    description: What to put in the 8am brief and how to format it
    ---
    1. ...steps...
"""
import re

from core.config import SKILLS
from core.tools import tool


def _parse(path):
    text = path.read_text(encoding="utf-8")
    meta = {"name": path.stem, "description": ""}
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", text, re.S)
    body = text
    if m:
        body = m.group(2)
        for line in m.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip()] = v.strip()
    return meta, body


def list_skill_summaries() -> str:
    lines = []
    for p in sorted(SKILLS.glob("*.md")):
        meta, _ = _parse(p)
        trial = " (new, on trial)" if meta.get("status") == "trial" else ""
        lines.append(f"- {meta['name']}: {meta['description']}{trial}")
    return "\n".join(lines) or "(none yet)"


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:60] or "skill"


@tool("Load the full steps of one of your skills.", name="Skill name from your skills list")
def read_skill(name: str) -> str:
    p = SKILLS / f"{_slug(name)}.md"
    if not p.exists():
        return f"No skill called {name}. Available:\n{list_skill_summaries()}"
    return p.read_text(encoding="utf-8")


@tool("Create or overwrite a skill: a reusable playbook for a workflow, so you do it the same way next time.",
      name="Short kebab-case name", description="One line: when to use it",
      steps="Markdown numbered steps, including which tools to use and any gotchas you discovered")
def save_skill(name: str, description: str, steps: str) -> str:
    slug = _slug(name)
    path = SKILLS / f"{slug}.md"
    if path.exists():
        from core import autoskill
        meta, _ = autoskill.read(path)
        if autoskill.is_auto(meta):   # an auto-skill keeps its test; changed steps go back on trial
            meta.update(description=" ".join(description.split()), status="trial", passes=0, misses=0)
            autoskill.write(path, meta, steps)
            return f"Saved skill '{slug}' (back on trial until its test passes again)."
    path.write_text(f"---\nname: {slug}\ndescription: {description}\n---\n{steps.strip()}\n", encoding="utf-8")
    return f"Saved skill '{slug}'."


@tool("Delete one of your skills.", name="Skill name")
def delete_skill(name: str) -> str:
    p = SKILLS / f"{_slug(name)}.md"
    if p.exists():
        p.unlink()
        return "Deleted."
    return "No such skill."

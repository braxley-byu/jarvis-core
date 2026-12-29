"""Tools Jarvis uses to lead his team of agents."""
import asyncio

from core.agents import TEAM
from core.tools import tool


@tool("Hand a task to an agent on your team (or 'helper' for a one-off side job).",
      agent="Agent name from your team list", task="Complete, self-contained instructions with all context needed",
      wait="True: wait and get the result now. False: run in the background and notify the user when done "
           "(use for long jobs)")
async def delegate(agent: str, task: str, wait: bool = True) -> str:
    if not wait:
        return TEAM.run_background(agent, task)
    return await TEAM.run(agent, task)


@tool("Run several agent tasks at the same time and get all results.",
      tasks="List of objects like {\"agent\": \"research\", \"task\": \"...\"}")
async def delegate_parallel(tasks: list[dict]) -> str:
    jobs = [TEAM.run(t.get("agent", "helper"), t.get("task", "")) for t in tasks[:8]]
    results = await asyncio.gather(*jobs, return_exceptions=True)
    return "\n\n".join(f"## {t.get('agent')}\n{r}" for t, r in zip(tasks, results))


@tool("List the agents on your team with their jobs and tools.")
def list_agents() -> str:
    return "\n".join(f"- {a['name']} {a.get('emoji', '')} {a.get('title', '')} "
                     f"[{'on' if a.get('enabled', True) else 'off'}]: {a.get('role', '')} | tools: "
                     f"{', '.join(a.get('tools', []))}" for a in TEAM.agents.values())


@tool("Create a new agent for the team.", name="Short name, e.g. 'scholarships'",
      title="Display title, e.g. 'Scholarship Hunter'", role="One sentence: what this agent is responsible for",
      instructions="How it should work: rules, style, what to check",
      tools="Tool name patterns it may use, e.g. ['web_search', 'email_*', 'browser_*']", emoji="One emoji")
def create_agent(name: str, title: str, role: str, instructions: str, tools: list[str], emoji: str = "🤖") -> str:
    a = TEAM.upsert({"name": name, "title": title, "role": role, "instructions": instructions, "tools": tools,
                     "emoji": emoji, "enabled": True})
    return f"Agent '{a['name']}' is on the team."


@tool("Change an existing agent; pass only what changes.", name="Agent name", title="New title",
      role="New role", instructions="New instructions", tools="New tool patterns", enabled="Turn it on/off")
def update_agent(name: str, title: str = "", role: str = "", instructions: str = "",
                 tools: list[str] | None = None, enabled: bool | None = None) -> str:
    if name not in TEAM.agents:
        return "No such agent."
    patch = {k: v for k, v in dict(title=title, role=role, instructions=instructions).items() if v}
    if tools is not None:
        patch["tools"] = tools
    if enabled is not None:
        patch["enabled"] = enabled
    TEAM.upsert({"name": name, **patch})
    return "Updated."


@tool("Remove an agent from the team.", sensitive=True, name="Agent name")
def delete_agent(name: str) -> str:
    return "Removed." if TEAM.delete(name) else "No such agent."


@tool("Browse the agent library: ready-made specialists (tutor, career coach, hardware engineer, meal planner...).",
      search="Optional words describing the job, e.g. 'resume' or 'circuits'")
def agent_library(search: str = "") -> str:
    from core.agent_library import search as find
    hits = find(search)
    if not hits:
        return "No specialist in the library matches; create_agent can make one."
    return "\n".join(f"- {a['name']} ({a['title']}, {a['category']}){' [on team]' if a['name'] in TEAM.agents else ''}: "
                     f"{a['role']}" for a in hits[:20])


@tool("Add a specialist from the agent library to the team.", name="Library name, e.g. 'tutor'")
def hire_agent(name: str) -> str:
    a = TEAM.hire(name)
    return f"{a['title']} joined the team as '{a['name']}'." if a else f"No library agent called {name}."


@tool("List background jobs your agents are working on or finished recently (they survive restarts).")
def background_jobs() -> str:
    import time as _t
    from core import jobs
    rows = jobs.listing()[:12]
    if not rows:
        return "No background jobs."
    def ago(ts):
        m = int((_t.time() - ts) // 60)
        return f"{m} min ago" if m < 120 else f"{m // 60} h ago"
    out = "\n".join(f"- [{j['status']}] {j['agent']}: {j['task'][:90]} (started {ago(j['started'])}"
                    + (f", {len(j['steps'])} steps done" if j.get("steps") else "") + ")"
                    + (f"\n  result: {j.get('result', '')[:160]}" if j.get("result") else "") for j in rows)
    try:
        from abilities import waits
        w = waits.listing_text()
        if w:
            out += "\n\nWaiting for:\n" + w
    except Exception:
        pass
    return out

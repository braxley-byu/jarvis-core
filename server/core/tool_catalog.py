"""The tool catalog: the always-on tools, the lead's core tools, and the groups a request unlocks.

Kept apart from core/brain.py so the brain file stays about the think, use tools, answer loop. The brain imports every
name here, so `brain.TOOL_GROUPS` and friends work everywhere. When you add an ability, add its tools to a group here
(or to ALWAYS_TOOLS) so the assistant can find them.
"""
from __future__ import annotations

import fnmatch  # noqa: F401  (kept for abilities that import it from here)
import functools
import re
from typing import Callable


# The lead keeps a lean toolbelt so each request stays small (free-tier token limits) and fast.
# Heavier work goes to the team: browser -> research, code/server -> builder.
LEAD_CORE_TOOLS = [
    "remember", "recall_memory", "update_memory", "forget", "undo_memory_change", "edit_instructions", "search_history",
    "confirm_memories", "memory_check_now",
    "read_skill", "save_skill", "delete_skill",
    "create_routine", "schedule_once", "list_routines", "delete_routine", "pause_routine", "run_routine_now",
    "start_mode", "end_mode", "save_mode", "list_modes",
    "delegate", "delegate_parallel", "background_jobs", "list_agents", "create_agent", "update_agent", "delete_agent",
    "agent_library", "hire_agent", "deep_job", "drive_*", "doc_*", "sheet_*",
    "connector_*", "list_connectors", "search_connector_catalog", "add_connector", "remove_connector", "api_*",
    "web_search", "read_webpage", "get_weather", "stock_quote", "air_quality", "message_user", "send_file_to_user",
    "note_*", "task_*", "read_document", "analyze_image", "research", "unlock_tools", "bench_*",
    "person_*", "project_*", "graph_forget", "action_log", "create_tool", "list_custom_tools", "read_custom_tool",
    "delete_custom_tool", "run_code_with_tools",
]

# The lead only *sees* the always-on tools plus the groups a message needs. Fewer tool descriptions per
# request = faster answers and fewer free-tier "request too large" errors. It can unlock more any time.
ALWAYS_TOOLS = ["remember", "recall_memory", "confirm_memories", "search_history", "web_search", "read_webpage",
                "get_weather", "schedule_once", "delegate", "message_user", "send_file_to_user", "task_add", "task_list",
                "note_add", "unlock_tools", "deep_job", "person_remember", "project_log"]

TOOL_GROUPS = {
    "live": (["stock_quote", "air_quality"], "stock/ETF/crypto prices and air quality"),
    "diagnostics": (["action_log"], "your action log: everything you and your agents did"),
    "organizer": (["note_*", "task_*"], "notes and the to-do list (edit, complete, delete, search)"),
    "research": (["research", "read_document", "analyze_image"], "deep web research, PDFs/Word/Excel, images"),
    "routines": (["create_routine", "list_routines", "delete_routine", "pause_routine", "run_routine_now"],
                 "repeating routines and scheduled jobs"),
    "self": (["create_tool", "list_custom_tools", "read_custom_tool", "delete_custom_tool"],
             "write yourself a new tool when nothing fits, and manage the ones you've written"),
    "drive": (["drive_*", "doc_*", "sheet_*"], "Google Drive, Docs and Sheets: find, read, create, edit"),
    "modes": (["start_mode", "end_mode", "save_mode", "list_modes", "schedule_once"],
              "modes: a saved bundle of steps for a situation (study, focus, wind down)"),
    "team": (["delegate_parallel", "list_agents", "create_agent", "update_agent", "delete_agent", "agent_library",
              "hire_agent", "background_jobs"], "manage and run several team agents"),
    "memory": (["update_memory", "forget", "undo_memory_change", "edit_instructions", "read_skill", "save_skill",
                "delete_skill", "memory_check_now"], "edit memories, instructions and skills"),
    "apps": (["connector_*", "list_connectors", "search_connector_catalog", "add_connector", "remove_connector", "api_*"],
             "connected apps (Slack, Notion, GitHub, Spotify… via connectors) and Code Mode: api_search finds an "
             "action in any connected app or saved API spec, api_execute runs it"),
    "people": (["person_*", "project_*", "graph_forget"], "notes on the people in the user's life and their projects"),
    "maker": (["bench_*"], "electronics maths (resistor colours, standard values, dividers, LED resistors, Ohm's law, "
              "RC, battery life)"),
    "browser": (["browser_*"], "your own cloud browser: open pages, click, type, read, screenshot"),
    "code": (["run_code_with_tools", "run_python", "read_file", "write_file", "list_files", "server_shell"],
             "write a Python script that calls your tools in a loop and does the math (totals, averages, tables), "
             "or run commands in your sealed workspace"),
}
# What the standing instructions say about each group. The full text above goes along only while a group is in use.
GROUP_BRIEF = {
    "live": "stocks, crypto, air quality", "diagnostics": "your action log", "organizer": "notes and to-dos",
    "research": "deep web research, documents, images", "routines": "repeating jobs",
    "self": "write yourself new tools", "drive": "Google Drive, Docs, Sheets", "modes": "saved modes",
    "team": "manage your agents", "memory": "edit memories, instructions, skills",
    "apps": "connected apps (Slack, Notion, GitHub, Spotify...)", "people": "notes on people and projects",
    "maker": "electronics maths", "browser": "your cloud browser",
    "code": "a script that loops over your tools and does the math",
}
GROUP_HINTS = {
    "code": r"\b(every|each|all (of )?(my|the)|total|average|sum|percent|calculate|compute|chart|graph|plot|csv|"
            r"table of|compare .* (across|between)|script|python|shell|command)\b",
    "live": r"\b(stocks?|shares?|ticker|etf|crypto|bitcoin|btc|ethereum|s&p|nasdaq|dow|air quality|aqi|smog|"
            r"pollution)\b|\$[a-z]{1,5}\b",
    "diagnostics": r"\b(what did you do|action log|audit|activity)\b",
    "organizer": r"\b(notes?|to-?dos?|tasks?|list|remind|reminder|done)\b",
    "research": r"\b(research|pdf|document|docx|excel|spreadsheet|image|photo|picture|look up|compare|sources)\b",
    "routines": r"\b(routine|every (day|morning|night|week)|daily|weekly|each (morning|day))\b",
    "drive": r"\b(drive|google docs?|docs?|sheets?|spreadsheet|slides?|document|file)\b",
    "modes": r"\b(mode|focus|wind(ing)? down|bedtime)\b",
    "team": r"\b(agents?|team|specialist|hire|background)\b",
    "memory": r"\b(remember|forget|memory|instruction|skill)\b",
    "apps": r"\b(slack|notion|github|spotify|connector|connect|discord|todoist|trello|linear|dropbox|pipedream|"
            r"composio|zapier|api|openapi|any app)\b",
    "people": r"\b(who is|wife|husband|mom|dad|mother|father|brother|sister|friend|boss|manager|professor|landlord|"
              r"roommate|coworker|project|birthday|anniversary|promised|owe|met with|talked to)\b",
    "maker": r"\b(resistors?|resistance|ohms?|colou?r (code|bands?)|voltage divider|divider|capacitors?|capacitance|"
             r"rc (filter|circuit|time)|time constant|cutoff|led resistor|current limit\w*|battery life|mah|"
             r"breadboard|circuit|e(12|24|96) series)\b",
    "browser": r"\b(website|web ?site|web ?page|browser|log ?in|sign ?in|click|fill (in|out)|form|book|order)\b",
    "self": r"\b(new (tool|ability)|write (a|yourself a) tool|teach yourself|build a tool|you can'?t|add the ability)\b",
}


def guess_groups(text: str) -> set[str]:
    t = (text or "").lower()
    got = {g for g, pat in GROUP_HINTS.items() if re.search(pat, t)}
    try:  # mentioning someone or something with saved notes unlocks those notes
        from abilities.graph import graph_names
        if any(re.search(rf"\b{re.escape(n.lower().split()[0])}\b", t) for n in graph_names() if n.strip()):
            got.add("people")
    except Exception:
        pass
    return got


def tools_for(groups: set[str]) -> Callable[[str], bool]:
    """Which tools ride along with a question that needs these groups: a yes or no for each tool name."""
    return name_check(tuple(ALWAYS_TOOLS + [p for g in sorted(groups) for p in TOOL_GROUPS[g][0]]))


def group_notes(groups: set[str]) -> str:
    """The full notes for the groups in use now."""
    return "\n".join(f"- {g}: {TOOL_GROUPS[g][1]}" for g in sorted(groups) if g in TOOL_GROUPS)


@functools.lru_cache(maxsize=256)
def name_check(patterns: tuple) -> Callable[[str], bool]:
    """One check for "does this tool name match any of these patterns?", the same answers as fnmatch one by one,
    compiled once instead of per tool."""
    if not patterns:
        return lambda name: False
    rx, seen = re.compile("|".join(fnmatch.translate(p) for p in patterns)), {}

    def check(name: str) -> bool:
        if name not in seen:
            if len(seen) > 4000:
                seen.clear()
            seen[name] = bool(rx.match(name))
        return seen[name]
    return check

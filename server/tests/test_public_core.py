"""The public core starts: every ability loads, every group points at real tools, and the standing instructions build."""
import abilities
from core import brain
from core.tool_catalog import ALWAYS_TOOLS, TOOL_GROUPS, name_check
from core.tools import REGISTRY

abilities.load_all()


def test_abilities_load():
    assert len(REGISTRY.tools) > 50
    for name in ("remember", "create_routine", "delegate", "web_search", "create_tool", "bench_ohms_law"):
        assert REGISTRY.get(name), name


def test_every_group_has_tools():
    names = list(REGISTRY.tools)
    for group, (patterns, _notes) in TOOL_GROUPS.items():
        assert any(name_check(tuple(patterns))(n) for n in names), f"group {group} matches no tool"


def test_always_on_tools_exist():
    names = list(REGISTRY.tools)
    for p in ALWAYS_TOOLS:
        assert any(name_check((p,))(n) for n in names), p


def test_instructions_build():
    text = brain.jarvis_prompt()
    assert "TOOL GROUPS" in text and "unlock_tools" in text

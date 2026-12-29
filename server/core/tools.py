"""Tool registry. Decorate a function with @tool and the AI can call it.

    @tool("Get the weather", place="City name")
    def get_weather(place: str) -> str: ...

The JSON schema the model sees is built from the signature and type hints.
Functions can be sync (run in a thread) or async.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import types
import typing
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

_PY_TO_JSON = {str: "string", int: "integer", float: "number", bool: "boolean", list: "array", dict: "object"}


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict
    func: Callable[..., Any] | None = None
    # For remote tools (PC node): an async callable(name, args) -> result
    remote: Callable[[str, dict], Awaitable[Any]] | None = None
    sensitive: bool = False
    tags: set = field(default_factory=set)

    def schema(self) -> dict:
        return {
            "type": "function",
            "function": {"name": self.name, "description": self.description, "parameters": self.parameters},
        }

    async def call(self, args: dict) -> Any:
        if self.remote:
            return await self.remote(self.name, args)
        if inspect.iscoroutinefunction(self.func):
            return await self.func(**args)
        return await asyncio.to_thread(self.func, **args)


class Registry:
    def __init__(self):
        self.tools: dict[str, Tool] = {}

    def add(self, t: Tool):
        self.tools[t.name] = t

    def remove(self, name: str):
        self.tools.pop(name, None)

    def remove_tag(self, tag: str):
        for n in [n for n, t in self.tools.items() if tag in t.tags]:
            del self.tools[n]

    def schemas(self) -> list[dict]:
        return [t.schema() for t in self.tools.values()]

    def get(self, name: str) -> Tool | None:
        return self.tools.get(name)


REGISTRY = Registry()


def _json_type(annotation) -> dict:
    origin = typing.get_origin(annotation)
    if origin is typing.Union or origin is types.UnionType:
        args = [a for a in typing.get_args(annotation) if a is not type(None)]
        annotation = args[0] if args else str
        origin = typing.get_origin(annotation)
    if origin in (list, typing.List):
        inner = typing.get_args(annotation)
        item = _json_type(inner[0]) if inner else {"type": "string"}
        return {"type": "array", "items": item}
    return {"type": _PY_TO_JSON.get(annotation, "string")}


def build_parameters(func: Callable, param_docs: dict[str, str]) -> dict:
    sig = inspect.signature(func)
    hints = typing.get_type_hints(func)
    props, required = {}, []
    for pname, p in sig.parameters.items():
        if pname.startswith("_"):
            continue
        spec = _json_type(hints.get(pname, str))
        if pname in param_docs:
            spec["description"] = param_docs[pname]
        if p.default is inspect.Parameter.empty:
            required.append(pname)
        elif p.default not in (None, ""):
            spec["description"] = (spec.get("description", "") + f" (default: {p.default})").strip()
        props[pname] = spec
    return {"type": "object", "properties": props, "required": required}


def tool(description: str, /, *, sensitive: bool = False, **param_docs: str):
    """Register a function as a tool. sensitive=True lets 'autonomy: confirm' ask first."""

    def wrap(func):
        REGISTRY.add(
            Tool(
                name=func.__name__,
                description=description,
                parameters=build_parameters(func, param_docs),
                func=func,
                sensitive=sensitive,
            )
        )
        return func

    return wrap


def to_text(result: Any, limit: int = 12000) -> str:
    if result is None:
        text = "Done."
    elif isinstance(result, str):
        text = result
    else:
        try:
            text = json.dumps(result, ensure_ascii=False, default=str, indent=1)
        except Exception:
            text = str(result)
    if len(text) > limit:
        text = text[:limit] + f"\n...[truncated, {len(text) - limit} more characters]"
    return text

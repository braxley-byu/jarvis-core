"""Loads config.yaml + .env into one settings object."""
from __future__ import annotations

import os
from pathlib import Path

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ["JARVIS_DATA"]) if os.environ.get("JARVIS_DATA") else ROOT / "data"   # tests use a temp folder
SKILLS = ROOT / "skills"
WORKSPACE = DATA / "workspace"
INBOX = DATA / "inbox"

for d in (DATA, SKILLS, WORKSPACE, INBOX):
    d.mkdir(parents=True, exist_ok=True)


class Config(dict):
    """dict with dotted lookups: cfg.get_path("brain.provider")."""

    def get_path(self, dotted: str, default=None):
        node = self
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node


def load() -> Config:
    load_dotenv(ROOT / ".env")
    path = ROOT / "config.yaml"
    if not path.exists():
        path = ROOT / "config.example.yaml"
    with open(path, encoding="utf-8") as f:
        cfg = Config(yaml.safe_load(f) or {})
    return cfg


def secret(name: str) -> str:
    return os.environ.get(name, "").strip()


def owner_tz():
    """The owner's time zone (config owner.timezone). The server itself runs on UTC."""
    from zoneinfo import ZoneInfo
    return ZoneInfo(CFG.get_path("owner.timezone", "America/Denver"))


CFG = load()

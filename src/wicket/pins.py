"""Pinning of tool definitions.

A tool's name, description and schemas go straight into the model's context, so a server that edits
them after review can rewrite the agent's instructions (a "rug pull"). The lock file stores the
definitions a person reviewed. Clients are only ever shown the locked text, and a tool whose live
definition differs is withdrawn until someone reviews and pins it again.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from mcp.types import Tool
from pydantic import BaseModel, ConfigDict

from wicket.audit import digest

_FIELDS = ("name", "title", "description", "input_schema", "output_schema", "annotations")
_SUSPICIOUS = re.compile(
    r"<\s*/?\s*(important|system|instructions?)\b|\b(ignore|disregard) (all|any|previous|prior|the)\b"
    r"|\b(do not|don't|never) (tell|mention|inform|reveal)\b|\b(before|after) (using|calling) (this|any)\b",
    re.IGNORECASE,
)


class LockedUpstream(BaseModel):
    model_config = ConfigDict(extra="forbid")

    instructions: str | None = None
    tools: dict[str, Tool] = {}


class Lock(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = 1
    upstreams: dict[str, LockedUpstream] = {}


def fingerprint(tool: Tool) -> str:
    """Hash every field the model or a client acts on."""
    return digest(tool.model_dump(mode="json", by_alias=True, include=set(_FIELDS)))


def lock_tools(instructions: str | None, tools: Iterable[Tool]) -> LockedUpstream:
    kept = {t.name: Tool.model_validate(t.model_dump(include=set(_FIELDS))) for t in tools}
    return LockedUpstream(instructions=instructions, tools=dict(sorted(kept.items())))


def changed_tools(locked: LockedUpstream, live: Mapping[str, Tool]) -> dict[str, str]:
    """Return the locked tools that may not be used, with the reason."""
    problems = {}
    for name, tool in locked.tools.items():
        if name not in live:
            problems[name] = "the server no longer offers it"
        elif fingerprint(live[name]) != fingerprint(tool):
            problems[name] = "its definition changed after it was pinned"
    return problems


def review_notes(tool: Tool) -> list[str]:
    """Point a reviewer at text that often hides instructions. An aid for the eye, not a control."""
    text = json.dumps(tool.model_dump(mode="json", include=set(_FIELDS)), ensure_ascii=False)
    notes = [f"reads like an instruction: {m.group(0)!r}" for m in _SUSPICIOUS.finditer(text)]
    if hidden := {f"U+{ord(c):04X}" for c in text if unicodedata.category(c) in ("Cf", "Co", "Cn")}:
        notes.append(f"contains invisible characters: {', '.join(sorted(hidden))}")
    return notes


def load_lock(path: Path) -> Lock:
    return Lock.model_validate_json(path.read_text(encoding="utf-8"))


def save_lock(path: Path, lock: Lock) -> None:
    data: dict[str, Any] = lock.model_dump(mode="json", by_alias=True, exclude_none=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=True) + "\n", encoding="utf-8", newline="\n")

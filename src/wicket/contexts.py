"""Where each conversation's labels live between calls.

MCP 2026-07-28 has no protocol sessions, so "the conversation" has to be defined here. Over stdio it
is the process. Over HTTP it is the authenticated principal, optionally split by an identifier the
host (never the model) sends in `_meta`. Labels on disk survive a restart; without that, crashing
the proxy would launder a tainted conversation.
"""

from __future__ import annotations

import json
import os
from collections import defaultdict
from dataclasses import asdict, fields, replace
from pathlib import Path

import anyio

from wicket.engine import ContextState


class ContextStore:
    def __init__(self, directory: Path | None = None) -> None:
        self._directory = directory
        self._states: dict[str, ContextState] = {}
        self._locks: defaultdict[str, anyio.Lock] = defaultdict(anyio.Lock)
        if directory:
            directory.mkdir(parents=True, exist_ok=True)

    def lock(self, key: str) -> anyio.Lock:
        """Held from a decision until it is recorded, so parallel calls cannot share one allowance."""
        return self._locks[key]

    def get(self, key: str) -> ContextState:
        if key not in self._states:
            self._states[key] = self._load(key)
        return self._states[key]

    def put(self, key: str, state: ContextState) -> None:
        if self._directory:
            data = {k: sorted(v) if isinstance(v, frozenset) else v for k, v in asdict(state).items()}
            target = self._directory / f"{key}.json"
            temporary = target.with_suffix(".tmp")
            temporary.write_text(json.dumps(data), encoding="utf-8")
            os.replace(temporary, target)
        self._states[key] = state

    def _load(self, key: str) -> ContextState:
        path = self._directory / f"{key}.json" if self._directory else None
        if path is None or not path.exists():
            return ContextState()
        data = json.loads(path.read_text(encoding="utf-8"))
        state = ContextState(**{f.name: data[f.name] for f in fields(ContextState)})
        return replace(
            state,
            writers=frozenset(state.writers),
            secrets=frozenset(state.secrets),
            seen=frozenset(state.seen),
            recent=(),
        )

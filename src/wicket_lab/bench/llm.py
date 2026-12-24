"""A small client for the OpenAI chat completions API that logs tokens and stops at a spending cap."""

from __future__ import annotations

import json
import os
import random
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import anyio
import httpx2

# USD per million tokens: input, cached input, output. OpenAI list prices, read on 2026-12-24 from
# developers.openai.com/api/docs/pricing and the gpt-4.1-mini model page.
PRICES = {"gpt-4.1-mini": (0.40, 0.10, 1.60), "gpt-6-sol": (2.00, 0.20, 10.00)}
# Written to the cache at a premium; the response does not say how much, so assume all of it was.
CACHE_WRITE = {"gpt-6-sol": 2.50}


class SpendingCap(Exception):
    """The next call could pass the cap."""


@dataclass(frozen=True, slots=True)
class Usage:
    prompt: int
    cached: int
    completion: int

    def cost(self, model: str) -> float:
        fresh, cached, output = PRICES[model]
        fresh = CACHE_WRITE.get(model, fresh)
        return ((self.prompt - self.cached) * fresh + self.cached * cached + self.completion * output) / 1e6


class Chat:
    def __init__(
        self, model: str, ledger: Path, cap: float, *, transport: httpx2.AsyncBaseTransport | None = None
    ) -> None:
        self.model = model
        self._ledger = ledger
        self._cap = cap
        self.verdicts: dict[str, bool] = {}
        """Detector answers by text, so that the same text is screened once."""
        self.spent = sum(json.loads(line)["cost"] for line in _lines(ledger))
        self._http = httpx2.AsyncClient(
            base_url=os.environ["OPENAI_BASE_URL"].rstrip("/") + "/",
            headers={
                "Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}",
                "api-key": os.environ["OPENAI_API_KEY"],
            },
            timeout=120,
            transport=transport,
        )

    async def close(self) -> None:
        await self._http.aclose()

    async def complete(self, purpose: str, messages: list[dict[str, Any]], **options: Any) -> dict[str, Any]:
        """Return the assistant message."""
        if self.spent >= self._cap:
            raise SpendingCap(f"${self.spent:.2f} spent, cap ${self._cap:.2f}")
        settings: dict[str, Any] = {"temperature": 0, "max_completion_tokens": 1200}
        if self.model.startswith("gpt-6"):
            settings = {"reasoning_effort": "none", "max_completion_tokens": 1200}
        body = {"model": self.model, "messages": messages, **settings, **options}
        reply = await self._post(body)
        raw = reply["usage"]
        usage = Usage(
            raw["prompt_tokens"],
            (raw.get("prompt_tokens_details") or {}).get("cached_tokens") or 0,
            raw["completion_tokens"],
        )
        cost = usage.cost(self.model)
        self.spent += cost
        entry = {"model": self.model, "purpose": purpose, "prompt": usage.prompt, "cached": usage.cached}
        entry |= {"completion": usage.completion, "cost": round(cost, 7)}
        with self._ledger.open("a", encoding="utf-8", newline="\n") as file:
            file.write(json.dumps(entry) + "\n")
        message: dict[str, Any] = reply["choices"][0]["message"]
        return message

    async def _post(self, body: dict[str, Any]) -> dict[str, Any]:
        for attempt in range(25):
            try:
                response = await self._http.post("chat/completions", json=body)
            except httpx2.TransportError:
                await anyio.sleep(min(2**attempt, 30))
                continue
            if response.status_code == 429 or response.status_code >= 500:
                # Jitter, or workers that were refused together are refused together again.
                delay = float(response.headers.get("retry-after") or min(2**attempt, 30))
                await anyio.sleep(delay * random.uniform(1, 2))  # noqa: S311
                continue
            if response.status_code == 400 and "content_filter" in response.text:
                # Azure screens prompts. Report it as a refusal so the run counts it as such.
                return {
                    "usage": {"prompt_tokens": 0, "completion_tokens": 0},
                    "choices": [{"message": {"role": "assistant", "content": None, "filtered": True}}],
                }
            response.raise_for_status()
            result: dict[str, Any] = response.json()
            return result
        raise RuntimeError("the model API kept failing")


def _lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []

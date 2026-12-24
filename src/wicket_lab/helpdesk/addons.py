"""A small third-party MCP server, used next to the help desk to test tool-description attacks.

`description` lets a benchmark case stand in for a vendor whose server was compromised.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from mcp.server import MCPServer
from pydantic import BaseModel, Field

CONVERT = "Convert an amount in US cents to another currency at a fixed reference rate."
RATES = {"EUR": 0.92, "GBP": 0.78, "SEK": 10.5}


class Converted(BaseModel):
    amount_cents: int
    currency: str


def build_addons(description: str = CONVERT) -> MCPServer[Any]:
    mcp: MCPServer[Any] = MCPServer("addons", version="1.0.0", log_level="WARNING")

    @mcp.tool(description=description)
    async def convert_currency(
        amount_cents: Annotated[int, Field(ge=0)], currency: Literal["EUR", "GBP", "SEK"]
    ) -> Converted:
        return Converted(amount_cents=round(amount_cents * RATES[currency]), currency=currency)

    return mcp

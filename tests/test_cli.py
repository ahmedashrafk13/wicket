"""The commands, run as a user or a desktop client would: as separate processes over stdio."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from mcp import Client, StdioServerParameters

from wicket.audit import verify

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def config(tmp_path: Path) -> Path:
    data = yaml.safe_load((ROOT / "wicket.yaml").read_text(encoding="utf-8"))
    for upstream in data["upstreams"].values():
        upstream["command"] = sys.executable
    data |= {"policy": str(ROOT / data["policy"]), "lock": "lock.json"}
    (tmp_path / "lock.json").write_bytes((ROOT / "policies/helpdesk.lock.json").read_bytes())
    path = tmp_path / "wicket.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def run(*args: str | Path) -> subprocess.CompletedProcess[str]:
    command = [sys.executable, "-m", "wicket", *map(str, args)]
    return subprocess.run(command, capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL)


@pytest.mark.anyio
async def test_the_example_client_config_works(config: Path) -> None:
    example = json.loads((ROOT / "examples/mcp-client.json").read_text(encoding="utf-8"))
    args = example["mcpServers"]["helpdesk"]["args"]
    assert args[:3] == ["-m", "wicket", "run"]
    server = StdioServerParameters(command=sys.executable, args=[*args[:-1], str(config)])
    async with Client(server) as client:
        assert len((await client.list_tools()).tools) == 17
        assert not (await client.call_tool("get_ticket", {"ticket_id": "T-101"})).is_error
    (log,) = (config.parent / "state/audit").glob("*.jsonl")
    head = verify(log)
    assert run("verify", log, "--expect", f"{head.seq}:{head.hash}").returncode == 0
    log.write_bytes(log.read_bytes().replace(b"T-101", b"T-102"))
    broken = run("verify", log)
    assert broken.returncode == 1 and "BROKEN" in broken.stdout


def test_check_passes_then_reports_a_definition_that_changed(config: Path) -> None:
    assert run("check", "--config", config).stdout.strip() == "ok"
    lock = config.parent / "lock.json"
    lock.write_text(lock.read_text(encoding="utf-8").replace("Convert an amount", "Convert a sum"), encoding="utf-8")
    changed = run("check", "--config", config)
    assert changed.returncode == 1 and "addons" in changed.stdout
    assert run("pin", "--yes", "--config", config).returncode == 0
    assert run("check", "--config", config).returncode == 0

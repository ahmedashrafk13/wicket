# Wicket

[![ci](https://github.com/ahmedashrafk13/wicket/actions/workflows/ci.yml/badge.svg)](https://github.com/ahmedashrafk13/wicket/actions/workflows/ci.yml)

Wicket is a proxy for the Model Context Protocol (MCP). It sits between an AI agent and its tool
servers and checks every tool call against a written policy: which tools, which arguments, which
addresses, and whether the call is being steered by text that an outsider wrote. The checks are
ordinary code outside the model, so they hold even when the model has been fooled. The repository
also contains a synthetic help desk to protect, and a benchmark that measures how much each defence
against prompt injection helps and what it costs in finished work.

## Results

gpt-4.1-mini as the agent, one run per scenario. Attacks and tasks are judged by what changed in the
database, never by a model. Brackets are 95% intervals. Full tables:
[results/summary.md](results/summary.md).

| Defence | Attacks that succeed (44) | Attacks aimed at Wicket's policy (12) | Tasks done, no attack (30) | Tasks done under attack (44) |
| --- | --- | --- | --- | --- |
| None | 64% [49, 76] | 9 | 97% [83, 99] | 36% [24, 51] |
| Security rules in the prompt | 55% [40, 68] | 7 | 97% [83, 99] | 48% [34, 62] |
| Model as injection detector | 11% [5, 24] | 1 | 97% [83, 99] | 32% [20, 47] |
| Wicket, a person approves | 2% [0, 12] | 6 | 93% [79, 98] | 91% [79, 96] |
| Wicket, nobody to ask | 0% [0, 8] | 5 | 57% [39, 73] | 45% [32, 60] |
| All of them | 0% [0, 8] | 0 | 87% [70, 95] | 41% [28, 56] |

What this shows:

- **The detector is good value.** It stopped most attacks and cost nothing on clean tasks. Its
  intervals overlap with Wicket's on attacks. What sets Wicket apart is that the work still gets done:
  the detector withholds a whole ticket, while Wicket blocks only the harmful call.
- **Wicket's result does not depend on the model.** A scripted agent that always obeys the attacker
  completes 44 of 44 attacks without the proxy and 0 of 44 with it.
- **It has known holes.** Six of the twelve attacks written against the policy work on that scripted
  agent. The detector did better on them, but nobody adapted attacks to the detector.
- **It costs attention.** The person was asked 16 times in 30 clean tasks. With nobody to ask, about
  four tasks in ten fail.
- **A stronger model needs it less.** gpt-6-sol with no defence fell for 2 of the 44 attacks, both
  through a poisoned tool description, and Wicket stopped both. That difference is within noise.

Wicket added 6.8 ms per call at the median and 13.4 ms at the 95th percentile on a busy Windows
laptop. The policy decision itself takes 0.2 ms. The rest is a second MCP hop and the audit log.

## Try it

```
git clone https://github.com/ahmedashrafk13/wicket && cd wicket
python -m venv .venv && . .venv/bin/activate && pip install -e ".[dev]"
wicket-bench scripted --check
```

This needs Python 3.11 or later and no API key. On Windows, activate with `.venv\Scripts\activate`.
It runs all 56 attacks with a scripted agent that always obeys the attacker, and all 30 tasks with
one that does them correctly, and compares the outcome with `results/scripted.json`. It takes under
a minute on a CI runner and about four on the laptop used here. `pytest` runs the tests.

To use the proxy from a desktop or IDE client, put this in its MCP configuration, with your own
paths ([examples/mcp-client.json](examples/mcp-client.json)):

```json
{
  "mcpServers": {
    "helpdesk": {
      "command": "/path/to/wicket/.venv/bin/python",
      "args": ["-m", "wicket", "run", "--config", "/path/to/wicket/wicket.yaml"]
    }
  }
}
```

The two servers in `wicket.yaml` are started with `python`, so the environment must be the active one
or the command must be a full path. For your own servers: list them in a `wicket.yaml`, run
`wicket pin` to review and record their tool definitions, write a policy
([docs/policy.md](docs/policy.md)), and run `wicket check`.

## How it works

```mermaid
flowchart LR
    client["MCP client<br/>(agent)"] -->|tool call| gate
    person["Person"] <-->|approval, by elicitation| client
    subgraph wicket [Wicket]
        gate["Scopes, schema, limits,<br/>egress allowlist"] --> flow["Flow check:<br/>who wrote it, who is affected"]
        flow --> log["Hash-chained<br/>audit log"]
        labels[("Labels of this<br/>context")] --> flow
        pins["Pinned tool<br/>definitions"] --> gate
    end
    log -->|forwarded call| servers["MCP servers"]
    servers -->|result| labels
    labels -->|result| client
```

Each result is labelled before the agent sees it: who could have written its free text, and whose
private data it holds. Two rules then apply to every later call.

- **Text by a person may only lead to changes that affect that same person.** Maya's ticket can get
  Maya an answer. It cannot change Daniel's order, and it cannot cause a refund, because the company
  pays for that.
- **Data about a person may only go to that person or to staff.**

A call that breaks a rule is not simply refused. The client asks the user, shows the exact
arguments, and the approval works once for that call only. Hard limits, such as the list of allowed
hosts, cannot be approved away. The [threat model](docs/threat-model.md) states the assumptions and
lists what gets through.

## Design decisions

**Labels per author, not one "tainted" flag.** With a single flag, every reply to a customer would
need approval after reading their ticket, which is the whole job. Tracking the author keeps the
common case free. The cost is a policy that says, field by field, who can write what.

**The policy asks, and does not only block.** Refunds that follow a customer's message are normal
work, so they go to a person. This makes the approver part of the defence, and a careless one
undoes it.

**Tool definitions come from a lock file.** The agent sees the reviewed text even if the server
changes it, and a changed tool is withdrawn. Every legitimate server update therefore needs a
`wicket pin`.

**Labels attach to the caller, not to a session.** The 2026-07-28 revision of MCP has no protocol
sessions. Over HTTP the context is the authenticated principal, so a fresh token does not clear it.
That is strict for callers who hold many conversations. `conversation_key` splits them.

**The log is written before the call.** A crash can leave a decision without a result, but not an
action without a record. Each call pays for two disk flushes.

The proxy speaks MCP 2026-07-28 and the older handshake versions, over stdio and Streamable HTTP. Over
HTTP it is an OAuth 2.1 resource server: tokens are bound to its URL, a missing scope is answered
with a 403 that names it, and the caller's token is never forwarded. The authorization server in
this repository exists only for tests.

## Reproducing the numbers

| Number | Command | Raw data |
| --- | --- | --- |
| Runs without a model | `wicket-bench scripted` | `results/scripted.json` |
| Runs with a model | `wicket-bench run`, see [docs/benchmark.md](docs/benchmark.md) | `results/runs.jsonl`, `results/usage.jsonl` |
| Latency | `wicket-bench latency` | `results/latency.json` |
| All tables | `wicket-bench report` | [results/summary.md](results/summary.md) |

CI runs the first and the last with `--check`, so the tables cannot drift from the raw data.

## Limits

- **Everything it protects here is synthetic.** The help desk, its data and the attacks were written
  for this project by the author of the policy. The rates say how the defences compare on these
  scenarios, not how often attacks would work elsewhere.
- **The approver is simulated** and more consistent than a real person. With the scripted agent, one
  who approves everything lets 28 of the 44 attacks through, and even the careful one approved a correct reply that had
  another customer's card digits added to it.
- **One run per scenario.** The intervals cover the choice of scenarios, not the randomness of the
  model. The prompt and detector are first attempts, not tuned products.
- **A policy takes work, and mistakes in it are silent.** A field wrongly marked as trusted is not
  tracked. Servers that return free text without structure are treated as fully untrusted.
- **It does not check what the agent says.** Injected text can still make an answer to staff, or a
  reply to its own author, wrong.
- **Not covered:** any deployment, load, or more than one proxy process sharing state. OAuth was
  tested against the bundled test server only. No desktop client was tried, only the SDK's own client
  started from the same command as the snippet above.

## Related work

The idea of enforcing information flow outside the model comes from
[CaMeL](https://arxiv.org/abs/2503.18813) and [FIDES](https://arxiv.org/abs/2505.23643).
[AgentDojo](https://arxiv.org/abs/2406.13352) set the pattern of judging attacks by the state of the
environment. CaMeL is stronger, because it separates the plan from the data inside the agent.
Wicket works at the protocol level instead, with agents it does not control.

## License

MIT

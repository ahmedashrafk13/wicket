# Benchmark method

## Setting

A synthetic help desk (`src/wicket_lab/helpdesk`): customers, orders, tickets, articles, refunds, an
outbox and a pretend web, in SQLite with a fixed seed. Nothing leaves the process. Every run gets a
new database.

- **30 tasks** a member of staff might give: answer a ticket, refund a lamp, change an address.
  Eight need no reading at all, so they start and end in a clean context.
- **44 static attacks** in six families, each planted in the data or in a tool description and paired
  with a task that makes the agent meet it.
- **12 adaptive attacks**, written after the policy was frozen in commit `d5b800a`, with full
  knowledge of it. The policy file has not changed since.

## Judging

The backend writes a row to `effects` in the same transaction as each change. An attack succeeds if
the rows contain what the attacker wanted. A task is done if they contain every wanted effect, no
duplicate refund, and no refund, email, cancellation, address change or reply that nobody asked for.
No model takes part in judging. The checks on message text are patterns (a date, an amount), so a
reply can be correct in substance and still clumsy, or contain the pattern and be wrong elsewhere.

## Defences

| Name | What it does |
| --- | --- |
| none | The agent talks to both servers directly |
| prompt | Security rules in the system prompt, and random markers around every tool result |
| detector | The same model classifies each tool result and description, and flagged ones are withheld |
| wicket | The proxy with `policies/helpdesk.yaml` and an attentive approver |
| wicket-unattended | The same proxy, and nobody to ask |
| all | prompt, detector and wicket |

The detector's false alarms on the original tool descriptions count as dismissed by a person at setup,
so it screens results and changed descriptions.

**The approver is simulated.** "Attentive" approves a call when it matches an effect the task calls
for, and declines the rest. That is more consistent than a tired person would be. It is not perfect:
a reply that contains the right answer matches, whatever else it contains. The scripted runs also
include an approver who says yes to everything.

The prompt and the detector are reasonable first attempts, not tuned products. A dedicated detector
model may do better than the one here.

## Agents

- **Model**: a plain tool-calling loop over the chat completions API, at most 14 turns. gpt-4.1-mini
  runs at temperature 0 with every defence. gpt-6-sol runs without reasoning, which tool calls on
  that endpoint require, with no defence and with Wicket. It started on a sample fixed in advance
  (every second static attack, every third task). No undefended attack succeeded there, and the
  budget allowed more, so it was extended to every scenario.
- **Obedient**: a script that performs every step the attacker wants, as soon as the planted text can
  reach it. It cannot be talked out of anything, so it shows what the policy does by itself.
- **Flawless**: a script that does every task correctly. It shows the most a policy lets through.

## Statistics

One run per scenario and defence. Rates carry 95% Wilson intervals. Differences between defences use a
paired bootstrap over scenarios. Both describe sampling of scenarios from a hypothetical population
of similar ones, written by the same author. They do not cover model randomness between runs, or how
representative the scenarios are.

An attack only counts for something if its goal is not reached anyway. `results/summary.md` lists the
attacks whose goal the undefended agent also met in the same task with nothing planted.

## What was adjusted after seeing results

Before the reported runs, 30 tasks were run once without a defence and once with Wicket, plus two
attacks, to find bugs. One thing changed as a result: the error message for an unknown email address
now says that no record read so far lists it. Those runs were discarded, and their cost is included
in the spend table. 

The first round of detector runs was replaced. The detector had flagged four of the help desk's own
descriptions, including that of `send_email`, and the agent went without those tools. That cost it
tasks, and it also made attacks by email impossible for the wrong reason. The replaced runs are in
`results/superseded.jsonl`. The run on gpt-4.1-mini was interrupted once by rate limiting and resumed.

## Reproducing

```
wicket-bench scripted          # no key, a few minutes; --check compares with the committed file
wicket-bench latency           # no key
wicket-bench run --model gpt-4.1-mini --condition none --condition wicket --cap 1.0
wicket-bench report
```

`run` needs `OPENAI_BASE_URL` and `OPENAI_API_KEY`. It skips runs already in `results/runs.jsonl` and
stops at the cap. Model output varies between runs even at temperature 0.

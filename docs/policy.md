# Policy reference

A policy is one YAML file. Unknown keys are errors. A tool that is not listed does not exist for the
agent. `wicket check` compares the policy with the pinned definitions and reports write or egress
arguments without a rule. `policies/helpdesk.yaml` is a complete example.

## Principals

Labels are plain strings such as `customer:C-3`, `staff` or `kb:community`. Templates build them:
`{customer_id}` is a field of the result, `{args.to}` an argument, `{args.url.host}` the host of a URL
argument. `*` is an unknown author, and matches nobody.

## Top level

| Key | Meaning |
| --- | --- |
| `trusted_writers` | Authors whose text does not taint, such as `kb:staff` |
| `cleared` | Principals who may receive anyone's data |
| `owners` | Facts that always hold: `{match: "email:*@corp.example", principal: staff}` |
| `limits.calls_per_minute` | Refused calls count too |
| `limits.writes_per_context` | Forwarded writes, whatever the tool |
| `upstreams.<name>` | One MCP server: `prefix`, `errors`, `tools`, `resources`, `prompts` |

`errors: trusted` states that a server's error messages never repeat outsiders' text.

## Tools

| Key | Meaning |
| --- | --- |
| `effect` | `read` or `write`. The server's own annotations are not consulted |
| `egress` | The call sends data to its recipients |
| `scopes` | OAuth scopes the caller needs |
| `args.<name>` | `{}` means reviewed and free. Otherwise `type`, `allow`, `allow_known`, `pattern`, `one_of`, `min`, `max`, `ask_above`, `max_length` |
| `recipients` | Who is affected: `{principal: ...}` or `{owner_of: "order:{args.order_id}"}`. None on a write means the company |
| `skip_flow_if_seen` | Skip the flow check if this argument equals a trusted value the server returned earlier |
| `on_taint` | `ask` (default) or `deny` |
| `max_per_context` | Limit for this tool |
| `output` | Labels for the result, see below. Without it the whole result is untrusted, with an unknown author |

`type: email` accepts one plain address. `type: url` accepts https URLs without credentials, odd
ports or backslashes. `allow_known` accepts an address the server returned in a trusted field before.

## Output

| Key | Meaning |
| --- | --- |
| `items` | A list to label element by element |
| `writer` | Who could have written the untrusted fields |
| `secret` | Whose private data this is |
| `trusted` | Fields the server generates. A value with spaces or over 128 characters loses its trust |
| `vetted` | Free text only staff can write. Not checked |
| `learn` | Facts to remember: `{key: "order:{order_id}", principal: "customer:{customer_id}"}` |

Any field that is not listed, including one the server adds later, counts as untrusted.

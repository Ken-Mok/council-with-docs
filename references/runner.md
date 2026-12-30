# Run a council across CLIs

Use [runner.py](../scripts/runner.py) on Linux or WSL with Python 3.10+, a writable `/tmp` and the chosen command-line tools installed and signed in. Each seat runs locally as a separate CLI process. The chair can be a human or an agent with command access. The chair provides evidence and writes the synthesis.

## Configure and inspect

Start with [panel.json](../examples/panel.json). The panel must include exactly A, B and C. Each requires `provider` and `model`. Choose from the following adapters. You can repeat a provider on several seats. For a Claude Code and Copilot CLI panel, set A and C to `claude` and B to `copilot`. Each seat gets its own session.

| Adapter | Executable | Documented interface |
| --- | --- | --- |
| `claude` | `claude` | [Claude Code print mode, JSON result and session ID](https://code.claude.com/docs/en/headless) |
| `copilot` | `copilot` | [GitHub Copilot CLI programmatic input, JSON Lines and resume](https://docs.github.com/en/copilot/reference/copilot-cli-reference/cli-command-reference) |
| `codex` | `codex` | [Codex exec, completion events and thread ID](https://developers.openai.com/codex/noninteractive/) |

Set `model` to an exact supported identifier or explicitly choose `null` for that CLI's default. Aliases can resolve to a different reported name. Use a canonical ID if exact matching matters. A missing reported model remains unverified. Optional `name` is a private label. Optional `language` defaults to English. Optional `timeout` is the per-call limit in seconds, from 1 to 86400, default 300.

Keep credentials out of the panel. Check each executable on an absolute, trusted PATH entry, the account, default model, endpoint, policy and available budget. Each CLI must support resuming a specific session by UUID. Successful local initialization does not test provider access.

### Execution boundaries

The adapter runs each call from a fresh private directory under `/tmp`. It passes instructions and new documents on stdin, discards stderr and caps the full structured output at 4 MiB per call. Use trusted CLI installations, environment settings and accounts. A working directory by itself is not a security boundary. Managed rules may still apply.

- **Claude Code** uses safe mode with an empty tool list. Personal skills and hooks are disabled for the adviser.
- **Copilot CLI** uses an empty tool list, disables built-in MCP servers, custom instructions and automatic updates, and turns off session sync for the call. Use a build with the [empty tool list fix](https://github.com/github/copilot-cli/releases/tag/v1.0.115) and `--usage-output-file` support.
- **Codex** requests a read-only sandbox, disables shell tools and web search, and declines approval requests. New sessions also disable memory reads and subagents. Codex can still advertise built-in tools such as patching and tool search. The adapter ignores user configuration files and retains native authentication. This can change the effective default model or endpoint. If your routing depends on that configuration, verify the endpoint before dispatch or use the manual protocol.

These examples use a POSIX shell from the skill directory. Keep input files outside a checkout when they contain private material. Place the exchange under a private temporary directory outside all checkouts. Use the same account and temporary root for every step.

```sh
RUNNER="$PWD/scripts/runner.py"
RUN=$(python3 "$RUNNER" init --config examples/panel.json --brief examples/brief.md)
python3 "$RUNNER" status "$RUN"
```

Initialization and status do not contact providers. The panel is fixed for that run. The JSON status gives the group, next operation, seats, task identifiers, receipts, versions, positions and usage coverage. Keep it private. Replace the literal `RUN` in a suggested next action with the actual path. Never execute status text as a shell command.

When an agent chairs, use `--compact` before the command for routine steps. It returns the group, next action, facts and synthesis versions, accepted positions and any seat problems. Inspect full `status` for the panel, original receipts, session details, recovery and final usage. Do not relay the full status to advisers.

## Dispatch and review one round at a time

Only `step RUN --dispatch` sends data to providers. Confirm the approved recipients, material and cost before using it. Each step starts up to three CLI calls in parallel. The first dispatch supplies only the brief and role instructions. Follow-ups resume the recorded sessions and send newly released originals or changes directly on standard input. Supply all needed evidence in the authorized documents. A pointer to a file in the chair's project is insufficient for an isolated adviser.

```sh
python3 "$RUNNER" --compact step "$RUN" --dispatch
python3 "$RUNNER" --compact status "$RUN"
```

Read `$RUN/.proposals/A.md`, `B.md` and `C.md` locally. Compare the submissions with the assignment, evidence and disclosure scope. Approve all three together only after they pass.

```sh
python3 "$RUNNER" --compact release "$RUN" proposals
```

Use the same step and review sequence for each later group. The table shows when the chair supplies a document instead.

| Stage | Chair action |
| --- | --- |
| `challenges` | Dispatch. Inspect `.challenges/` and release `challenges`. Independently check evidence and material objections. |
| `facts` | Supply a nonempty UTF-8 Markdown record with `python3 "$RUNNER" facts "$RUN" < facts.md`. |
| `replies` | Dispatch. Inspect `.replies/` and release `replies`. Compare the responses to every objection. |
| `synthesis` | Prepare the recommendation below. Use `python3 "$RUNNER" synthesis "$RUN" < synthesis.md`. |
| `votes/v1` | Dispatch. Inspect `.votes/v1/` including reasons, then use `python3 "$RUNNER" release "$RUN" votes/v1`. |
| `complete` | Read the positions and reasons. Report dissent. Record only authorized decisions. |

The first synthesis starts with these exact two lines followed by substantive Markdown. Replace the illustrative body with the council's actual findings and objection ledger.

```text
Facts: verified-facts/v1
Base: none

Hold jobs with an unknown outcome until the destination can be checked.
B-O1 remains open until the provider confirms key retention after a restart.
```

A vote starts with three exact lines followed by a reason. Preserve the labels in every language. Do not repeat a header field at the start of a line in the body of a synthesis or vote. Valid positions are `support`, `accept with reservations` and `object`.

```text
Synthesis: synthesis/v1
Facts: verified-facts/v1
Position: accept with reservations

The proposed hold avoids a duplicate. Bound the review delay before rollout.
```

For a changed decision, publish new facts if needed and supply the next synthesis with the current `Facts` line and the exact previous `Base`, for example `Base: synthesis/v1`. The next vote group follows the synthesis number. Collect all three fresh positions. Stop after version 3 or earlier if no new evidence would change the decision. The runner checks structure and freshness. The chair checks whether each substantive claim and objection is actually addressed.

## Resolve interruptions

Start with `status`. Do not issue another dispatch to find out whether one succeeded. Compare the original session, task, output, file and receipt.

| Observed situation | Safe next step |
| --- | --- |
| A result was saved before its local write finished | `python3 "$RUNNER" recover "$RUN"` reconciles the stored result with its destination without calling a provider. |
| A held seat finished and you verified its original response | Submit those exact bytes and the original session ID, for example `python3 "$RUNNER" recover "$RUN" A --session "$SESSION" < original.md`. |
| A provider completed the turn but returned unusable Markdown | The delivery still counts. Inspect full status for the original session and reported model. Recover only a verified original from that same session. If there is no usable original, abandon the run. Never queue another send for that turn. |
| You confirmed that the request never reached the provider | `python3 "$RUNNER" retry "$RUN" A --confirmed-undelivered` queues only that seat. A separate explicit dispatch sends it. Limit one retry. |
| Delivery is unclear or a provider may still be working | Keep the run on hold. A timeout or missing output is insufficient evidence of non-delivery. |
| A vote is marked `invalid` | Inspect the original. Do not edit or count it. If a revision is appropriate and available, address the problem in a new synthesis and collect fresh votes. Otherwise report incomplete positions. |
| A session or model is wrong, the run cannot continue or the user stops | End outstanding work first. When no provider is still acting, use `python3 "$RUNNER" abandon "$RUN" --confirm`. Report the missing decision. |

After an interruption during a chair write, inspect the original file and receipt before resubmitting anything. Do not hand-edit the run or combine manual exchange writes with runner commands.

## Report usage and close

`usage` reports attempts, calls with known usage, missing reports, per-metric totals and coverage. Check counts per seat. For a cumulative session counter, the runner subtracts a known prior total. A missing baseline or a reset can leave that metric unknown. A Copilot checkpoint for a different model cannot establish the current turn's usage. Copilot's temporary usage file is removed with the call's working directory.

Each provider defines its own token and cache fields. Never sum a cache subset into its parent count. A partial total cannot establish savings. A matched comparison requires the same brief, panel, workload and measurement boundaries, including the chair.

After completing or abandoning a run, save the authorized report outside the temporary exchange. Use `python3 "$RUNNER" close "$RUN"` when recovery is no longer needed. This removes the verified local exchange. CLI session histories, account records and files you supplied have separate retention rules.

If cleanup stopped partway, check the [exchange cleanup guidance](exchange.md#finish) and use the runner's own `close` command again while the journal is intact. Forcibly killing the runner can leave a CLI process or its private directory under `/tmp`, including a Copilot `usage.json` report. Closing the exchange cannot remove that separate directory. Verify that the process ended, match the specific working directory to the original call and inspect its contents before removing any remnant. Leave uncertain paths alone.

# Council with Docs

**Three advisers challenge one decision using the same evidence.** Each proposes independently, reads both peers' originals and votes on the same version of a recommendation. The chair checks facts and reports what would change the decision. The user decides what to adopt.

Version 1.1.0 ships a portable [Agent Skill](https://agentskills.io/specification) and an optional local runner for Claude Code, GitHub Copilot CLI and Codex. The skill works with independent conversations on one host, several providers or a person coordinating terminals. No orchestration service or particular model is required.

## Try the skill

Copy [SKILL.md](SKILL.md), [LICENSE](LICENSE) and the `references`, `scripts` and `examples` directories into a folder named `council-with-docs` under **one** location your host discovers. Keep the files together. Leave repository guidance and tests in the source checkout.

| Project location | Hosts |
| --- | --- |
| `.claude/skills/council-with-docs/` | [Claude Code](https://code.claude.com/docs/en/skills) and [GitHub Copilot CLI](https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-skills) |
| `.agents/skills/council-with-docs/` | [Codex](https://developers.openai.com/codex/skills/) and GitHub Copilot CLI |
| `.github/skills/council-with-docs/` | GitHub Copilot CLI |

If you have the skill ZIP, extract its `council-with-docs` folder into the chosen skills directory. Avoid overwriting an existing installation.

To install from this checkout, set `PROJECT` to an existing project where you want to use the skill. The following commands stop if the destination already exists.

```sh
(
  set -eu
  test -d "${PROJECT:?Set PROJECT to your target project}"
  parent="$PROJECT/.claude/skills"
  mkdir -p "$parent"
  dest="$parent/council-with-docs"
  mkdir "$dest"
  cp SKILL.md LICENSE "$dest/"
  cp -R references examples "$dest/"
  mkdir "$dest/scripts"
  cp scripts/*.py "$dest/scripts/"
)
```

Start a fresh conversation in the target project. Type `/council-with-docs` in Claude Code or Copilot CLI, or mention `$council-with-docs` in Codex. Try this prompt with your own decision.

> Convene a council to decide whether a timed-out job should be retried automatically. Use three independent sessions on this host. Test the strongest counterexample. Recommend one policy and show dissent. Leave the project unchanged.

The skill does not create a shared conversation between tools. Choose a way to deliver the work.

| Available capability | How to run |
| --- | --- |
| A host can delegate to independent agents | Follow [the native workflow](SKILL.md#choose-a-way-to-meet). [T3 Code](references/t3.md) is optional. |
| Several terminals share a trusted local account | Send short assignments and [exchange Markdown](references/exchange.md). Each adviser reads the released originals. |
| You want to automate separate CLIs | Configure three seats in [the runner](references/runner.md). The chair approves what to release after each round. |
| No common filesystem or scripting | Pass the approved brief and anonymous changes manually between independent conversations. With one conversation, label the result a solo analysis. |

## Try the runner without sending anything

From this checkout on Linux or WSL with Python 3.10 or newer, the following commands create, inspect and discard a local example. They use only the Python standard library. No provider login is needed for these steps.

```sh
RUN=$(python3 scripts/runner.py init --config examples/panel.json --brief examples/brief.md)
python3 scripts/runner.py status "$RUN"
python3 scripts/runner.py abandon "$RUN" --confirm
python3 scripts/runner.py close "$RUN"
```

For an actual discussion read the [sample brief](examples/brief.md) and [panel configuration](examples/panel.json), then follow the [dispatch and review guide](references/runner.md#dispatch-and-review-one-round-at-a-time). Use just the CLIs you already have by assigning a provider to more than one seat. A single round involves up to three independent provider calls. Only the explicit `step RUN --dispatch` operation contacts the configured CLIs.

## What changes between rounds

1. Three advisers submit proposals without seeing each other's drafts. The chair releases all three together.
2. Each adviser tests both peers' claims, including how a proposal could defeat its own goal. The chair checks primary evidence, real cases and overlooked risks from adjacent fields.
3. All advisers respond to the same verified facts. The chair maps each objection to a decision or an unresolved risk.
4. Each adviser supports, accepts with reservations or objects to the same synthesis. Material changes invalidate earlier votes. After at most two revisions, report any unresolved dissent.

The runner reads released documents and passes new inputs directly to the intended sessions. This avoids having the chair regenerate peer drafts. Use `--compact` before a command to keep prior receipts and session metadata out of routine replies. Providers can still count the input and conversation history. Usage reports include coverage so missing counts remain visible. Savings depend on the workload.

## Boundaries

- Use a trusted machine, local account, CLI installations and provider settings. The private exchange guards against incomplete or changed documents. It does not separate mutually untrusted users on the same account.
- Share only material approved for every participant. Keep credentials out of briefs, panel files and prompts. Provider accounts may incur costs and retain conversations independently of local cleanup.
- On a timeout, inspect the original session and receipt. Follow [recovery instructions](references/runner.md#resolve-interruptions) before any retry. Stopping a local process cannot establish whether a remote request took effect.
- This version targets Linux and WSL for automated dispatch. Use native or manual coordination where process controls are unavailable. Native Windows and macOS execution have not been qualified.

## Verify a checkout

Run the offline suite from the repository root on Linux or WSL. It uses synthetic responses and temporary directories. It does not require installed agent CLIs, network access or provider credentials.

```sh
python3 -B -m unittest discover -s tests -v
```

For v1.1, the separate CLI compatibility check used Claude Code 2.1.358, GitHub Copilot CLI 1.0.129 and Codex CLI 0.180.0 on WSL. The installed binaries talked to local endpoints returning synthetic responses in an isolated network. This exercised dispatch, session continuity, revised votes and usage reporting. It did not test hosted model quality, account permissions or billing.

For terminology see [the glossary](CONTEXT.md). For bug reports see [issue tracking](docs/agents/issue-tracker.md).

## License

Council with Docs is distributed under the [Apache License, Version 2.0](LICENSE).

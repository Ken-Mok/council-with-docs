# Council with Docs

The root [skill](SKILL.md) defines the discussion protocol. Keep it usable without a particular host, provider, account or installed helper. The optional Python tools run directly from the skill directory using the standard library. Keep host-specific instructions in the relevant [guide](references/runner.md).

## Working agreements

- Keep prompts, examples and documentation in English. Preserve the user's requested language in council responses.
- Keep advisers independent until the chair releases their round. Preserve original submissions, session identities and version-bound votes. Never retry an uncertain provider delivery automatically.
- For a behavior change, reproduce the failure first and cover the public command or skill workflow. Run `python3 -B -m unittest discover -s tests -v` and `git diff --check` before handoff. Check examples and local links after changing the skill layout.
- Use disposable inputs and offline fixtures by default. Actual provider calls, public uploads and changes to external systems require appropriate authorization. Keep private run data and local credentials out of the repository.

## Agent skills

### Issue tracker

Use GitHub Issues when the repository has a configured tracker. Until then, keep issue drafts locally. See [issue tracking](docs/agents/issue-tracker.md).

### Domain docs

Use one root [glossary](CONTEXT.md) for the whole project. See [domain documentation](docs/agents/domain.md) for accepted architectural decisions and terminology.

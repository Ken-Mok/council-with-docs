# Issue tracking

Use the project's GitHub Issues when a GitHub remote and tracker are configured. Verify the owner and repository from the checkout first. Before publishing anything, check authorization and remove personal paths, credentials, private prompts, provider transcripts and run identifiers.

When working locally without a tracker, keep private drafts under `.scratch/<feature>/issues/NN-short-title.md`. Record the expected result, the smallest reproduction, observed behavior, status and verification. Keep test inputs synthetic. Refer to a draft by its path until a public issue exists. Link the resulting issue instead of maintaining two histories.

For a CLI report include the operating system, Python version, executable versions and the affected stage. Distinguish a failed command from an uncertain delivery. A timeout alone cannot justify sending a provider request again.

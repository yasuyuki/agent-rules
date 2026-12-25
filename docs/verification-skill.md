# Verification skill acceptance

Use [verify-agent-rules](../skills/verify-agent-rules/SKILL.md) for a new
placement/composition/mirror run and its result interpretation. Use
[create-verification-skill](https://github.com/cursor/plugins/blob/f5bdd6826fd0a0d9cbc4347134c3a74a200b9d9d/pstack/skills/create-verification-skill/SKILL.md) only
when creating or revising a verifier. The canonical sources are this checkout's
skills; distributed copies need no vendor API or private environment binding.

For agent-environment's current Rulesync source composition, use
[verify-agent-environment](../skills/verify-agent-environment/SKILL.md) and its
[feature map](../skills/verify-agent-environment/features/README.md).
It drives installed `agent-rules apply/check` on copied synthetic inputs.
The same skill accepts agent-environment's
[Codex execution Stop hook](../skills/verify-agent-environment/features/execution-stop.md).
The placement skill exercises the historical `place.py` entry. The current
Rulesync route has its own composition proof.

Use fresh evidence for the selected revision and host. A placement or mirror
pass covers the paths exercised by the selected profile. Verify native
tool loading and live deployment separately under their own permissions.

Pinned references and pstack's retained MIT terms are documented in
[generator sources](https://github.com/cursor/plugins/blob/f5bdd6826fd0a0d9cbc4347134c3a74a200b9d9d/pstack/skills/create-verification-skill/references/sources.md).

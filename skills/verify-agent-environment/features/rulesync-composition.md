# Rulesync composition

The operator combines explicitly selected inputs and safely refreshes native
rules and skills. The inspected contract is agent-environment's
`examples/rulesync/README.md`, `placement.json`, and
`sources/rules/private-example.md`. Agent-rules' `docs/manual.md` and
`tests/test_rulesync_backend.py` define source selection and ownership behavior.

Use the [skill recipe](../SKILL.md). The helper copies the synthetic example,
uses its three declared targets, and adds a synthetic `environment-proof` skill.
Its public entry is the installed `agent-rules` executable with explicit config
and backend arguments. Every command runs in the owned copied project.

The [helper](../scripts/verify.py) defines the expected output and checks
initial placement, safe reapplication, source update, and collision refusal.
Read the feature and cleanup results separately. Doctor-only executes no feature.

The synthetic skill and unrelated files substitute private and project inputs.
No real policy data enters this proof. Native agent discovery, instruction
obedience, global scope, legacy declarations, deployment, Windows, remote hosts,
and runtime/lifecycle state are not-run.

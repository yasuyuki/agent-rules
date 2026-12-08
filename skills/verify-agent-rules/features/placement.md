# Placement

The default helper profile drives `bin/place.py apply` and `check` against a
new local project and synthetic declaration, rule, and skill inputs. It requires
Python 3.14, Git, and a readable checkout with `bin/place.py`, `placement.json`,
`rules/`, and `skills/`; it needs no agent installation or authentication.

The [verification helper](../scripts/verify.py) defines the synthetic inputs
and assertions for initial projection, update, and collision rejection. An
expected collision is successful evidence when it preserves the output tree.

The helper snapshots output and compares it itself, so public CLI success does
not substitute for persisted-content checks. Its fixture uses supported inputs
and public commands, never internal state setters. Scratch is owned by the run;
evidence survives cleanup.

This chooses the Codex file layout only to bound the fixture. It does not prove
native Codex loading, package CLI, other layouts or operating systems, remote
launch, or installed-agent behavior. Do not treat the collision refusal as a
product defect or run against real private catalogs.

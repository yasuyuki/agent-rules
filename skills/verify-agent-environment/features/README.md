# Agent-environment feature map

This map separates reproducible proofs from environment acceptance.
The [verification skill](../SKILL.md) runs the composition and Stop hook proofs.
Run records carry current results. A mapped entry alone has no pass status.

| User behavior | Entry point and prerequisite | Proof scope |
| --- | --- | --- |
| Compose private rule and selected skill sources without overwriting handwriting | Explicit `agent-rules apply/check --config … --rulesync …`, copied `examples/rulesync` | [Rulesync composition](rulesync-composition.md) |
| Keep Codex on unfinished authorized work, and leave blocked, cancelled or suspended work alone: initial ready, no-progress stop, blocked, authorized resume after blocked, cancel and suspend | `codex exec` with the registered `hooks/execution_stop.py`, a signed-in Codex and a published fixture contract. The rehearsal needs only the checkout. | [Execution Stop hook](execution-stop.md): rehearsal, and a draft live recipe |
| Maintain installed user and project rules and skills | Named `rulesync/<environment>` config and its owner README, reviewed fixed sources | [Other environment entry points](environment-entry-points.md), not-run |
| Start an agent with the selected runtime and lifecycle binding | Standard-name entry described by `runtimes/README.md`, actual host and authorized vendor | [Other environment entry points](environment-entry-points.md), not-run |
| Reflect merged declarations and the pstack bundle into every environment, building missing exports | `pstack/sync.py place` on the Windows controller with Python 3.14 and the routes in `pstack/environments.json` | [Other environment entry points](environment-entry-points.md), not-run |
| Select the native pstack workflow and role settings | Native agent invocation with the selected `pstack/<environment>` inputs | [Other environment entry points](environment-entry-points.md), not-run |
| Apply private push policy or bounded necessity review | Independent owning package and explicit private settings | [Other environment entry points](environment-entry-points.md), not-run |

The terminology is owned by agent-environment's `CONTEXT.md`. Project-specific
verification source is owned here in agent-rules. Generated native copies are
placement output.

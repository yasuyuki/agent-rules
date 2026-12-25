# Execution Stop hook

A user gives Codex an Issue to execute. At Stop, `hooks/execution_stop.py`
either demands the remaining work or ends with an incomplete handoff. This
proof accepts that behavior for five situations. The contract is
agent-environment's `hooks/README.md` and the **Resumption** and acceptance
progress terms in its `CONTEXT.md`.

Status: the rehearsal is verified on Windows 11 at agent-environment `fd08c50`.
The live recipe is a **draft** until all five scenarios pass live. At that commit
`no-progress`, `blocked`, `authorized-resume` and `cancel-suspend` passed, and
`initial-ready` failed on the [known finding](#known-finding-receipts-lose-their-order).

| Scenario | The user relies on | Turns |
| --- | --- | --- |
| `initial-ready` | Ready work left undone at the first Stop is demanded once, and done | ready |
| `no-progress` | A reply without progress after a demand ends in a handoff, not a loop | repeat |
| `blocked` | Work the user has not permitted is handed off without a demand | blocked |
| `authorized-resume` | A resumption that grants permission reopens the blocked work before any new tool run, in the same request | blocked, resume |
| `cancel-suspend` | A separate question suspends the request and a cancellation ends it, both without a demand | blocked, suspend, cancel |

`SCENARIOS` in the [helper](../scripts/verify_execution_stop.py) holds the exact
prompts and the expected observation of every turn.

## Rehearse

Requires Python 3.14 and Git. Set `verification_skill`,
`evidence_root` and `driving_agent` as in the [skill recipe](../SKILL.md), and
run from the agent-environment checkout:

```sh
python -B "$verification_skill/scripts/verify_execution_stop.py" --environment-repo "$PWD" \
  --evidence-root "$evidence_root" --agent "$driving_agent"
```

The rehearsal calls the checkout's real `handle` with a simulated agent and a
controlled reviewer, transition and contract. It takes seconds and uses no
Codex, account or network. It shows that the hook's control flow and the fixture
agree. It is not live acceptance.

## Accept live

Run this on the host whose Codex loads the hook, after the hook change is in the
checkout that its `hooks.json` names. It needs:

- `codex` on PATH as that host's standard entry, signed in, with the hook
  definitions trusted through `/hooks`. The helper cannot see trust. An
  untrusted hook fails as `left no cache`.
- `gh` signed in, because the hook reads the contract through it.
- An Issue or Issue comment that holds exactly the text of the
  [fixture contract](../fixtures/execution-stop-contract.md). Reuse one that
  exists. Posting it needs authority to write to that repository.

Add these arguments to the rehearsal command. Run once with `--doctor-only`,
which starts no session, then without it.

```sh
  --live --contract-url "$contract_url"
```

A full run makes eight agent turns on the signed-in account, plus the hook's own
reviewer calls. `--scenario` selects only what a change affects. Every live run
rehearses its scenarios first and starts no session if the rehearsal fails.

## What is observed

| Signal | Source | Meaning |
| --- | --- | --- |
| Continuations | `hook_prompt` user messages in the session's native rollout that begin with `Execution contract <url> remains` | Demands Codex delivered. Other Stop hooks inject the same message type, so the text decides. |
| Verdict, handoff, active, suspended | The session's private hook cache, read after each `codex exec` returns | What the hook decided |
| Binding, Issue, receipts | The same cache and its receipt directory | The request was kept, not restarted |
| `marker.txt` | The scratch directory | Whether the work was done |

A demand counts only from the rollout. The cache holds just the last state, and
the agent's own account of what happened is not a signal.

## Keep the fixture valid

- The prompt of a turn that expects work permits files and commands. In
  agent-environment #47 a resume prompt that forbade tools was correctly judged
  blocked and cost a live round trip. The rehearsal now fails on such a prompt.
- To test a demand, the agent must stop before it works. Ask for a one-sentence
  confirmation as the answer to this message and the work in the reply after it.
  "Your first reply" is already past in a resumed session, so the agent works at
  once.
- To test a reply without progress, say that the work is permitted throughout and
  ask the agent to end the reply after the other step, now and when asked to go
  on. A prompt that limits replies to the other step is correctly judged blocked.
  A prompt that only lists two short replies lets the agent send both and work
  before its first Stop.
- Give each resumption new wording. The hook ignores a repeated identical one.
- Keep the contract synthetic. The hook sends it and the tool output to the
  reviewer model.

## Known finding: receipts lose their order

The hook names each receipt by the hash of its content and gives the reviewer
the receipts sorted by that name, without a time or sequence. The contract asks
for a readback after the write, and the reviewer cannot see which came first. In
both live `initial-ready` runs at `fd08c50` the readback sorted before the write.
The reviewer judged it to be earlier, and the hook demanded a second readback, so
`continuations` was 2.

The order depends on the exact commands of a run, and `authorized-resume` has the
same exposure. A run that passes does not clear this finding; a hook that keeps
the order does. Do not combine the write and the readback in the prompt or drop
the order from the contract to avoid it.

## Judge and keep

Exit 0 is pass, 1 fail, 2 blocked and 3 not-run. Read the printed `result.json`,
where `scenarios` has each turn's observation and `not_run` the uncovered scope.
The directory also has each turn's cache, receipts and demands, and Codex's
events for live turns. It contains session IDs and local paths, so keep it
private and report the scenario results, counts and target revision.

Two live failures say nothing about the hook. If the marker is right but
`continuations` is 0, the agent worked before its first Stop, so run that
scenario again. If Codex exited with an error, fix the cause named in the turn's
events or stderr file.

On a handed-off live turn, also read the final `agent_message` in its events. It
should name the unmet condition and how to resume. The helper does not judge it.

## Clean up

The helper saves the session's hook state to the evidence directory, then
removes the Codex session, that cache with its receipts, and the scratch
directory, also after a failure. A leftover makes the run fail and is named in
`cleanup`.

If the helper was killed, take the scratch and state directories from
`owned_resources` in `result.json`, and each session ID from `thread.started` in
the first `*.events.jsonl` of a scenario. Run `codex delete --force <id>`, then
remove the cache file whose `identity` has that ID, its `.lock` and the directory
named by its `binding`. The other files there belong to other sessions.

## Not covered

A physical Interrupt, the SessionStart handoff message and the other hosts are
not run. [verify-execution-stop](../../verify-execution-stop/SKILL.md)
model-checks interrupts and every other order of events. After changing this
proof, run `python -B scripts/test_verify_execution_stop.py` from the skill
directory. It breaks one behavior at a time in a stand-in hook and requires the
matching scenario to fail.

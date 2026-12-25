# Persistent session ID

A user reserves a request, closes the terminal, and later wants to open the
conversation it created. `session_id` in the job's `result.json` is that link.

## Contract

- agent-at `README.md`, "Keep a reservation after closing the terminal": when
  `session_id` is present and what it means for each agent.
- agent-at `session.go`: Claude receives an ID chosen by agent-at; the Codex ID
  is read from the header of `stderr.log`.

## Operation and expectations

The [helper](../scripts/verify.py) uses only public commands:

1. `agent-at --persist --at TIME --agent AGENT --cd SCRATCH --prompt-file FILE`.
   The prompt holds a random code word. The job ends as `cli_success`, exit 0.
   Exactly one conversation in the CLI's own store holds the code word, and its
   ID equals `session_id`. The helper finds it by the word, not by the recorded
   ID, so a well-formed but wrong ID fails.
2. `agent-at --persist --at TIME --agent AGENT --cd SCRATCH --resume session_id`.
   The new `result.json` has the same `session_id`, the reply is the code word,
   and the same stored conversation has grown.
3. `agent-at --remove JOB_ID` for both jobs. Neither remains in `--list`, and no
   conversation with the code word remains.

The stores are `projects/*/ID.jsonl` under `CLAUDE_CONFIG_DIR` or `~/.claude`,
and `sessions/*/*/*/rollout-*-ID.jsonl` under `CODEX_HOME` or `~/.codex`.

## Limits

The omitted cases, namely wake, a CLI that could not start and a Codex run
without a header, are covered by agent-at's `session_test.go` and not here.

To challenge the check, pass agent-at v0.4.0 or earlier as `--app`. Its job succeeds
with exit 0 but records no `session_id`, so the run must fail and still clean up.

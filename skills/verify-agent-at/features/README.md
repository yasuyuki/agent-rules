# Verified feature scope

| Behavior | Entry point | Recipe |
| --- | --- | --- |
| A finished job names the conversation it created, and that ID resumes it | `agent-at --persist` through the OS scheduler, with a real Claude or Codex CLI | [Persistent session ID](persistent-session-id.md) |

Not run by this skill: foreground timers and dedicated consoles, `--wake`,
`--logon password`, prompts given as an argument, `--add-dir`, `--model`, and
execution across a restart, sign-out, sleep or screen lock. agent-at's
`docs/VERIFICATION.md` and CI record what was checked for those.

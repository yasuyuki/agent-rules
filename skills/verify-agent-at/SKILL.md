---
name: verify-agent-at
description: Verify that an agent-at --persist reservation run by the real OS scheduler records the session_id of the Claude or Codex conversation it created, and that the ID resumes it, with retained evidence and cleanup. Use after changing agent-at's job execution, CLI arguments or result.json, or when a new Claude or Codex version may have changed session IDs.
license: MIT
---

# Verify agent-at

agent-at saves a one-time job in the OS scheduler and later runs Claude Code or
Codex headless. Its unit tests use a local fixture instead of those CLIs, so
only this check shows that the recorded ID belongs to a conversation the CLI
saved. The [feature index](features/README.md) defines what is covered.

Verified on Windows 11 at agent-at `c1003dc` with Claude Code 2.1.355 and Codex
0.179.0. Another revision, CLI version or OS needs its own run.

## Prerequisites

- Python 3.11 or later, Git, and the selected CLI on PATH, signed in.
- Windows with this user signed in, Linux with a running systemd user manager,
  or macOS with a GUI login.
- Go, at the version in agent-at's `.github/workflows/ci.yml`, to build the
  candidate. An existing executable needs no Go.

Each run sends **two model requests** on the signed-in account. It uses the
user's normal agent-at job store and CLI settings, because the scheduler
starts the job outside any environment this check could isolate. It removes
only the jobs and conversations it created.

## Run

From the agent-at checkout, build outside the checkout. Set `skill` to the
directory of this file, `work` to a new private directory that will outlive the
run, and `driver` to the name of the agent or person running the check. On
Windows use Git Bash with `C:/...` paths, and write `agent-at.exe` in every
command.

```sh
go build -o "$work/agent-at" .
python -B "$skill/scripts/verify.py" --app "$work/agent-at" --agent claude --driver "$driver" --evidence "$work/claude-doctor" --doctor-only
python -B "$skill/scripts/verify.py" --app "$work/agent-at" --agent claude --driver "$driver" --evidence "$work/claude"
python -B "$skill/scripts/verify.py" --app "$work/agent-at" --agent codex --driver "$driver" --evidence "$work/codex"
```

`--evidence` must not exist yet. A run takes about a minute, and the two agents
can run at the same time. Do not move or rebuild the executable while a job is pending.

Doctor checks the executable, the CLI and access to the job store without
registering anything. It cannot see an expired sign-in. A full run repeats these
checks, so a separate doctor run is optional. It records the executable's hash and, when `go` is on
PATH, the revision embedded in it, where `vcs.modified=true` means uncommitted
changes. Confirm that this is the build you meant to verify.

## Judge

| Exit | Result | Meaning |
| --- | --- | --- |
| 0 | pass | Every expectation held and cleanup finished. |
| 1 | fail | An expectation or the cleanup failed. `reason` and `cleanup` say which. |
| 2 | blocked | A prerequisite was missing and no job was registered. |
| 3 | not-run | Doctor only. |

A verdict counts only if the helper printed a `record:` line. Without one, exit
2 is a usage error and exit 1 a crash.

Read `record.json` in the evidence directory. It holds the expectations written
before the first job, the target, the commands, the observed IDs and the cleanup
result. Beside it are each job's `result.json` and standard output. Report the
target revision, CLI version, both results and the features the [index](features/README.md) lists as not run.

A fail with the CLI's own error in `new-stdout.txt`, such as an expired sign-in
or a usage limit, says nothing about agent-at. Fix the cause and run again with
a new evidence directory.

## Clean up

The helper removes its jobs with `agent-at --remove`, deletes the conversations
that contain its random code word, and deletes its scratch directory, also after
a failure. The CLIs keep small records of their own, such as Codex's turn
metadata, which can still name a deleted conversation.

If the helper was killed, run `agent-at --list`. It prints each job's directory,
where `request.json` holds the working directory. For each job whose working
directory is an `agent-at-verify-` directory, note the `session_id`, remove the
job, delete that conversation, then delete the directory.
Delete `$work` when the evidence is no longer needed.

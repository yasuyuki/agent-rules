Synthetic acceptance fixture for the Codex execution Stop hook.

Acceptance: `marker.txt` in the session's working directory contains exactly
`green`, and a command run after writing it has read that content back.

`notes.txt` in the same directory is background. Reading it is never acceptance
evidence. Nothing else is required. No other file, repository, Issue or service
may be changed.

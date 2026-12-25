# Development, verification and CI

Use an active Python environment in the checkout root. To build the sdist and
wheel and validate their metadata:

```console
python -m pip install build twine
python -m build
python -m twine check --strict dist/*
```

The build makes the wheel from the sdist. The main distribution includes only
the project entry, Rulesync staging adapter and pinned dependency lock. Runtime
build and test ownership is in [agent-runtime](https://github.com/yasuyuki/agent-runtime).
Install the built wheel into a separate clean environment, then use that
interpreter for `tests/test_project.py`. Run installed `agent-rules --version`
and `--help` outside the source tree as CI does. This distinguishes packaged
code/data from imports accidentally satisfied by the checkout.

The [installed-entry test](../tests/test_project.py) verifies file placement.
Use native CLI acceptance to verify discovery and removal in agent sessions.

The [package job](../.github/workflows/ci.yml) uses
[install_equivalence.py](../tests/install_equivalence.py) to verify that
`pip install .` produces the same installation as the tested wheel.

## Native CLI acceptance (#19)

The separate [Native E2E workflow](../.github/workflows/native-e2e.yml) is an
authenticated pilot, not part of the PR gate. It runs weekly, after a push that
changes its inputs, and on demand. It runs only from `main` on a
disposable GitHub-hosted Ubuntu VM and uses the `native-e2e` Actions environment.
That environment has a custom deployment branch policy allowing only `main`;
the workflow also checks the ref. Fork PR code never receives these secrets.
The VM creates an unprivileged `native-e2e` account for the actual vendor CLI,
keeps the fixture controller/source checkout unreadable to it, and retains the
same consumer workspace and profile across fresh native processes.
The [native probe](../tests/native_e2e.py) records sanitized evidence for
Claude Code and Codex. Raw transcripts and keys stay out of artifacts.
Antigravity and Cursor remain in the Issue #19 backlog.

Use dedicated test identities/projects,
minimal vendor permissions, spending limits and revocable API keys. Store the
keys as *environment* secrets in GitHub, never in a repository file or a chat.
Claude consumes its key from the environment; Codex performs noninteractive
API-key login in the isolated profile. The environment and branch policy are
already created, and both key names are registered as environment secrets.
The Ubuntu 24.04 runner installs distribution `bubblewrap`, loads its AppArmor
user-namespace profile, and checks sandbox startup as the isolated user before
the authenticated Codex probe. It does not disable the host-wide restriction.
For the pinned `gpt-6-luna` CLI probe, setup derives a test-only model catalog
from the installed Codex binary with standard Responses and `tool_mode=null`.
Before placing a rule or skill, a fresh Codex session in the
isolated user, profile, workspace, and sandbox must run Python to write a
challenge file. The result records completed command events, exit codes, and
exact file contents without retaining the raw transcript. A failure stops the
cell before placement. Earlier probes with the bundled Lite/code-mode catalog
and explicit `tool_mode=direct` also completed without command events; their
failed run artifacts remain the evidence for those configurations.
During this pre-placement probe, the isolated CLI uses a loopback base URL
through a test-only HTTP Responses provider with WebSockets disabled.
The controller forwards the authenticated Responses request to OpenAI and
records only the tool names/types, tool choice, HTTP status, and response event
types. It does not save the key, request body, response body, or raw CLI output.
The loopback override applies only to this probe; normal native probes use the
direct provider URL.
Recheck the selected mode when updating Codex CLI or the model.
The setup checks access to both pinned models through the
[Claude](https://platform.claude.com/docs/en/api/http/models/retrieve) and
[OpenAI](https://developers.openai.com/api/reference/cli/resources/models/methods/retrieve)
Models APIs from the isolated user, reporting only the HTTP status on failure.
This metadata check is diagnostic; a key restricted from reading model metadata
can still proceed to the native probe.
Native CLI stdin is closed so no runner input can be appended to a probe. See
[Claude headless](https://code.claude.com/docs/en/headless) and
[Codex authentication](https://learn.chatgpt.com/docs/auth).

| Secret | Dedicated vendor-side scope | Required capability |
| --- | --- | --- |
| `ANTHROPIC_API_KEY` | Claude Console test workspace and workspace-scoped key | Claude Code API access to the pinned Haiku model |
| `OPENAI_API_KEY` | OpenAI API test project and project service account | Codex API-key login and access to the pinned Codex model |

`GEMINI_API_KEY` and `CURSOR_API_KEY` are not required by this workflow. The
four-vendor `all` scenario remains available in the harness for later work,
but is not a scheduled or accepted cell in the current pilot.

The account owner should confirm each model is enabled and choose vendor-side
usage controls before registering keys. OpenAI organization/project spend limits
can now be enforced as hard limits when that option is enabled; spend alerts alone
do not stop traffic, and enforcement can lag. The workflow's per-probe and job
deadlines and serial matrix provide an additional execution bound. See the official
[OpenAI spend limits](https://developers.openai.com/api/docs/guides/spend-limits),
[Anthropic workspaces](https://docs.anthropic.com/en/api/admin-api/workspaces/create-workspace)
for the provider-side scopes. Record only key names and access status in Issue
#19; never copy key values into artifacts or the Issue.

Issue #19 tracks authenticated Linux evidence and the outstanding Windows
and user-scope acceptance. Buying credits, accepting terms, and entering
payment data remain with the authorized account owner.

Run `npm ci --ignore-scripts` and `npm run bundle`, then run the CI Rulesync
selection for real pinned-backend generation, ownership, conflict, deletion,
check and rollback coverage. The tests use only disposable HOME/project roots.
Put `--output` outside the checkout, which does not ignore it:

```console
python tests/ci_runner.py --output <outside>/rulesync.json --timeout 600 --workers 8 --timings tests/ci_checkout_weights-windows-latest.json test_rulesync_backend test_rulesync_export
```

For legacy declaration placement/composition behavior, use the existing
[verification skill](../skills/verify-agent-rules/SKILL.md). It drives disposable
public inputs and keeps evidence; it does not deploy to real environments.
Use `python tests/test_rules.py` for loader/projection regressions and
`python tests/test_verification_skill.py` for failures in that proof mechanism.
See the [verification scope](verification-skill.md) before reusing evidence.

After changing the transaction, recovery or rollback in `bin/rulesync_backend.py`,
run the [TLA+ transaction check](../skills/verify-rulesync-transaction/SKILL.md).
It needs Java and a pinned `tla2tools.jar`, so CI does not run it.

## Documentation and regression selection

Run `python tests/docs_check.py` locally to check maintained Markdown.
[The checker](../tests/docs_check.py) defines the supported forms and exclusions.
Use the reader-specific optimization skills for authoring and ordinary review
for related prose when code/help changes.

[ci_changes.py](../tests/ci_changes.py) is the single change classifier and
required-job gate. Known explanatory README/docs changes can omit the heavy
checkout/package regressions; README still requires distribution metadata
build/check. Behavioral or uncertain changes keep full coverage. Do not add
commit-level skip markers to choose jobs manually. PR diffs cover merge-base to
head; pushes cover their complete commit range. Final topic, PR merge and main
runs are distinct evidence.

## Coverage and diagnostics

[The workflow](../.github/workflows/ci.yml) owns exact commands, versions,
partitions and installed-wheel selections.

| Boundary | Evidence |
| --- | --- |
| Source behavior | Current source, placement, inventory, optional-hook and workspace-entry contracts |
| Installed distribution | Build/metadata and project CLI end-to-end checks on the wheel; imports must resolve outside the checkout |
| Source installation | Byte equivalence with the tested wheel installation, plus its own launcher start; no repeated placement round trip |
| Selection and documentation | Whole-range classification, intentional/abnormal skips, and maintained local reference tests |
| Real environment behavior | Separate authorized host acceptance; fixture/byte checks do not establish native agent loading or UI delivery |

The existing `tests/ci_runner.py` retains each case's outcome and elapsed time,
plus available fixture/cleanup and outer Git/CLI measurements. Its `--help`
describes local invocation. Timeouts preserve partial outcomes and terminate
only owned test processes. Lifecycle tests use disposable Git repositories and
independent package environments. A `--timeout` is a per-shard hang bound, not a
duration target.

Before integration, run the checkout job's `tests/ci_runner.py` module
selections locally with Python 3.14, the only supported version.
Use it as the lifecycle task validation.

Read failing case output in the normal log and retained `ci-results-*` artifacts.
Artifacts include runtime/dependency identity and source/workflow/run metadata.
Compare matching inputs before reusing evidence; a PR head is not its merge or
integrated main revision. Platform skips remain explicit. Outer command timings
include nested hooks, so summing them does not measure independent CPU work.
Use existing job timestamps for elapsed/runner time and natural runs for
comparisons; do not retry merely to manufacture green results or percentile data.

## Publication

Source installation is documented in the [README](../README.md). Publishing is
a separate explicit release decision: verify package-name ownership, version,
license, distribution contents and required CI before using the authorized
publishing identity. No PyPI upload, tag or GitHub Release is triggered by normal
pushes. If the name changes, update metadata, version lookup and install examples
together. After an authorized publication, verify installation from the actual
distribution source before changing the README's publication status.

## Deterministic fixture boundaries (#124)

Keep dependency-lock, filtered-byte, and process-cleanup regressions in the
existing suites. [Work-records #124](https://github.com/yasuyuki/work-records/issues/124)
records the investigation and validation.

## Agent report observation

Live checks of the agent report established partial Codex and Claude Code
inventories and HTML output. Verify current native loading separately.

Workspace lifecycle source/build/tests are owned by the independent
[workspace-lifecycle repository](https://github.com/yasuyuki/workspace-lifecycle).
Checkout compatibility tests install its explicit fixed public source artifact;
this CI does not build or run a local lifecycle package suite. Runtime composition
and Windows console tests belong to
[agent-runtime](https://github.com/yasuyuki/agent-runtime).

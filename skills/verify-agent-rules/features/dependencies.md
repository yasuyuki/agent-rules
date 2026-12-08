# Composition

Select this profile with an explicit readable `agent-environment` Git checkout.
Doctor accepts only its
`examples/single-environment/rules/example-private.rule.md`, rejects linked
inputs, and records its revision, dirty state, and hash. The helper copies that
example into scratch; it never reads a live private catalog or changes an actual
environment checkout.

The [helper](../scripts/verify.py) checks composition and input preservation
in addition to the default placement profile.

Live bindings, controller dispatch, Windows, package CLI, remote placement, and
native agent loading remain `not-run`. It does not authorize deployment.

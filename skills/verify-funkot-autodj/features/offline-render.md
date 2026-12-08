# Offline playlist render

Verified on Linux with Codex against engine revision `5b00c2f`.
Execute the [skill recipe](../SKILL.md) with a new evidence directory for later runs.

## Behavior and entry point

A user supplies a playlist and receives a complete stereo WAV, one trial-listening
clip per transition, and reusable analysis-cache entries. `--transitions-only`
exports the same windows without the rest of the mix.

The helper invokes the actual `funkot-autodj -l --render` binary built from the
selected committed source. The [helper](../scripts/verify.py) builds the synthetic playlist, renders
both forms, compares the clip samples, and checks analysis identities. Use the
[skill recipe](../SKILL.md) to retain a fresh result.

## Contract sources

Resolve these paths from the selected Funkot repository root.

| Contract | Source |
| --- | --- |
| Offline WAV format, statistics, windows and transition-only semantics | `README.md`, `funkot-cli/src/main.rs` |
| End-to-end mix, clip format and duration assertions | `funkot-cli/tests/cli.rs`, `render_two_tracks_end_to_end` |
| Transition-only output is shorter | `funkot-cli/tests/cli.rs`, `render_transitions_only_is_shorter_than_full_mix` |
| Relative playlist paths and comments | `funkot-cli/src/playlist.rs`, `funkot-cli/tests/cli.rs` |
| Synthetic input recipes | `funkot-core/examples/gen_synth.rs` |
| Track identity and cache version | `funkot-core/src/cache.rs` |
| Analysis field meaning | `funkot-core/src/lib.rs`, `TrackAnalysis` |

## Limits

This is a file-render proof on synthetic Funkot-style music. Audio decoding,
analysis, stretching, and mixing execute in the real engine. Input music is
synthetic. No external audio-device boundary executes. The proof confirms the
window-export relationship without judging how its musical transition sounds.

Real music, listening, downbeat and four-bar alignment, live keys, integer WAV,
other codecs, manual-cache maintenance, labels, survey, C ABI, Windows, and
Android are not-run. A regenerated cache with plausible numbers does not prove
analysis accuracy or preservation of manual annotations.

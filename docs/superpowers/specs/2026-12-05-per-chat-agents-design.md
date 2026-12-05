
## Verification results (2026-12-06)

The eight "left to the builder" items were probed against the real adapter. Results and
their effect on the design are recorded in
`docs/superpowers/plans/2026-12-06-agents-phase2-claude.md` ("Verification results").
In short: subagents run in the background unless the adapter gets
`CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1` (now set, which matches agy's in-turn behaviour);
the model is a config option (`session/set_model` doesn't exist); close + resume picks
up turns taken elsewhere, as long as the bridge hasn't prompted its stale copy first; the
Remote Control URL survives a resume. Frames: `tests/fixtures/claude_acp_frames.json`.

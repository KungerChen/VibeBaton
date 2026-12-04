# Cross-review comparison

Recorded 2026-12-04.

## Method

`run_panel_phase` replays `sample_1` through `sample_3` from
`tests/fixtures/panel_cross_review/` with the fake HTTP dispatcher from
`tests/test_panel_cross_review_engine.py`. Both modes replay the same RFC,
first-round reports and synthesis response. The enabled runs also replay
one scripted challenge per sample. The budget sample cites its RFC's zero-limit clause.

A contradiction counts once when a validated challenge in `panel/trace.json`
matches the proposal ID and includes every evidence quote in an `expected.json`
entry. Each validated challenge with no match counts as a false positive.
Calls count dispatcher invocations. Tokens sum the fake prompt and completion
counts across all calls, including synthesis.

| Sample | Mode | Calls | Detected | False positives | Tokens |
| --- | --- | ---: | ---: | ---: | ---: |
| sample_1 | off | 3 | 0 | 0 | 45 |
| sample_1 | on | 5 | 1 | 0 | 75 |
| sample_2 | off | 3 | 0 | 0 | 45 |
| sample_2 | on | 5 | 1 | 0 | 75 |
| sample_3 | off | 3 | 0 | 0 | 45 |
| sample_3 | on | 5 | 1 | 0 | 75 |

## Reading

With cross-review off, the replay surfaced 0 of 3 planted contradictions and 0 false positives across 9 calls and 135 tokens. With cross-review on, the replay surfaced 3 of 3 planted contradictions and 0 false positives across 15 calls and 225 tokens.

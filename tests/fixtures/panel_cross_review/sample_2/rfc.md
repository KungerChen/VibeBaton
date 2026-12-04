# Queued draft exports

## Goals

Let a worker retry a draft export after an interrupted attempt.

## Constraints

Record a terminal outcome for each draft ID.

## Non-Goals

Parallel export of the same draft.

## Architecture & Deliverables

Store draft exports in a persistent queue with a retry operation.

## Verification & Acceptance Criteria

Interrupt an export, retry it, and verify that it reaches its terminal state.

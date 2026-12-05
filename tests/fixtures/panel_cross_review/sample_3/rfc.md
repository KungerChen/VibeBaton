# Invocation budget settings

## Goals

Let a project owner cap panel invocations.

## Constraints

A zero invocation maximum disables the limit.

## Non-Goals

Changing model-minute or reported-cost limits.

## Architecture & Deliverables

Apply the invocation maximum from `LimitSettings` before dispatch.

## Verification & Acceptance Criteria

Verify that the first invocation proceeds with a zero maximum and that a positive maximum caps dispatches.

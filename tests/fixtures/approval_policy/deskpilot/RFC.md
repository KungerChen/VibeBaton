# DeskPilot workbook assertions

## Goals

Cover the workbook calculation mode in the OOXML test cases and enforce it in the shared adapter.

## Constraints

M1-T05 owns only the workbook case JSON. The adapter already checks worksheet names.

## Verification & Acceptance Criteria

1. The workbook case JSON parses and declares the expected calculation mode.
2. The adapter rejects a workbook whose calculation mode differs from the case expectation.

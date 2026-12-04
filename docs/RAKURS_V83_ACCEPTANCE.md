# RAKURS V83 — defect repair only
Owner correction: preserve the deployed V82 interface; do not redesign or reorganize it.
Baseline: a88e3bae86cd04625083a98daae01f9aa17efdf3.
PR #73 is retained, but earlier workspace redesign, CSS redesign, overview personalization relocation and animation changes are reverted. Their history is retained, not deployed.

## Scope and acceptance
- Preserve V82 route URLs, navigation, tabs, block order, equipment graphics, energy-flow animation and both themes.
- Repair only evidenced defects (oversized action buttons, duplicate or misleading data, chart bugs, overflow, performance, stability). No speculative UI restructuring.
- PV2 physical tilt 95°, azimuth 130°; PV1 unchanged. Local profile publication and seasonal recalculation after accepted deployment; no silent Open-Meteo 90° substitution.
- Use existing read-only constraints; no Modbus commands, database writes, or claims of physical verification from fixtures.
- Compare actual V82 and V83 screenshots with identical routes and panes in both themes, desktop and mobile. Changes must be restricted to the corrected defects.
- Retain existing functional, security, performance and responsive acceptance. Recheck outstanding defects individually; extended stability and live acceptance are separate.
- Do not merge or deploy until acceptance.

## Current corrective commit (pending CI)
- Restored V82 route modules, overview SVG/animation and composition, core application and test contracts; retained only PV2 geometry support, targeted action-button width correction, solar backend tests and matched comparison tooling. 
- V82 is still deployed; no installed profile changed. Remaining data-quality and chart defects need evidence and targeted fixes; no assertion that all are resolved.

## Targeted correction 2 (pending CI)
- Previous CI: security contracts and SQL benchmark PASS; functional/browser/performance jobs blocked by an indentation error in the newly added test. Fixed test placement and restored the existing mobile menu test. No layout or CSS changes in this increment.
- BMS: missing/invalid timestamps no longer count as a synchronized cell frame or valid min/max voltage spread. Raw values remain visible; invalid-time cell charts are excluded. Existing positive test retained; added negative browser fixture. Screenshot comparison uses established V82 route selectors and requires identical tab labels and route/pane keys.

## Targeted correction 3 (pending CI)
- Previous correction: five workflows PASS; 92 matched screenshot pairs generated, identical route/pane labels, 300-case responsive matrix and BMS undated fixture PASS. Screenshot archive https://github.com/Ivital/ha-solarman/actions/runs/47323136044/artifacts/15837010575 . Actual images not yet manually reviewed. Short soak 12 cycles / 7.11 seconds, DOM 778→778, listeners 31→31, documents 20→20; not a long soak.
- Fixed historical solar calendar DC capacity source: confirmed physical PV profile instead of the external forecast configuration. No guessed capacity or fallback to estimates; historical energy unaffected. Missing/invalid daily kWh no longer becomes zero; failed month load clears stale capacity. Tests cover API without forecast and missing vs actual zero energy. No CSS, route or structural UI change.

## Targeted correction 4 (pending CI)
- Correction 3: all five workflows PASS, calendar missing-vs-zero test and 300-case responsive matrix PASS, 92 screenshot pairs generated (https://github.com/Ivital/ha-solarman/actions/runs/47324463300/artifacts/15837342592). Manual image inspection remains outstanding.
- Hourly energy: reject negative/nonfinite cumulative readings before computing differences and matched previous-day totals; preserve legitimate zero. Frontend verifies numeric value and nonempty valid interval before using counter data, retains reset/invalid status for combined PV, and excludes unequal windows from residual. Regression tests cover negative inputs, real zero, reset, partial and malformed values. No change to CSS, chart layout, routes or hardware configuration.

## Targeted correction 5 (pending CI)
- Correction 4: five workflows PASS.
- Archive: invalid timestamps excluded from selectable frames, finite decimal validation shared by display and SVG/modern chart input, valid zero and exact decimal strings retained. CSV rejects malformed timestamps (existing fail-closed contract) and quotes spreadsheet formulas even with leading whitespace, preserving signed scientific notation. Added browser regression scenario for invalid timestamps, blank and malformed values, real zero and CSV. Existing archive structure and all CSS unchanged. New CI and manual screenshot review pending.

## Targeted correction 6 (pending CI)
- Correction 5: visual (including archive/CSV regression), performance and security workflows PASS; stage-1 blocked by MySQL Docker socket ERROR 2002 during setup, after an authenticated socket probe. The temporary initialization daemon can satisfy that probe before shutdown. Readiness now requires authenticated TCP on the final daemon's isolated loopback plus socket verification. No ports exposed and no production database access. Root cause is consistent with logs, not independently reproduced.
- Shared chart and overview model numeric parsers reject whitespace-only strings, booleans, arrays, objects, hexadecimal and nonfinite values; real zero, signed decimals and scientific notation remain valid. Regression tests cover chart points, energy reading, telemetry and battery estimates. CSS, layout, navigation and animation code unchanged. New CI pending.

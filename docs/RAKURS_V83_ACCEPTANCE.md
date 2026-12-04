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

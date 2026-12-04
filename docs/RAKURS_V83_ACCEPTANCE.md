# RAKURS V83 — acceptance contract (not a completed release)
Baseline production: V82, a88e3bae86cd04625083a98daae01f9aa17efdf3. Source screenshots 071–089, 2026-12-04.
One comprehensive PR #73; do not deploy incremental cosmetic commits. All existing routes, controls, exports, source labels, exact timestamps and read-only topology retained.

## Acceptance matrix
- [ ] Inventory seven CSS source layers; remove contradictory declarations and consolidate button, input, panel, table, spacing and theme tokens rather than accumulating overrides.
- [ ] Unified chart toolbar: one native zoom/reset, distinct archive selection where needed; linked cursor, legend, export, fullscreen and SVG fallback tested.
- [ ] Overview: two Deye, shared load/grid/battery, compact first viewport, no legacy flash, configurable detail.
- [ ] Parallel: separate operational overview, comparisons, balance, MPPT/anomalies and technical detail; no duplicate shared counter aggregation.
- [ ] PV: overview, weather, resource, optimization, MPPT; compact useful summaries and explicit source/coverage, no unverified capacity defaults.
- [ ] Battery: overview, energy, BMS, planning, parameters; generated provenance and physical module distinction; no fabricated readings.
- [ ] Grid/load/inverter: short overview, energy where relevant, separate technical history/catalog, no new route URLs.
- [ ] Trends/history/archive/events: coherent filters, compact controls, no duplicate chart data, meaningful empty states; preserve navigation and exports.
- [ ] Modbus/registers/settings/system: consistent bounded tables and engineering diagnostics, no write commands or topology changes.
- [ ] Compare V82 and V83 actual rendered screenshots for every route and subtab, both themes, desktop and mobile; report defects and fix before merge.
- [ ] Retain 300-case responsive audit and extend to every subtab; measure actual action size, document overflow, contrast/visibility and focus; retain functional, security, performance checks.
- [ ] Sustained browser test beyond 12 cycles; report elapsed time and post-GC counters honestly. Physical Deye commissioning is a separate gate.
- [ ] No production merge/deploy until full visual and technical acceptance.
## Design references
- https://grafana.com/docs/grafana/latest/visualizations/dashboards/build-dashboards/best-practices/ — focused overview and drill-down, consistent reusable dashboards.
- https://www.home-assistant.io/dashboards/energy/ — shared dates and separate energy/instantaneous power cards.
- https://www.victronenergy.com/media/pg/VRM_Portal_manual/en/advanced-dashboard---analyse-the-data-of-an-installation.html — overview vs advanced diagnosis, interactive legends, consistent period and zoom.
## Implemented in current increment, not accepted yet
- Grid/load/inverter use the existing equipment workspace component with separate visible overview/energy/technical panes.
- Modern comparison charts use native ECharts zoom toolbar, not a separate chart reconstruction loop; archive window controls for single-series history retained.
- Functional browser tests extended for new panes and screenshots. Remaining route composition, CSS inventory and baseline comparison are open.

## Increment 2 (pending CI)
- Shared sectionWorkspace component extracted into core; equipment and parallel routes use the same keyboard-operable navigation.
- Parallel overview, comparison, energy balance and MPPT/anomaly diagnostics separated without changing data sources or URLs.
- CSS coverage now exercises newly separated equipment and parallel panes instead of waiting for a hidden catalog.
- Previous CI: functional Chromium and 300 geometry cases PASS; CSS coverage FAIL due to outdated route target. This increment corrects that test and keeps the acceptance checklist open.

## Increment 3 (pending CI)
- Increment 2: all five PR checks PASS, including Chromium, 300 default-route geometries, and CSS coverage.
- Graphs route separated into power/SOC, comparison, energy balance, and counter report; selected pane preserved during range refresh, independent requests retained, chart mount deferred while hidden.
- Browser functional and CSS coverage checks follow the actual pane navigation; independent slow-counter regression remains mandatory.

## Increment 4 (pending CI)
- Seven-layer CSS inventory (Unicode character count / !important occurrences): style 7882/0; clarity 14378/6; events 1735/0; parallel 9179/2; color 31550/19; mobile-nav 6356/6; v7 109618/68. Bundle 181039 characters and 101 !important before refactor. Counts are static inventory, not a dead-rule proof.
- Workspace tabs now have one base definition; removed conflicting mobile flex-basis !important and superseded chart target sizing; consolidated chart-window and interactive container rules. Remaining panels, inputs, tables and action selectors still require review.
- Corrected old Node hierarchy assertion to require the four actual trend panes and exclusive activation, not flat legacy DOM. Prior Chromium PASS; stage-1 FAIL on outdated V75 hierarchy.
- Geometry audit now retains 300 default cases and adds 380 non-default pane cases (19 x 10 viewports x 2 themes); separate report and representative screenshots. Pending execution; no claim of PASS.

## Increment 5 (pending CI)
- Increment 4: all five checks PASS. Chromium confirms 300 default plus 380 subtab geometry scenarios; CSS coverage reports 1255 used ranges. Previous short soak: 12 cycles / 7.24 seconds; heap median 5647524 to 6018816 bytes, nodes 776 to 776, listeners 31 to 31, documents 20 to 20.
- Consolidated catalog rows, measurement typography, forms, table cells and analytics panels into shared density and radius tokens in their existing definitions. Removed superseded catalog padding rules; constrained 3-column period form to datetime forms rather than all settings forms.
- Lifecycle soak now rotates through all seven tabbed workspaces and returns to the quiescent system route; retains read-only request and renderer lifecycle checks. New execution still pending; separate two-hour acceptance required for final candidate.

## Increment 6 (pending CI)
- Increment 5: all five checks PASS; 680 geometry cases, 1253 CSS ranges, rotating-workspace soak 12 cycles in 11.19 seconds; heap median 6162392 to 6865796 bytes, nodes 776 to 777, listeners 31 to 31, documents 20 to 20.
- POA configuration groups per-array geometry/DC/PR and thermal/AC parameters, with shared albedo and collapsible shading/horizon/methodology. Existing inputs, validation, calculations and exports retained. Repeated optimizer result headings removed; baseline and best-angle metadata remain available in candidate disclosures. Functional checks cover initial collapsed state and the same request parameters.
- Final visual comparison, extended stability and remaining engineering layout review still open.

## Increment 7 (pending CI)
- Increment 6: five PR checks PASS.
- Owner correction: PV2 tilt 95 degrees, not 85; retain azimuth 130. Historical POA/profile validators support 0–180 degrees. The 19 adjustable candidates stay 0–90 degrees; the physical baseline is calculated separately annually and monthly. Seasonal read-only audit uses fixed 95 degrees. V78 system results at 85 degrees must be recalculated on actual archives. No installed profile modified; publish corrected root-owned profile only after accepted deployment. Estimated capacities remain separate.
- Open-Meteo GTI documented 0–90 degrees; fail closed and expose provider restriction rather than clamp or invent forecasts. MET weather remains separate. Backend tests pending.

- Frontend: scenario tilt field and SVG accept 0–180 degrees; provider limitation displayed without silently substituting geometry. Added browser test at 95° / 130°. Generic unconfigured defaults remain generic; existing installed profile must be updated through administrator publication after release. Pending CI.

## Increment 8 (pending CI)
- Increment 7: five PR checks PASS, including over-vertical PV2 scenario and profile tests. Production geometry remains unchanged until administrator publication after deployment.
- System route split into operational state, MySQL inventory and physical acceptance evidence. Removed duplicate polling indicator; retained static server label explicitly marked as configured in application, not a detected address. Database table region keyboard accessible; no new URLs or writes.
- Geometry matrix now 300 default and 420 subtab cases (720 total); CSS coverage and lifecycle soak include the eighth workspace. Browser and Node assertions adapted, including candidate-review evidence path. Pending CI.

## Increment 9 (pending CI)
- Increment 8: Chromium, functional and two security checks PASS; frontend performance profile FAIL waiting for hidden legacy .kv. Updated readiness to measure the visible operational overview while retaining compatibility with older releases. No performance PASS until rerun.
- Added exact V82 vs V83 matched screenshot workflow: 15 default routes and 21 additional V83 panes, both themes and 390/1440 viewports; full-page images, viewport pairs, height metrics, explicit label for new panes compared with old default. Evidence generation is not manual design acceptance. Remaining expanded disclosures, final two-hour soak, visual review and deployment remain open.

## Increment 10 (pending CI)
- Increment 9: performance, functional, security and normal Chromium acceptance PASS; paired evidence failed on hidden first desktop SVG in mobile overview. Comparator now waits for actual rendered chart and a visible PV node, visible route target and technical pane catalog; logs exact case.
- Overview personalization moved out of chart card to a separate full-width disclosure, grouped into chart/playback and KPI controls. Existing preferences, order, reset, mobile KPI option and refresh guard retained. Playback actions use content width and shared desktop/touch heights. No change to physical topology, energy calculations or flow animation semantics.
- Paired evidence and full visual review remain open; no claim of visual acceptance. Two-hour stability remains open.

## Increment 11 (pending CI)
- Increment 10: four workflow checks and normal Chromium visual acceptance PASS; matched comparison FAIL from test init script touching localStorage on about:blank. Init restricted to local fixture origin; application errors still fail.
- Diagram distinguishes valid zero power from unconfirmed direction (dashed static wire), without changing topology or underlying sign/quality rules. Active impulses fade near branch ends, omitting redundant animated aura path and duplicate head shadow. Static chevrons remain; motion preference and reduced-motion checks retained. Added visual tests for states and particles. No actual screenshot review or deployment claimed.

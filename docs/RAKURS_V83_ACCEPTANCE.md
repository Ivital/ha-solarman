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

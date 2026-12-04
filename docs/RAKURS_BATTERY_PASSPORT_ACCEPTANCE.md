# Battery passport — photo inventory, 2026-12-04

V83 baseline: de0cdbf1b1bfff0c4f773822e8797c2c351baf4d.
Owner photographs: six visible Deye SE-G5.1 Pro-B modules. Manufacturer source:
https://deyeess.com/product/se-g5-1-pro-b/ (LiFePO4, 51.2 V, 100 Ah,
5.12 kWh nominal per module; recommended DoD 90%). Nominal sum 30.72 kWh,
600 Ah if parallel; theoretical 90% nominal window 27.648 kWh. This is not
a capacity test. Do not apply DoD a second time when a separate SOC reserve
is already specified. No inferred current limits, no BMS module mapping.

The photo-derived example is **not installed automatically**. After accepted
release, publish explicitly as root using the installed module:
```bash
sudo env PYTHONPATH=/opt/rakurs /var/lib/rakurs/.venv/bin/python -B -m standalone.battery_profile --apply < deploy/rakurs/standalone/battery-profile.site-example.json
sudo -u rakurs env PYTHONPATH=/opt/rakurs /var/lib/rakurs/.venv/bin/python -B -m standalone.battery_profile --show
```
Existing config is root-managed, mode 0640, atomic replacement; inspect and
back up an existing profile before changing it. No automatic publication on
any other installation. Authenticated GET /api/v1/battery/profile exposes
sanitized metadata separately from telemetry.

Existing battery planning, estimate and turnover forms allow an explicit
nominal-capacity selection, without automatically overriding an existing
operator entry or setting SOC reserve. Historical periods do not have a
verified installed capacity; operator must select an applicable scenario.
BMS shows observed inventory count separately from archived module count,
without filtering, inventing or renumbering records. Operational current
limits remain from verified live BMS/inverter/cabling, not nameplate sums.

No CSS, navigation, layout system, MySQL schema/data, Modbus writes, inverter
configuration or generated-history rebuild. The old 40 kWh synthetic archive
remains a historical model, not measured battery capacity. CI includes
profile validation, real browser regression and a two-hour isolated soak;
the latter is executed on GitHub runners, not production.
Physical verification still needed: actual capacity/SOH, wiring, connected
BMS module count and identity, allowable currents, live telemetry.

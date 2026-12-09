# V152: PV topology versus geometric planes

The administrator may explicitly publish /etc/rakurs/pv-topology.json (root:rakurs, 0640) using the existing secure atomic profile writer. The checked-in pv_topology.example.json represents the owner-reported four-string installation. String counts are reported by the installer; plane assignment is provisional from V151.1 (11 hours, 6–7 Dec 2026), not independent physical confirmation.

- Physical inverter 1: 8 + 8 panels, 10.56 kWp; inverter 2: 10 + 10 on MPPT 1, 13.20 kWp. MPPT 2 inactive.
- Geometry plane 1: 28 panels, 18.48 kWp; plane 2: 8 panels, 5.28 kWp. Plane IDs are NOT inverter slot IDs.
- The existing read-only PV profile API exposes optional topology and geometry_scenario separately. The latter supplies explicit scenario inputs to the existing resource model with the correct module coefficient. It does not silently override legacy scenario or physical profile, and reports legacy_scenario_conflict when capacities differ.
- Live forecast, browser controls, historical calculations and equipment configuration are unchanged. A later integration must explicitly use the geometric model and group predictions by tracker/inverter, and never silently assign a provisional orientation to measured inverter signals.

Validation: python -m standalone.pv_profile --topology-check < pv_topology.example.json
Publication is separate and requires explicit administrator action with --topology-apply. No MySQL writes or Modbus commands.

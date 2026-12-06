# V97.16.3 — register coverage and current evidence

Evidence: V97.16.1 coverage audit and V97.16.2a candidates audit, 2026-12-06.
The latter uses a read-only MySQL snapshot, UTC 20:58:58.757536–21:28:58.757536.
44 distinct original frames were independently checked against raw words and wire bytes.
The decoder runtime copies of verified_decode.py and modbus_wire.py matched the GitHub revision.
The older web copy is not the decoder runtime. No decoder replacement is authorized.

## Disposition of the 61 unbound basic field/device pairs

| Catalog keys | Devices | Count | Decision |
|---|---|---:|---|
| p3_0014 | 1, 2 | 2 | Register 61 always FFFF in the observed window; no time measurement approved |
| p3_0016, p3_0147 | 1, 2 | 4 | Unnamed switches 80/551 return 1; semantic identity unknown |
| p3_0030 | 1, 2 | 2 | Register 129 overlaps p3_0047 (battery generator charging); do not create a competing wake-up interpretation |
| p3_0113–0125 | 2 | 13 | Entire BMS block 210–223 returns zero; no valid BMS context; never promote zeros into SOC/voltage/current limits or healthy alarms |
| p3_0114 | 1 | 1 | Register 211 returns zero; no independently validated discharge voltage |
| p3_0153 | 2 | 1 | Register 586 returns zero; peer formula gives -100 C, rejected by the commissioned bounds |
| p3_0142, p3_0143, p3_0195 | 1, 2 | 6 | Composite energy/power residuals; no direct measured loss, no new binding |
| p3_0204–0207 | 1, 2 | 8 | Composite alternative load expressions; the changing 633–636 words already feed output reports p3_0191–0194; external CT inputs 616–619/705–708 were zero in this window; actual load p3_0208–0211 remains distinct; do not duplicate or substitute these reports |
| p3_0233–0244 | 1, 2 | 24 | PV5–8 voltage/current/power 719–730 all zero in the observed window; hardware channel applicability not established |
| Total | | 61 | No additional physical decoder bindings justified by this snapshot |

Register 22 was 515 (0x0203) on both inverters. Do not infer the number of physical PV inputs solely from this raw word; the bit/byte interpretation and model specification matter.

The 24+37 counts are field/device pairs, not distinct register addresses. All 686 main FC03 addresses were read on both devices in V97.16.1. All 215+202 enabled rules had evidence. The five no-register fields and 380 extended battery-module fields per catalog are outside the 61 pairs. Extended 7-day attempt coverage is 545/594 on each device, 0 successful extended addresses, 2742/2726 attempts. Timeouts are not proof of unsupported addresses. Current state must not be extrapolated to other firmware, BMS topologies, or operating conditions.

## Web projection defect

Before V97.16.3, physical_field_reports checked good quality and the verified-decoder source string, not an enabled current binding and exact evidence. parallel_latest_batch also allowed previously decoded signal rows solely by source provenance. Both can promote stale or mismatched mappings. Require current physical membership, serial, enabled binding, matching revision and exact timestamp, and null-safe signal identity on physical field rows. For verified-decoder signal rows, require exact current evidence plus a corresponding good numeric decoded field. Legacy imported rows are retained as legacy and not promoted. A newer rejected record is not replaced by an older record in the same source lookup. Add signal identity checks to metadata and Modbus catalog verification. These checks do not independently prove physical semantics or audit the complete historical archive.

No new bindings, no SQL migrations, no hardware operations, no change to energy integration methods or UI layout. This is a scoped web API provenance correction, not certification of every endpoint or all physical measurements.

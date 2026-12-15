# RAKURS hourly counter boundary — acquisition contract

## Agreed architecture

Cumulative inverter energy counters are the primary source for calendar
energy accounting. Integrating archived power is a separate validation and
explicitly labelled allocation method, not an automatic replacement for a
missing cumulative reading. Keep normal 30-second counter acquisition and
power telemetry. PR #285 (power-integral-first UI unification) is not the
basis of the accounting migration.

## Stage 1: physical collection

- Opt-in: `RAKURS_HOURLY_COUNTERS_APPROVED=YES`, in addition to all existing
  paired/wide/persistent RTU commissioning and polling admission checks.
- The existing single Poller attempts one priority FC03 500–542 pair at the
  first safe checkpoint within the first 15 seconds of each UTC hour.
  Kyiv calendar-hour boundaries coincide with UTC hour boundaries; timezone
  offsets disambiguate the repeated autumn hour.
- MASTER then slot 2, sequentially. Each physical request must begin within
  the first 30 seconds. The preexisting 12-second batch admission budget and
  device transport deadlines still apply. No second socket/worker, no
  interruption of an in-flight request, no Modbus writes or invented samples.
- The hour is a label, not an exact measurement timestamp. Existing
  `observed_at_utc`/`captured_at_utc` semantics remain unchanged (collector
  request-start timestamp, not inverter RTC or response completion).
- Archive UID: `v200h_YYYYMMDDHH_<32 hex nonce>_01` and `_02`. The UTC
  hour is durable in the normal raw archive, without schema changes. An
  archived partial attempt is not silently replaced. Outbox replay precedes
  reconnect admission. Unarchived attempts may be retried on process restart;
  never manufacture a second successful observation.
- If an existing manual operation, quarantine, disabled collection, or
  admission delays the capture beyond its window, the boundary may be
  missing. Do not relabel late samples. Ordinary captures remain available
  as candidate evidence for a separately qualified estimate.

## Stage 2: hourly statistical ledger (not yet deployed)

Use only proven decoded evidence attached to raw frames of the registered
physical pair and retain both original capture times and the scheduled
boundary. Validate all seven cumulative counter fields for each slot;
validate rule, unit, raw word order, serial/identity variants, quality and
actual timing. Never merge an incomplete or ambiguous pair. Store per-device
values before determining physical system aggregation.

The previous hour is the difference of consecutive qualified boundaries.
A decrease, overflow, reset, changed source/scale or unsupported revision
must be distinguished from a valid increment. If one or several hours are
missing, preserve the multi-hour increment between valid boundaries when
continuity is supported; do not invent its distribution. A power-based
allocation is a separately labelled estimate, never a measured hourly
increment. Do not count an estimated allocation twice with the multi-hour
total. Calendar totals use boundary deltas with explicit completeness,
including missing-hour spans where supported.

Validate independent branch versus shared counter semantics per channel
before summing. Do not automatically replace branch totals with an external
CT or vice versa; do not equate gross branch charge/discharge with net
shared-battery energy. GEN instantaneous MASTER policy is not proof of
counter aggregation. Keep both reports and the integrated-power cross-check.

## Acceptance before enablement

CI green on the exact main SHA; approved worker deployment with backup
and rollback; live time synchronization and existing approval checks;
verify one complete new boundary pair, both frames and 14 decoded fields;
verify actual offsets, no duplicate capture, and ordinary telemetry
continuity. No forced live read just to manufacture a boundary. No
statistics/UI switch before the ledger and physical aggregation acceptance.

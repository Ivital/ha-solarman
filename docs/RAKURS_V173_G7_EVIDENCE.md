# V173/G7 — integrated acceptance evidence (2026-12-12)
Runtime baseline 6f0a40808fd125c36f1c3fb211d215632ce1d33d; V166–V174 plan section 11. Not a final acceptance act.

## Existing evidence, no repetition
- V170: main c83c1853, live matched BMS U/I frame and 0.567355 s core span. Physical scope/sign unverified.
- V171: main 7766875a, 1h site history 181.75 ms, coverage 99.6759877%, exact raw edges. Restore remains pending.
- V172: main 6f0a40808fd125c36f1c3fb211d215632ce1d33d, CI release 49019567575 and infrastructure 49019567522 success; ten JS resources HTTPS match, deploy exit 0; all four core services active.
- V173 archive: operator report RAKURS-V173-G7-20261212-221129.log, 2026-12-05T20:11:21Z through 2026-12-12T20:11:21Z. Seven 24h requests, concurrency two, wall 3154.39 ms, exact full/compact row equality on one day. Coverage by day 98.1393229375%, 99.29931899%, 99.12040825%, 99.43636856%, 99.14520353%, 99.30852017%, 100%. Handler timing only, not frontend latency or P95. Eight worker last results success; daily reports still activating.
- Production overview read-only tab observed at 22:11 Kyiv: three configured MPPTs, Office, GEN MASTER, archived common cursor, signed estimated balance. Current reported incoming 4.853 kW, outgoing 4.256 kW, residual 0.597 kW. Physical sign/measurement boundaries pending, not measured losses. No assertion about all controls.

## 11.1 Engineering
One exact completed wide v100p cycle, both devices, four frames. Current enabled binding inventory; only bindings entirely covered by a frame eligible. Same production verified_frame, identity_for (causal identity), decode_binding and dashboard_value. Compare exact frame/time raw words, field samples, signal samples and paired API projection. Outside-span entries explicitly listed; sentinel/missing are PARTIAL, mismatches FAIL. V64 historical regression retained. Does not replace full catalog evidence, independent calibration, or older-cycle review; explicit cycle must be within current 120s freshness contract. No hardware communication or persistent writes. JSON per field; no credential or identity words in output.
## 11.2–11.4 Remaining gate
CI fixture tests not production browser acceptance. Live overview is partial observation, all 14 other routes and all interactive controls still pending production browser evidence. Need per-ID V166 evidence, independent physical CT/L3/GAMA300 and GEN role, SOH/BMS CAN, restore in isolated database, actual NOAA archive/causal validation, frontend 24/72/168h measurement. No blanket G7 PASS.

## 2026-12-12 production browser result
Operator's V98.2 live browser run on runtime baseline 6f0a4080: 30/30 attempted, 28 passed, load desktop and mobile failed on Locator.input_value timeout. No recorded network/JS errors or blocked writes; one aborted request. Mobile grid dialog x=0, y=126.609375, bottom=844 at 390x844. Total 182.97 s. Scenario elapsed includes navigation, idle checks, interactions, screenshots; not frontend render-only or P95. Exact heading in current load route is "Профіль навантаження", not the obsolete text with " · спільна оцінка". Fix the manual acceptance selector, require main profile API (not grid-state-only), preserve chart/heatmap/disabled raw aggregate navigation assertions; record navigation-ready time separately. Only load desktop/mobile rerun required for this selector regression, retain prior 28 observations on unchanged runtime. Still not full all-control acceptance.

## V173 Load retest and targeted performance improvement
Operator report RAKURS-V173-LOAD-20261212-224215/report.json: both load routes PASS, 30/30 combined route scenarios on unchanged runtime. Navigation-ready 6175/6337 ms. Snapshot handler 1856.34/2161.23 ms (DB 1803.91/2105.40 ms); latest 716.02–728.10 ms; profile 340.98–398.04 ms; grid-state-only 1657.55–1792.87 ms (separate connection work is not included in app dbread). No recorded network errors. These are individual observations, not percentile estimates.
The candidate narrows physical field seeks by the current enabled binding PK before sample history; the outer serial, membership, revision, field, raw-frame and poll fingerprint gates and newest-good ordering remain unchanged. Legacy signal lookups are not filtered by binding, because their contract intentionally differs. Add separate Server-Timing stages for snapshot independent reads, paired proof, site projection, latest signal/metadata, and full/grid-only load profile. No cache TTL, history aggregation, or UI changes. Expected improvement is a hypothesis until production measurements on the actual MySQL instance; no claimed numerical gain. Targeted rerun of Load after deployment; don't repeat the full 30-route test solely for instrumentation. Full control, physical and restore gates remain open.

## V173 direct PK A/B (production)
PR172 deployed successfully, Load 2/2 PASS, but no acceleration observed. Snapshot latest 2092.41/2121.98 ms vs paired CRC/evidence 60.43/98.58 ms. Operator A/B report 2026-12-12: parallel signals 797.29 -> 33.58 ms, 40 rows both but mismatch; physical fields 1415.47 -> 29.76 ms, 34 rows exactly equal; selected signals 458.54 -> 13.74 ms, 9 rows both but mismatch. Only physical field direct numeric PK seek is promoted; all outer provenance gates, quality and source filters retained. No claim of repeated benchmark or deployed gain. Signal paths remain untouched pending the independent MAX timestamp oracle, with fixed evidence cutoff and repeatable read. The previous comparison used consistent snapshot but did not explicitly pin isolation or output row-level differences. New operator diagnostic prints differences and independent primary latest row; no schema or data writes. 

## V173 signal oracle
Production 98dc72d2 deployed with both main gates green. Oracle: 40/40 parallel and 9/9 selected candidate rows equal independent MAX with existing evidence. 830.37→16.49ms and 463.28→19.66ms. Displayed SQL_DIFF columns agree; baseline dictionaries were mutated in place by report_only/sign_verified/register_verified annotation. Fix diagnostic capture with deepcopy. Promote scoped numeric seeks, keep unscoped diagnostic and outer provenance unchanged. No DDL, cache or UI changes. Production HTTP performance still unverified.

## V173 final signal optimization, grid-state candidate
5e22f594 deployed, green gates, 49/49 signal oracle exact parity. Snapshot 167.44–243.78 ms; snapshot_latest 36.42–66.63 ms; latest 64.97–105.23 ms; latest_signals 17.82–24.37 ms. Load navigation 4991–5249 ms, target 2s not met. Closed-day grid only 1540.15–2163.39 ms. Candidate overlaps independent primary profile and grid-state GET (existing cycle/revision checks retained), uses explicit PK join hints for grid-state-only evidence (all LEFT predicates unchanged), adds separate history/evidence/classification timings. Pre-deploy closed-day A/B exact row and classification comparison mandatory; no claimed speedup before live measurements. Other CT/phase paths unchanged; no writes/cache TTL/UI redesign. The earlier snapshot without site timing is not proof of a complete pair; physical acceptance remains separate.

## V173 grid acceptance and engineering review candidate
2f768c7e installed with both gates green. Grid A/B: 31798 exact rows, 82 invalid preserved, classification parity; 1000.69→724.19 ms. Browser load 3290/2331 ms, 2/2 PASS, target 2s not met. Closed day HTTP 2376.46/2084.82 ms (grid evidence 1592.26/1277.04 ms), remains open; current-day measurements after midnight are not comparable. Snapshot 282.48/172.11 ms, latest 278.82/43.83 ms, one exceeds target due largely to DB connection. No additional repetitive benchmark for the signal SQL.
Expose the existing wide-cycle replay algorithm through an administrator-only explicit GET under Modbus. Reuse one implementation in paired_snapshot.py for CLI and HTTP; no automatic fetch, no changes to existing live path. Exact archived UID anchored to its recorded completion, validated against actual UTC, current mapping only; does not certify historical mapping versions or live freshness. Recent selection remains existing 120s with 5s grace. Add raw words, frame provenance, exact timestamp, current mapping revision, decoded/storage/projection, outside-cycle fields, slot/status filtering and paging. No physical or independent HTTP/UI certification. Need live endpoint and browser acceptance; no claims of G7 closure. Archive catalog choice is exact UID input, not a searchable date-based catalog yet. 

PR177 initial targeted CI 49032281048 failed in the existing Modbus search test because the new UID text input shares the search-field style class; Python targeted wide-cycle tests 6/6 passed. Fix the existing selector by accessible name, preserve catalog paging assertions, verify opt-in behavior; extend one existing Chromium route scenario with invalid UID, recent, archive UID, missing archive, device and status filters, exact zero and outside-cycle rows. No runtime change in this follow-up. 

## Wide review live authorization correction
2026-12-13 operator log: d038778e installed with both main gates green, baseline/aliases/HTTPS/worker identity PASS, core services active. Opt-in and malformed UID handling PASS, first valid authenticated review HTTP 403. The new endpoint alone required admin; existing authenticated Modbus raw, raw-latest, frame and candidate-review GETs already expose underlying evidence to viewers. Align wide-review GET with these established viewer/admin read-only roles. Do not modify accounts, MFA, sessions, write permissions, archive validation or collector settings. Unknown/absent roles still rejected before evidence read; validate both roles and malformed selectors in regression. The actual role of the operator account has not been independently read; 403 is consistent with the explicit role gate. Live wide-cycle comparison remains unaccepted until the authorized HTTP response and archive evidence are verified.

## 2026-12-13 wide review R2 and profile follow-up
Operator log RAKURS-V173-WIDE-REVIEW-R2-20261213-005134.log at d6e1cf29: viewer recent and archive passed (150/426 each, 147 paired matches, 3 absent), missing UID partial, filters passed. No browser errors. No evidence of identical exclusions across cycles from counts alone.
Run ops/audit_v173_profile.py via module with --sha and optional --archive. CYCLE_SUMMARY is exact replay. SLOT_SUMMARY uses a separate current snapshot of latest records, including records older than seven days. Metadata checks do not validate historical wire bytes, derived dependencies or physical semantics. REVIEW distinguishes layout, role and unexplained exclusions. G7 remains open.

## 2026-12-13 latest sample timeout
At 974fecb2 the operator confirmed archived replay 150/150 (147 projected, 3 missing) before MySQL 3024 at field_latest on slot 1. No latest inventory was established. The query had an 1800 ms hint. No production execution plan was captured.
Separate latest sample seeks and exact evidence PK reads on the same read-only snapshot. Limit each group to 16, split only a failed 3024 statement, stop at singleton or fourth timeout per slot. Emit archive REVIEW before latest reads. An unresolved timeout marks that slot incomplete and exits 2 after attempting the other slot. No service deployment or database changes. MySQL CI covers exact keys and stale evidence, synthetic timeout tests cover retry behavior. Production latency and field results require the operator log.

## 2026-12-13 latest inventory follow-up
Operator report RAKURS-V173-PROFILE-20261213-113617-t7TpSkb5.log at be7957bd. The replay passed 150 comparisons. The three exclusions were p3_0153 (slot 1, 586, battery temperature) and p3_0196 (both slots, 638, output frequency). All three matched decoded storage and fall outside the paired numeric layout. No conclusion about HTTP exposure elsewhere. MySQL 3024 recurred in _latest_samples for both slots (220 and 206 bindings, four interruptions each, final batch size 16). Neither slot inventory was established. No production query plan was available.

The launcher without a cycle now runs latest-only. It reports a representative scalar MAX plan and separate stage timings, retains reduced batch width and distinguishes unexamined fields from missing records. It reads the newest timestamp before inspecting quality. Exact sample and evidence lookups use the same snapshot. Wide-span membership is a layout classification only. Check checked vs total and the evidence status counts for each slot. Completion is not G7 certification. The 23 s per-slot budget bounds retries within the 60 s launcher. No schema, polling, API or service changes.

## 2026-12-13 latest inventory accepted, outside replay pending
At 9a06a0be the operator log RAKURS-V173-PROFILE-20261213-114551-JQlXfawJ.log confirms 426/426 current evidence metadata matches. Slot 1 220 (79 wide, 141 outside), 441 ms. Slot 2 206 (71 wide, 135 outside), 369 ms. Zero timeouts, batch size 8. The representative MAX plan reported "Select tables optimized away". This establishes metadata and mapping coverage, not raw equality or simultaneous timestamps.

Run run_v173_profile.sh SHA --outside PATH_TO_COMPLETED_LOG to verify the 276 outside-span records at their original per-field UTC stamps, using the full local log. Validate input completeness and current enabled bindings. Group by exact frame ID, verify archived wire and causal identity, then compare the production decode with raw words, field and mapped signal storage. No new capture, current-value fallback, checkpoint change or archive rewrite. Evidence logs omit raw identity and text. Each slot has a soft 21 s work budget and the runner retains its 60 s timeout. Missing evidence or exhausted budgets remain PARTIAL. This is separate from the 150-field archived cycle. G7 remains open for API/UI and independent verification.

## 2026-12-13 outside replay accepted and derived verification
Operator log RAKURS-V173-PROFILE-20261213-115844-vvSNIZXt.log at d4744a5f against inventory 9a06a0be: slot 1 matched 141/141 over 40 frames (2333 ms), slot 2 matched 135/135 over 28 frames (1820 ms). No reported discrepancies. With the 150 prior wide comparisons, all 426 bindings have storage comparison evidence across multiple timestamps. No single 426-field capture, UI claim or physical commissioning.
Code review found live overview MPPT branches reading latest independent channels alongside paired PV power. Project power, voltage and current from the same verified wide frame as the respective PV branch. Preserve null for missing channels and keep original independent samples separate. Extend paired layout with slot 1 reported battery temperature 586 and output frequency 638 on both devices. No new register reads. The previous 147/150 paired projection count is historical evidence. No retrospective acceptance of the new API.
After pinned web deployment, run tests/manual_rakurs_v173_derived.py in the operator browser venv. Compare the delivered wide batch with the diagram, visible labels and both DOM variants, then check a separate site API batch using its own fields. This does not establish mobile viewport layout, every individual control, other routes, physical polarity or causality. No browser credentials are stored. G7 remains open.

## 2026-12-13 paired live acceptance and controls follow-up

Operator logs RAKURS-V166-WEB-20261213-121122.log and RAKURS-V173-DERIVED-20261213-121121.log confirm main 5e9ea8cde6104cdd32f67b2f2092a3826a9f5532. Release and infrastructure passed. Recovery directory /var/backups/rakurs-web.uzib13lP. Four core services active, poller, decoder and nginx unchanged. Deployment reported zero MySQL writes and zero Modbus commands.

Overview API, both diagram variants and site API used v100p_1034fa0a8abecaaff45ff9d881908b9b. Core span 1.205872 s, three MPPT channels, battery temperature 17 °C, both outputs 50 Hz. In kW, PV 6.291, office 6.070, battery −0.182, grid +0.071 and generator 0. The signed model leaves 0.110 kW residual. Physical direction, actual losses and simultaneous sampling of all profile fields remain unverified. Four KPI and seven flows per variant passed, no reported browser errors or blocked requests.

Next operator check (pending): run tests/manual_rakurs_v98_2_live_browser.py with --mode desktop --matrix --day 2026-12-08 --out NEW_PRIVATE_DIRECTORY from the browser venv. No service deployment. Each controls-*.json inventories the initial content including hidden controls. Each result-*.json names observed route endpoints, successful checks and problems. A listed control or endpoint alone carries no interaction claim. Overview, events, settings and system are observation only in this pass. Keep screenshots and detailed reports private. Use --routes to narrow a follow-up.

Compare downloaded V2 CSV with captured responses for both grid sources and five plotted power series. SOC is independently sourced and excluded from this numeric comparison. Check daily coverage and eleven displayed energy values for both sources. Initial 24-hour readiness includes the navigation settling wait. The 72/168-hour measurements use legacy history after checking the V2 limit. These timings are diagnostics. A matrix pass does not close G7, certify all controls, mobile behavior, speed targets or physical commissioning.

## 2026-12-13 desktop matrix on 64ac4932 and aligned history correction

RAKURS-V173-CONTROLS-20261213-122704 reported PASS on 15/15 desktop routes in 92 s. 814 initial control entries including hidden elements, 11 routes with targeted checks, no blocked requests or reported errors. Ten aborted requests were counted without paths. Their causes remain unknown. Overview, events, settings and system still need focused interactions. The inventory does not prove every control.

Both December 8 rollup scenarios matched 11 metrics and 12 export rows each. Each V2 history scenario matched five plotted power series and 1445 CSV rows, with 574 zeroes and no missing values in that window. The checks covered cursor, linked zoom, six filters per source and a fullscreen round trip. The 24 h navigation included settling (5953 ms). The 72 h and 168 h switches took 1476 and 6480 ms. These observations measure different paths and are not percentiles.

The previous multi-day aligned loader cut at start + N days. For a start between UTC five-minute marks the seven daily requests split six interior buckets. Each split also made the next cache hit require a separate live head lookup. Move the first interior cut up to the next UTC five-minute mark and keep subsequent cuts a day apart. Preserve the exact outer window and the existing two-request ceiling. The longest request is under 24 h 5 min (API maximum 25 h). On a fully cached week this removes six redundant head lookups. Every chunk still verifies its live tail. No cache policy, database, V2 method or visual layout change. Actual latency improvement is pending measurement.

After deployment use tests/manual_rakurs_v98_2_live_browser.py --follow-up --out NEW_PRIVATE_DIRECTORY. Check desktop node dialogs, event filters, settings disclosures, system device selection without submitting a review, and aligned 24/72/168 h history. Compare all five plotted series including SOC with the original responses at every interval, record timing and aborted paths. The closed-day V2 CSV checks are retained in --mode desktop --matrix. G7 remains open.

## 2026-12-13 follow-up on 7b8d35c4 and chart scheduling

RAKURS-V166-WEB-20261213-124252.log and RAKURS-V173-FOLLOWUP-20261213-124251 confirm successful web deployment and 5/5 targeted desktop scenarios in 38.39 s. Recovery directory /var/backups/rakurs-web.gI1jhIQx. Four services active, no deployment writes to MySQL or Modbus commands. The three overview dialogs, event filters (50 rows per selection), both settings disclosures and guide, and system device selector passed. Across the two runs all 15 routes now have at least one tested action. Individual controls, other layouts and physical verification remain separate. Four requests aborted (solar forecast, history range and two energy reports), cause unproven. No reported HTTP or JavaScript errors.

| Hours | Five-series buckets | Missing values | Zero values | Prior ms | Follow-up ms |
| --- | ---: | ---: | ---: | ---: | ---: |
| 24 | 289 | 5 | 282 | 5953 | 6030 |
| 72 | 865 | 43 | 874 | 1476 | 2896 |
| 168 | 2017 | 161 | 2049 | 6480 | 5889 |

All 15855 plotted positions matched the captured API across overlapping windows. The first 24 h timing includes settling, the switches do not. The 72 h run also changed from a V2-to-legacy transition to a direct range switch. These observations cannot establish a general speedup or a percentile.

This change starts the deck independently of the live snapshot when the range is known. The first visit still uses the latest available timestamp. Refill each of two slots after validation, retain chronological progress and assembly, reject inconsistent sources or incomplete interior intervals. Reuse time coordinates across channels and chart operations. No data reuse across renders. Protocol and data storage are unchanged.

After deployment run tests/manual_rakurs_v98_2_live_browser.py --follow-up --routes trends --out NEW_PRIVATE_DIRECTORY. FIVE_CHARTS_READY uses the document clock from navigation or before the range click to five initialized ECharts instances with layout. It measures neither display hardware paint nor all secondary panels. Before, span and after partition that time. Idle time within the span is already included. TRENDS_READY retains the earlier settling convention. ALIGNED_PARITY compares every plotted value and coordinate to the captured responses. Live timing and G7 remain open.

### 13 December 2026 · observed deployment of #186

The operator deployed 07f00ac13a5179ef69a2360f79c9fc41f179a73f from main after runs 49100833653 and 49100833669. Six HTTPS assets matched. The web deploy preserved the poller, decoder and nginx with no MySQL writes or Modbus commands. Recovery directory /var/backups/rakurs-web.stME32ui. Operator report RAKURS-V173-SPEED-20261213-130141 covered desktop trends only.

| Hours | Five charts ms | Before / history / after ms | TRENDS_READY ms | Buckets | Gaps | Zeros |
| --- | ---: | --- | ---: | ---: | ---: | ---: |
| 24 | 2758 | 1031 / 1046 / 681 | 5996 | 289 | 5 | 278 |
| 72 | 2856 | 120 / 1700 / 1037 | 3117 | 865 | 38 | 874 |
| 168 | 2380 | 80 / 1645 / 655 | 2479 | 2017 | 141 | 2049 |

All 15,855 positions across overlapping windows agreed with the API. On the same TRENDS_READY metric the weekly switch decreased by 3410 ms and the 72 h switch increased by 221 ms versus #185. Single observations do not establish a percentile. No failed checks or recorded network errors. One weather profile request and two energy requests were aborted. Their causes remain unverified.

### Inverter comparison and mobile overview · operator run pending

The comparison chart passed slot labels but omitted device_key on measured series. Preserve the associated key for each inverter and leave forecast attribution separate. Previously tested V2 site exports do not cover this chart.

Run tests/run_rakurs_v173_comparison.sh from the pinned main revision with both successful workflow IDs. After the gated web deployment the guarded Chromium session uses 390 × 844, touch and dark mode. Match the displayed batch to its snapshot, then exercise nine node dialogs. Reuse one 24 h aligned response for both inverters across five signals. Check the plotted numeric values and UTC microsecond coordinates, CSV identities, bounds, units, quality and gaps. Forecast rows are counted separately without verifying forecast accuracy. Exercise legend state, linked cursor and zoom. G7 stays open pending live evidence and remaining audit work. These checks cannot establish physical CT direction or generator operation.

### 13 December 2026 · #187 live operator result

c7ffb6d55de272528fb249ab7a8eb98ab7879997 passed main runs 49102474358 and 49102474365. Deployment RAKURS-V166-WEB-20261213-131801.log matched all four JavaScript files, kept poller/decoder/nginx unchanged, and reported zero MySQL writes and Modbus commands. Recovery /var/backups/rakurs-web.rpYNsKYY.

RAKURS-V173-COMPARISON-20261213-131821 passed both mobile dark routes in 28.78 s. Overview batch v100p_657f758ea054b47f68c8ebfacd052690 spanned 0.799924 s with three MPPTs, four KPIs, seven flows per layout and nine successful touch dialogs. One weather profile request was aborted, cause unknown. 176 controls observed, no blocked requests or recorded errors.

Five metrics × two inverters × 289 intervals matched the chart and CSV using one aligned read. Nine missing values and 556 zeros remained distinct. No forecast rows in this window. Legend restored, cursor linked across six charts at 2026-12-12T11:19:23.067500Z, comparison zoom 289 → 144 → 289.

### V166 items 5, 10, 15 and 24 · MPPT follow-up pending

The solar cursor used both MPPT numbers for every device and accepted independently timed values. Its daily PV graph also omitted device keys. Trends requested both inverter archives even for inactive inputs. The repair uses the published four-input passport and validates recorded evidence, units, device, common primary timestamp and cursor lag (0–90 s). Technical channels remain identifiable when wiring is unknown. Comparison waits for a valid passport only on MPPT selection. No history schema changes.

Run tests/run_rakurs_v173_mppt.sh with a green main commit and both workflow IDs. The operator check compares three P/U/I charts and downloads with one bounded MySQL history response, checks the separate prior-frame cursor and solar CSV keys, then compares original power series with the device-specific compact archives in Trends. An interval coordinate, prior reading and original measurement have distinct meanings. Live evidence pending. G7 remains open.

### 13 December 2026 · #188–190 operator evidence

Installed 8a28242b2e819c7b0b7604005aee46eb857d4ab0 after successful main runs 49104241645 and 49104241646. RAKURS-V166-WEB-20261213-133653.log recorded six matching JS assets, preserved aliases, no changes to the poller, decoder or nginx, zero MySQL writes and Modbus commands. Recovery directory /var/backups/rakurs-web.LDfeyGhN.

RAKURS-V173-MPPT-20261213-133711 passed two desktop routes in 16.11 seconds. The history check covered 164 intervals for each of 1-1, 1-2 and 2-1. All 492 triplets were present. The three chart/CSV exports matched 1476 values with zero counts 261 for power, 0 for voltage and 275 for current. Aggregate zero counts do not identify the intersection of zero readings. The solar branch export checked 328 identities and the prior cursor returned three recorded triplets. Trends matched 604 power rows for MPPT 2 and 1236 rows for MPPT 1 using one and two device reads respectively. No errors or blocked requests. One weather profile request was aborted, cause unverified.

### V166 items 15, 315, 322, 323 and 325 · daily consistency checks pending

The context-v1 anomaly screen previously required two MPPT powers for every inverter even after filtering inactive inputs in its P/U/I rule. Compare the reported inverter power with the sum of just its installed inputs at one exact timestamp. Skip that comparison when any required input or the passport is missing. Inactive technical channels stay in the catalog. The PV total may derive from the same registers and provides no independent calibration.

Daily P/U/I diagnostics use existing archive signal rows, not the five-minute selection or a new raw-frame replay. A partial timestamp has at least one usable member and lacks a complete triplet. Count zero P and zero I separately and report both directions of disagreement. For values on the P3 grid, measure separation between the power interval (±0.5 W) and the product interval (±0.05 V and ±0.05 A, clipped to nonnegative inputs). This assumes nearest-step rounding. Off-grid values are counted separately. Neither quantity changes the absolute/relative alert thresholds or establishes a fault. Same timestamp does not certify sensor simultaneity.

Operator run tests/run_rakurs_v173_pv_screen.sh will open just the parallel page and compare the two detail tables with one diagnostics response. Recompute peak residuals, rounding gaps and thresholds, and reconcile per-channel alert counts with grouped events. A successful check can contain nonzero alert counts. Record these separately before drawing operational conclusions. Physical acceptance and G7 remain open.

## 13.12.2026 · звіт оператора для 04e4ff81

Обидва запуски main 49105566814 та 49105566865 успішні. Установлено 04e4ff81ddc1dfe47369760af015ab0aae2fd178. Звірено чотири JS-ресурси через HTTPS, чотири основні служби активні, без змін Poller, Decoder та nginx. Каталог відновлення `/var/backups/rakurs-web.6kVxjaoT`.

`RAKURS-V173-PV_SCREEN-20261213-135013` завершився REVIEW_REQUIRED. На маршруті parallel зареєстровано 47 елементів і 13 відповідей API, 0 завершених цільових перевірок. Запити snapshot і anomalies скасовано, очікування відповіді тривало до ліміту 20 с. Даних для висновку про SQL, фізичний стан або коректність добових сум немає. G7 залишається відкритим. Подальші роботи зведено в [матрицю критичних пунктів V166](RAKURS_V166_CRITICAL.md).

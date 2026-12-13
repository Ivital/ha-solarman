"""Read-only, installation-specific checks for the solar and comparison pages."""
from urllib.parse import parse_qs, urlsplit

from manual_rakurs_v173_controls import ALIGNED, decimal, download_rows, micros, require
from manual_rakurs_v173_derived import API, TRACKERS

MPPT = "/api/v1/parallel/mppt-history"
PROFILE = "/api/v1/weather/pv-profile"
FRAME = "/api/v1/parallel/frame"
UNITS = {"power": "кВт", "voltage": "В", "current": "А"}


def matching(responses, path, **params):
    matches = []
    for r in responses:
        url = urlsplit(r.url)
        q = parse_qs(url.query)
        if url.path == path and all(q.get(k) == [v] for k, v in params.items()):
            require(r.status == 200, "request failed "+path)
            matches.append(r)
    return matches


def history_parity(data, devices, start, end, metric, lines, rows):
    require(data["data_source"] == "mysql" and data["state"] == "available"
            and data["method"] == "mppt_interval_last_v1" and data["bucket_seconds"] == 300,
            "no verified MPPT history")
    identities = {f"{s}-{n}":(s,n,devices[s]) for s,n in TRACKERS}
    require(len(data["trackers"]) == len(identities) and identities ==
            {t["id"]:(t["slot"],t["mppt"],t["device_key"]) for t in data["trackers"]}, "tracker identity")
    require(start < end <= start+25*3600000000, "invalid window")
    cursor = start
    expected = {}
    plots = {f"Deye №{s} / MPPT {n}":[] for s,n in TRACKERS}
    gaps = zeros = 0
    for b in data["buckets"]:
        a,z,mid = (micros(b[k]) for k in ("start","end","coordinate"))
        require(cursor == a < z == min(end, (a//300000000+1)*300000000)
                and mid == a+round((z-a)/2) and b["trackers"].keys() == identities.keys(), "MPPT axis")
        cursor = z
        for tid,(s,n,device) in identities.items():
            t = b["trackers"][tid]
            values = [decimal(t["values"][field]) for field in UNITS]
            sample = micros(t["sample_at_utc"]) if t["sample_at_utc"] else None
            good = t["state"] == "recorded"
            require((good and sample is not None and a <= sample < z and all(v is not None and v>=0 for v in values))
                    or (t["state"] == "missing" and sample is None and all(v is None for v in values)),
                    "invalid MPPT triplet "+tid)
            value = decimal(t["values"][metric])
            gaps += value is None
            zeros += value == 0
            label = f"Deye №{s} / MPPT {n}"
            plots[label].append([mid-start,None if value is None else float(value)])
            expected[label,mid] = (device,f"pv{n}_{metric}",a,z,sample,value,"good" if good else "missing")
    require(cursor == end and plots == lines and len(rows) == len(expected) > gaps, "MPPT plot or count "+metric)
    for r in rows:
        require(r["source_kind"] == "mppt_interval_sample" and r["unit"] == UNITS[metric], "MPPT scope")
        actual = (r["device_key"],r["signal_key"],micros(r["interval_start_utc"]),micros(r["interval_end_utc"]),
                  micros(r["sample_at_utc"]) if r["sample_at_utc"] else None,decimal(r["value"]),r["quality"])
        require(expected.pop((r["series"],micros(r["coordinate_utc"])),None) == actual, "MPPT CSV "+metric)
    return dict(metric=metric, buckets=len(data["buckets"]), rows=len(rows), missing=gaps, zeros=zeros)


def csv_rows(page, graph):
    return download_rows(page,graph.get_by_role("button",name="CSV · завантажені дані графіка",exact=True))


def solar(page, responses, devices, record):
    box = page.locator(".solar-mppt-history")
    box.locator("[data-mppt-history-metric=power]").wait_for(timeout=18000)
    reads = matching(responses,MPPT)
    require(len(reads) == 1, "expected one MPPT history read")
    report = reads[0].json()
    query = parse_qs(urlsplit(reads[0].url).query)
    start,end = (micros(query[k][0]) for k in ("start","end"))
    for metric in UNITS:
        graph = box.locator(f"[data-mppt-history-metric={metric}] .product-echarts[data-engine=echarts]")
        lines = graph.evaluate("""g=>Object.fromEntries(g.chartInstance().getOption().series
            .filter(s=>s.id.startsWith('line-')).map(s=>[s.name,s.data]))""")
        record("MPPT_PARITY",history_parity(report,devices,start,end,metric,lines,csv_rows(page,graph)))
    panel = page.locator(".solar-analysis .solar-detail > div").filter(
        has=page.locator(".product-overlay-chart")).first
    main = panel.locator(".product-echarts[data-engine=echarts]").first
    rows = csv_rows(page,main)
    require(rows and {r["series"] for r in rows} == {"Deye №1","Deye №2"}
            and all(r["device_key"] == devices[int(r["series"][-1])] and r["signal_key"] == "pv_power"
                    and r["source_kind"] == "common_interval_mean" for r in rows), "solar CSV device")
    record("PV_BRANCH_KEYS",dict(rows=len(rows)))
    page.locator(".solar-tabs").get_by_role("button",name="MPPT і параметри",exact=True).click()
    nodes = page.locator(".product-mppt .solar-tracker-row")
    nodes.first.wait_for()
    states = nodes.evaluate_all("""ns=>ns.map(n=>[n.dataset.tracker,n.dataset.state,
        [...n.querySelectorAll('[data-observed-at]')].map(x=>x.dataset.observedAt)])""")
    require(len(states) == len(TRACKERS) and {i for i,_,_ in states} == {f"{s}-{n}" for s,n in TRACKERS},
            "unexpected cursor tracker")
    cursor = nodes.first.get_attribute("data-cursor")
    frame = matching(responses,FRAME,group="mppt",mode="prior",at=cursor)[-1].json()
    require(frame["data_source"] == "mysql" and micros(frame["at"]) == micros(cursor), "wrong prior frame")
    for tid,state,stamps in states:
        slot,n = map(int,tid.split("-"))
        member, = [d for d in frame["devices"] if d["slot_no"] == slot and d["device_key"] == devices[slot]]
        samples = []
        for field,unit in UNITS.items():
            key = f"pv{n}_{field}"
            r = member["values"].get(key)
            if not r or r.get("value_decimal") is None:
                continue
            us = micros(r["observed_at_utc"])
            if (r["signal_key"] == key and r["unit"] == unit and r["quality"] == "good"
                    and r["archive_evidence_state"] == "recorded" and r["ingest_source"] == "rakurs_verified_decoder"
                    and decimal(r["value_decimal"]) >= 0 and 0 <= micros(cursor)-us == r["cursor_lag_us"] <= 90000000):
                samples.append(us)
        good = len(samples) == 3 and len(set(samples)) == 1
        require((state == "recorded" and good and list(map(micros,stamps)) == samples)
                or (state == "missing" and not good and not stamps), "cursor mismatch "+tid)
    record("MPPT_CURSOR",dict(states={i:state for i,state,_ in states}))


def trends(page, responses, devices, record):
    root = page.locator(".product-device-comparison")
    for n in (2,1):
        key = f"pv{n}_power"
        root.get_by_label("Показник порівняння",exact=True).select_option(key)
        graph = root.locator(f"[data-mppt='{n}'] .product-echarts[data-engine=echarts]")
        graph.wait_for(timeout=18000)
        rows = csv_rows(page,graph)
        reads = matching(responses,ALIGNED,key=key)
        expected = {}
        slots = {devices[s]:s for s,m in TRACKERS if m == n}
        require(len(reads) == len(slots), "unexpected MPPT archive requests")
        for response in reads:
            device = parse_qs(urlsplit(response.url).query)["device"][0]
            slot = slots.pop(device)
            data = response.json()
            require(data["data_source"] == "mysql" and data["signal_key"] == key and data["points"]
                    and not data["truncated"] and data["point_format"] == "compact-v1", "missing branch history")
            for point in data["points"]:
                p = dict(zip(data["columns"],point,strict=True))
                require(p["unit"] == "кВт", "wrong archive unit")
                expected[device,micros(p["observed_at_utc"])] = (f"Deye №{slot}",decimal(p["value_decimal"]))
        require(len(rows) == len(expected) and not slots, "comparison count")
        for row in rows:
            require(row["source_kind"] == "archive_series" and row["signal_key"] == key and row["unit"] == "кВт"
                    and expected.pop((row["device_key"],micros(row["observed_at_utc"])),None)
                    == (row["series"],decimal(row["value"])), "comparison CSV "+key)
        record("MPPT_COMPARISON",dict(mppt=n,requests=len(reads),rows=len(rows)))
    require(len(matching(responses,PROFILE)) == 1, "expected one comparison passport")


def actions(page, route, responses, record):
    devices = {d["slot_no"]:d["device_key"] for d in matching(responses,API)[-1].json()["devices"]}
    require(set(devices) == {1,2} and len(set(devices.values())) == 2, "invalid Deye pair")
    (solar if route == "pv" else trends)(page,responses,devices,record)
    passport = matching(responses,PROFILE)[-1].json()["topology"]
    require(passport["state"] == "configured" and {(t["slot"],t["mppt"]) for t in passport["trackers"]
            if t["strings"] > 0} == TRACKERS, "installed MPPT topology changed")

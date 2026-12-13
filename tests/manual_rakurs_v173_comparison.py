"""Compare the two actual inverter series with the page's single aligned read."""
from urllib.parse import urlsplit

from manual_rakurs_v173_controls import ALIGNED, decimal, download_rows, micros, require
from manual_rakurs_v173_derived import API, DOM, check_dom

# Offsets in common-compact-v1. The site totals are different columns.
COLUMNS = {"pv_power": 17, "load_power": 21, "battery_power": 23, "grid_power": 25, "battery_soc": 19}
NODES = {"pv1": "PV · Deye №1", "pv2": "PV · Deye №2", "inv1": "Deye №1", "inv2": "Deye №2",
         "bus": "Спільні енергетичні вузли", "generator": "Генератор", "grid": "Мережа",
         "load": "Офіс", "battery": "Акумулятор"}


def parity(report, key, devices, lines, rows):
    require(set(devices) == {1, 2} and len(set(devices.values())) == 2 and all(devices.values()),
            "ambiguous inverter identities")
    require(report["history_grid"] == "utc5_clipped_v1" and report["bucket_format"] == "common-compact-v1"
            and report["branch_channels"] == ["load1", "load2", "battery1", "battery2", "grid1", "grid2"],
            "unexpected comparison contract")
    origin = cursor = micros(report["first"])
    end = micros(report["last"])
    unit = "%" if key == "battery_soc" else "кВт"
    expected = {}
    zeros = gaps = forecasts = 0
    count = len(report["buckets"])
    require(len(lines) == 2 and set(lines) == {"Deye №1", "Deye №2"}
            and all(len(line) == count > 0 for line in lines.values()), "incomplete comparison chart")
    for i, bucket in enumerate(report["buckets"]):
        require(len(bucket) in (27, 28), "unexpected compact row")
        a, b = map(micros, bucket[:2])
        require(cursor == a < b == min((a//300000000+1)*300000000, end), "comparison axis break")
        cursor = b
        stamp = (a+b)//2
        for slot in (1, 2):
            label = f"Deye №{slot}"
            raw = bucket[COLUMNS[key]+slot-1]
            value = None if raw is None else float(decimal(raw))
            x, y = lines[label][i]
            require((x, y) == (stamp-origin, value), f"plot mismatch {key} {label} {i}")
            expected[label, stamp] = (devices[slot], a, b, value, "missing" if value is None else "estimated")
            zeros += value == 0
            gaps += value is None
    require(cursor == end, "incomplete interval coverage")
    for row in rows:
        label = row["series"]
        if row["source_kind"] == "forecast":
            require(key == row["signal_key"] == "pv_power" and label in ("Прогноз PV 1", "Прогноз PV 2")
                    and row["device_key"] == "", "forecast attributed to inverter")
            forecasts += 1
            continue
        require((row["source_kind"], row["signal_key"], row["unit"]) == ("common_interval_mean", key, unit),
                "wrong CSV scope or units")
        n = decimal(row["value"])
        actual = (row["device_key"], micros(row["interval_start_utc"]), micros(row["interval_end_utc"]),
                  None if n is None else float(n), row["quality"])
        stamp = micros(row["observed_at_utc"])
        require(expected.pop((label, stamp), None) == actual, f"CSV mismatch {key} {label} {stamp}")
    require(not expected, "missing inverter rows")
    return dict(signal=key, buckets=count, rows=count*2, missing=gaps, zeros=zeros, forecast_rows=forecasts)


def compare(page, report, devices, record):
    require(micros(report["last"])-micros(report["first"]) == 86400000000, "expected 24 hours")
    root = page.locator(".product-device-comparison")
    picker = root.get_by_label("Показник порівняння", exact=True)
    graph = root.locator("[data-history-mode=common_bucket_mean] .product-echarts[data-engine=echarts]")
    for key in COLUMNS:
        if picker.input_value() != key:
            previous = graph.element_handle()
            picker.select_option(key)
            previous.wait_for_element_state("hidden")
        graph.scroll_into_view_if_needed()
        lines = graph.evaluate("""g=>Object.fromEntries(g.chartInstance().getOption().series
            .filter(s=>['line-0','line-1'].includes(s.id)).map(s=>[s.name,s.data]))""")
        toggle = """g=>{const c=g.chartInstance(),name='Deye №2';
            c.dispatchAction({type:'legendToggleSelect',name});
            return c.getOption().legend[0].selected[name]}"""
        if key == "grid_power":
            require(graph.evaluate(toggle) is False, "legend did not hide second inverter")
        rows = download_rows(page, graph.get_by_role("button", name="CSV · завантажені дані графіка", exact=True))
        record("COMPARISON_PARITY", parity(report, key, devices, lines, rows))
        if key == "grid_power":
            require(graph.evaluate(toggle) is True, "legend not restored")
            graph.press("Home")
            stamp = graph.get_attribute("data-stamp")
            linked = page.locator(".full-trends .trend-card .product-echarts").evaluate_all(
                "gs=>gs.map(g=>g.dataset.stamp)")
            require(stamp and linked == [stamp]*5, "cursor not shared by six plots")
            record("COMPARISON_CURSOR", dict(stamp=stamp, linked=6, legend_restored=True))
    size = "g=>g.chartInstance().getOption().series.find(s=>s.id==='line-0').data.length"
    full = graph.evaluate(size)
    root.get_by_role("button", name="Збільшити масштаб порівняння", exact=True).click()
    reduced = graph.evaluate(size)
    root.get_by_role("button", name="Скинути масштаб порівняння", exact=True).click()
    require(0 < reduced < full == graph.evaluate(size), "comparison zoom failed")
    record("COMPARISON_ZOOM", dict(full=full, zoomed=reduced, restored=True))


def tap_nodes(page, record):
    diagram = page.locator(".rv7-mobile")
    diagram.wait_for()
    require(set(diagram.locator("[data-node]").evaluate_all("ns=>ns.map(n=>n.dataset.node)")) == set(NODES),
            "unexpected mobile topology")
    for key, title in NODES.items():
        node = diagram.locator(f"[data-node='{key}']")
        if key == "bus":
            node = node.locator(".rv7-monitor-hub-core")
        node.tap()
        if key in ("grid", "battery", "load"):
            page.get_by_role("button", name="Деталі · "+title, exact=True).tap()
        panel = page.locator(".rv7-dialog-root .rv7-panel")
        require(panel.locator(".rv7-panel-header h2").inner_text() == title, "wrong dialog "+key)
        close = panel.get_by_role("button", name="Закрити деталі", exact=True)
        require(close.evaluate("""b=>{const r=b.getBoundingClientRect();
            return r.top>=0&&r.bottom<=innerHeight&&r.left>=0&&r.right<=innerWidth}"""), "close offscreen "+key)
        close.tap()
        panel.wait_for(state="detached")
        require(page.evaluate("()=>!document.querySelector('.layout').inert"), "page remains locked")
        record("MOBILE_DIALOG", dict(node=key, closed=True))


def actions(page, route, responses, record):
    def selected(path):
        return [r for r in responses if r.status == 200 and urlsplit(r.url).path == path]
    snapshots = [r.json() for r in selected(API)]
    require(snapshots, "no snapshot")
    if route == "overview":
        dom = page.evaluate(DOM)
        matched = [d for d in snapshots if (d.get("paired_snapshot") or {}).get("batch_id") == dom["batch"]]
        require(matched and dom["batch"], "no matching pair")
        check_dom(dom, matched[-1])
        record("MOBILE_PAIR", dict(batch=dom["batch"], mppt=3, kpi=4, flows=7))
        tap_nodes(page, record)
    else:
        devices = {d["slot_no"]: d["device_key"] for d in snapshots[-1]["devices"]}
        require(len(snapshots[-1]["devices"]) == 2 and len(selected(ALIGNED)) == 1, "unexpected inputs")
        compare(page, selected(ALIGNED)[0].json(), devices, record)
        require(len(selected(ALIGNED)) == 1, "repeated aligned read")
        record("COMPARISON_READS", dict(aligned=1))

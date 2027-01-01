"""V173 numerical checks for operator and isolated Chromium runs. No replay of browser requests."""
import csv
from datetime import datetime, timezone
from decimal import Decimal as D
from time import monotonic
from urllib.parse import parse_qs, urlsplit

SCOPES = ("native_branch_sum", "master_external_ct")
POWER = ("pv", "load", "battery", "grid", "generator")
HISTORY = "/api/v1/parallel/site-history"
ROLLUP = "/api/v1/parallel/site-rollup"


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def micros(text):
    delta = datetime.fromisoformat(text.replace("Z","+00:00")) - datetime(1970,1,1,tzinfo=timezone.utc)
    return (delta.days*86400+delta.seconds)*1000000+delta.microseconds


def decimal(x):
    if x is None or x == "":
        return None
    n = D(str(x))
    require(n.is_finite(), "nonfinite CSV value")
    return n


def download_rows(page, button):
    with page.expect_download(timeout=12000) as saved:
        button.click()
    try:
        with saved.value.path().open(encoding="utf-8-sig",newline="") as f:
            return list(csv.DictReader(f))
    finally:
        saved.value.delete()


def history_parity(reports, scope, rows, series):
    require(scope in SCOPES and reports, "missing V2 responses")
    expected = {}
    points = {k: [] for k in POWER}
    start = cursor = micros(reports[0]["start"])
    signature = reports[0]["source_signature"]
    empty = zero = 0
    for report in reports:
        require(micros(report["start"])==cursor and report["source_signature"]==signature
                and report["generator_source"]=="master_only"
                and report["method"]=="site_common_utc5_barrier_v2", "range break or changed source")
        scenario = report["scenarios"][scope]
        require(scenario["grid_source"]==scope, "wrong grid scope")
        for bucket in scenario["buckets"]:
            a,b = micros(bucket["start"]),micros(bucket["end"])
            require(cursor==a and a<b==min((a//300000000+1)*300000000,micros(report["end"]))
                    and decimal(bucket["expected_seconds"])==D(b-a)/1000000,"invalid bucket boundary")
            cursor=b
            cutoff=bucket.get("snapshot_cutoff_utc") or report.get("source_cutoff_utc")
            for ch in POWER:
                data = bucket["channels"][ch]
                mean = decimal(data["mean_kw"])
                require((mean is not None)==(bucket["state"]=="full"), "gap treated as power")
                zero += int(mean==0)
                empty += int(mean is None)
                points[ch].append(((a+b)//2-start,mean))
                expected[a,b,ch]=(bucket["state"],bucket.get("history_origin","raw"),
                    micros(cutoff) if cutoff else None,decimal(bucket["covered_seconds"]),
                    decimal(bucket["expected_seconds"]),mean,*[decimal(data[k]) for k in
                    ("covered_min_kw","covered_max_kw","positive_kwh","negative_kwh")])
        require(cursor==micros(report["end"]), "incomplete API axis")
    require(len(rows)==len(expected)>0, "CSV row count mismatch")
    for r in rows:
        key=micros(r["start_utc"]),micros(r["end_utc"]),r["channel"]
        require((r["grid_scope"],r["generator_scope"],r["method"],r["source_signature"])==
                (scope,"master_only",reports[0]["method"],signature), "CSV source mismatch")
        values=(r["state"],r["history_origin"],micros(r["snapshot_cutoff_utc"]) if r["snapshot_cutoff_utc"] else None,
                *[decimal(r[k]) for k in ("covered_seconds","expected_seconds","mean_kw","covered_min_kw",
                                         "covered_max_kw","positive_kwh","negative_kwh")])
        require(expected.pop(key,None)==values, f"CSV mismatch {key}")
    for ch in POWER:
        line=series[ch]
        require(len(line)==len(points[ch]), "chart point count "+ch)
        for (x,y),(offset,v) in zip(line,points[ch]):
            require(x==offset and ((v is None and y is None) or
                    (v is not None and y is not None and float(v)==y)), f"chart mismatch {ch} {offset}")
    return dict(scope=scope,rows=len(rows),zeros=zero,missing=empty,requests=len(reports))


def verify_history(page, responses, scope):
    button=page.get_by_role("button", name="CSV потужностей V2", exact=True)
    page.locator(".trend-card.trend-generator .product-timeseries").wait_for(timeout=25000)
    page.wait_for_function("""()=>[...document.querySelectorAll('.full-trends button')].some(
        b=>b.textContent==='CSV потужностей V2'&&!b.disabled)""",timeout=20000)
    rows=download_rows(page,button)
    reports=[r.json() for r in responses if r.status==200 and urlsplit(r.url).path==HISTORY]
    reports=sorted([r for r in reports if r.get("scenarios")],key=lambda r:micros(r["start"]))
    series={}
    for ch,label in zip(POWER,("Сонячна генерація","Навантаження","Потужність АКБ","Обмін із мережею","Генератор · MASTER")):
        card=page.locator(".full-trends .trend-card").filter(has=page.get_by_role("heading",name=label,exact=True))
        graph=card.locator(".product-echarts[data-engine=echarts]")
        graph.wait_for(state="attached")
        series[ch]=graph.evaluate("""g=>g.chartInstance().getOption().series.find(s=>s.id==='line-0').data""")
        archive=card.get_by_role("button",name="Відкрити в архіві")
        require(archive.is_enabled() and "той самий метод V2" in (archive.get_attribute("title") or ""),"V2 archive action must preserve method, not masquerade as a local reading")
    return history_parity(reports,scope,rows,series)


def rollup_parity(data,scope,rows,labels):
    scenario=data["scenarios"][scope]
    require(scope in SCOPES and scenario["state"]=="estimated" and data["period"]=="day"
            and micros(data["last"])==micros(data["period_end"]),"closed day unavailable")
    keys=["incoming_kwh","outgoing_kwh","residual_kwh","pv.positive_kwh","load.positive_kwh",
          "grid.positive_kwh","grid.negative_kwh","battery.negative_kwh","battery.positive_kwh",
          "generator.positive_kwh","generator.negative_kwh"]
    expected={}
    for k in keys:
        if "." in k:
            ch,direction=k.split(".")
            expected[k]=decimal(scenario["totals"][ch][direction])
        else:
            expected[k]=decimal(scenario[k])
    require(len(labels)==len(keys),"rollup card count")
    for k,text in zip(keys,labels):
        shown="".join(text.split()).replace(",",".").replace("−","-")
        require(shown.endswith("кВт·год") and abs(D(shown[:-7])-expected[k])<=D(".000501"),"rollup UI "+k)
    days={d["date"]:d for d in scenario["days"]}
    require(list(days)==[data["date"]] and len(scenario["days"])==1,"wrong day coverage")
    require(len(rows)==len(days)+len(keys),"rollup CSV length")
    for row in rows:
        require(row["grid_scope"]==scope and row["source_signature"]==data["source_signature"]
                and row["method"]==data["method"] and row["generator_scope"]=="master_only"
                and row["period"]==data["period"], "rollup CSV identity")
        if row["type"]=="total":
            require(row["date"]==data["date"] and micros(row["start_utc"])==micros(data["first"])
                and micros(row["end_utc"])==micros(data["last"])
                and decimal(row["covered_seconds"])==decimal(scenario["covered_seconds"])
                and decimal(row["elapsed_seconds"])==decimal(data["elapsed_seconds"])
                and expected.pop(row["channel"])==decimal(row["value_kwh"]), "rollup CSV total")
        else:
            day=days.pop(row["date"])
            require(row["type"]=="coverage" and row["day_state"]==day["state"] and
                    all((micros(row[k]) if row[k] else None)==(micros(day[k]) if day.get(k) else None)
                        for k in ("data_end_utc","snapshot_utc")) and
                    all(decimal(row[k])==decimal(day[k]) for k in ("covered_seconds","elapsed_seconds")),
                    "rollup CSV coverage")
    require(not days and not expected,"rollup CSV omitted key")
    return dict(scope=scope,metrics=len(keys),rows=len(rows))


def rollups(page,day,record):
    box=page.locator(".parallel-energy-balance")
    box.locator("summary").first.click()
    box.locator("input[type=date]").first.fill(day)
    for scope in SCOPES:
        box.get_by_label("Джерело енергобалансу").select_option(scope)
        with page.expect_response(lambda r:urlsplit(r.url).path==ROLLUP, timeout=15000) as resp:
            box.get_by_role("button",name="Розрахувати баланс",exact=True).click()
        data=resp.value.json()
        require(data["date"]==day,"wrong selected rollup day")
        rows=download_rows(page,box.get_by_role("button",name="CSV · баланс V2",exact=True))
        record("ROLLUP_PARITY",rollup_parity(data,scope,rows,box.locator(".weather-stat strong").all_text_contents()))


def plot_timing(page,hours,since,record):
    """Use the document clock for both chart readiness and resource timing."""
    handle=page.wait_for_function("""([hours,since])=>{
        const r=window.RakursProductCharts?.getRange();
        if(!r||r.end-r.start!==hours*3600000)return false;
        const plots=[...document.querySelectorAll('.full-trends .trend-card:not(.trend-generator) .product-echarts[data-engine=echarts]')];
        if(plots.length!==5||!plots.every(g=>g.chartInstance()&&g.getClientRects().length))return false;
        const ready=performance.now(),spans=[];
        for(const entry of performance.getEntriesByType('resource')){
            if(entry.startTime<since||entry.responseEnd<=0)continue;
            const url=new URL(entry.name);
            if(url.pathname==='/api/v1/history/range'&&url.searchParams.get('method')==='aligned-v1'
                &&url.searchParams.get('net')==='1')spans.push([entry.startTime,entry.responseEnd]);
        }
        return {since,ready,spans};
    }""",arg=[hours,since],timeout=30000)
    try:
        result=handle.json_value()
    finally:
        handle.dispose()
    record("FIVE_CHARTS_READY",dict(hours=hours,**timing_summary(**result)))


def timing_summary(since,ready,spans):
    # The wall span includes idle periods. Sum of request durations double
    # counts concurrent work, so use the union to expose the gaps instead.
    summary=dict(total_ms=round(ready-since),resources=len(spans))
    if not spans:
        return summary
    spans=sorted(spans)
    first=last=spans[0][0]
    gaps=0
    for a,b in spans:
        require(since<=a<=b<=ready,"invalid resource clock")
        gaps+=max(0,a-last)
        last=max(last,b)
    return dict(**summary,before_history_ms=round(first-since),
                history_span_ms=round(last-first),idle_in_span_ms=round(gaps),
                after_history_ms=round(ready-last))


def trend_controls(page,responses,record,nav_start,windows_only=False):
    section=page.locator(".full-trends")
    picker=page.get_by_label("Джерело історії потужності")
    charts=section.locator(".trend-card .product-echarts[data-engine=echarts]")
    def ready(hours,t):
        charts.first.wait_for(timeout=30000)
        page.wait_for_function("""h=>{const r=RakursProductCharts.getRange();return r&&r.end-r.start===h*3600000&&
          document.querySelectorAll('.full-trends .trend-card .product-echarts[data-engine=echarts]').length>=4}""",
          arg=hours,timeout=25000)
        record("TRENDS_READY",dict(hours=hours,includes_initial_settle=hours==24,ms=round((monotonic()-t)*1000),charts=charts.count()))
        if windows_only:
            verify_windows(page,responses,hours,record)
    ready(24,nav_start)
    if windows_only:
        for hours,label in ((72,"3 доби"),(168,"7 діб")):
            old=charts.first.element_handle()
            responses.clear()
            start_mark=page.evaluate("performance.now()")
            t=monotonic()
            section.get_by_role("button",name=label,exact=True).click()
            old.wait_for_element_state("hidden")
            plot_timing(page,hours,start_mark,record)
            ready(hours,t)
        return
    for scope in SCOPES:
        responses.clear()
        old=charts.first.element_handle()
        picker.select_option(scope)
        old.wait_for_element_state("hidden")
        record("HISTORY_PARITY",verify_history(page,responses,scope))
        graph=charts.first
        graph.focus()
        page.keyboard.press("Home")
        stamps=charts.evaluate_all("xs=>xs.map(e=>e.dataset.stamp)")
        require(len(stamps)>=5 and stamps[0] and len(set(stamps))==1, "linked cursor")
        graph.evaluate("g=>g.chartInstance().dispatchAction({type:'dataZoom',start:25,end:75})")
        page.wait_for_function("""()=>[...document.querySelectorAll('.full-trends .trend-card .product-echarts')].every(
            g=>{const z=g.chartInstance()?.getOption()?.dataZoom?.[0];return z&&Math.abs(z.start-25)<.001&&Math.abs(z.end-75)<.001})""")
        graph.get_by_role("button",name="Скинути масштаб",exact=True).click()
        require(graph.evaluate("g=>g.chartInstance().getOption().dataZoom[0].start===0"),"zoom reset")
        if scope==SCOPES[0]:
            graph.get_by_role("button",name="Повноекранний графік",exact=True).click()
            leave=graph.get_by_role("button",name="Вийти з повноекранного графіка",exact=True)
            leave.wait_for()
            require(graph.evaluate("el=>document.fullscreenElement===el"),"chart fullscreen")
            leave.click()
            page.wait_for_function("()=>!document.fullscreenElement")
            record("FULLSCREEN",dict(restored=True))
        series=page.get_by_label("Вибір графіків енергосистеми")
        for option,count in (("generator",1),("battery",2),("network",1),("load",1),("solar",1),("all",6)):
            series.select_option(option)
            require(section.locator(".trend-card:visible").count()==count,"filter "+option)
        record("CHART_CONTROLS",dict(scope=scope,cursor=True,zoom=True,filters=6))
    require(section.get_by_role("button",name="3 доби",exact=True).count()==0 and section.get_by_role("button",name="7 діб",exact=True).count()==0,"V2 does not offer unsupported long presets")
    picker.select_option("legacy")
    ready(24,monotonic())
    t=monotonic()
    section.get_by_role("button",name="3 доби",exact=True).click()
    ready(72,t)
    t=monotonic()
    old=charts.first.element_handle()
    section.get_by_role("button",name="7 діб",exact=True).click()
    old.wait_for_element_state("hidden")
    ready(168,t)


def inventory(page):
    # No values from inputs, query strings, HTML or account details.
    return page.locator("#content").evaluate(r"""root=>Array.from(
      root.querySelectorAll('button,select,input:not([type=hidden]):not([type=password]),summary,a[href],[role=button],[role=tab]'),
      (el,index)=>({index,tag:el.localName,role:el.getAttribute('role'),type:el.type||null,
        label:(el.getAttribute('aria-label')||el.title||(['BUTTON','SUMMARY','A'].includes(el.tagName)?el.textContent:'')||'')
          .replace(/\s+/g,' ').trim().slice(0,100),
        visible:!!el.getClientRects().length&&getComputedStyle(el).visibility!=='hidden',
        disabled:el.matches(':disabled,[aria-disabled=true]')}))""")


def actions(page,route,day,responses,record,nav_start,windows_only=False):
    if route=="overview":
        overview_controls(page,record)
    elif route=="events":
        event_controls(page,record)
    elif route in ("settings","system"):
        config_controls(page,route,record)
    elif route=="parallel":
        rollups(page,day,record)
    elif route=="trends":
        trend_controls(page,responses,record,nav_start,windows_only)
    elif route in ("battery","pv"):
        prefix="battery" if route=="battery" else "solar"
        tabs=page.locator("."+prefix+"-tabs")
        names=(["BMS","Енергетика","Усі параметри","Огляд і комірки"] if route=="battery"
               else ["MPPT і параметри","Огляд"])
        for name in names:
            button=tabs.get_by_role("button",name=name,exact=True)
            button.click()
            panel=page.locator("#"+button.get_attribute("aria-controls"))
            require(button.get_attribute("aria-pressed")=="true" and not panel.evaluate("p=>p.hidden")
                    and page.locator("."+prefix+"-pane:not([hidden])").count()==1,"tab "+name)
        record("TABS",dict(checked=names))
    elif route in ("modbus","registers"):
        modbus=route=="modbus"
        table=page.locator(".modbus-table tbody tr" if modbus else ".register-row")
        bar=page.locator(".engineering-pagination:visible").last
        def first():
            return table.first.locator("td").nth(2 if modbus else 0).inner_text()
        anchor=first()
        bar.get_by_role("button",name="Далі",exact=True).click()
        require(first()!=anchor,"pagination did not advance")
        bar.get_by_role("button",name="Назад",exact=True).click()
        require(first()==anchor,"pagination did not restore first row")
        search=page.get_by_label("Пошук Modbus" if modbus else "Пошук у звірці регістрів",exact=True)
        search.fill("586")
        require("586" in first(),"register search")
        if not modbus:
            page.get_by_label("Джерело адреси").select_option("both")
            require("586" in first() and "Два джерела" in table.first.inner_text(),"register origin")
        record("REGISTER_SEARCH",dict(paging=True,address=586,rows=table.count(),origin_filter=not modbus))
    elif route=="archive":
        box=page.locator(".archive-workbench")
        def bounds():
            return box.locator("input[type=datetime-local]").evaluate_all("xs=>xs.map(e=>e.value)")
        initial=bounds()
        box.get_by_role("button",name="Попередній період").click()
        require(len(initial)>=2 and bounds()!=initial,"archive period unchanged")
        box.get_by_role("button",name="Наступний період").click()
        require(bounds()==initial,"archive period reset")
        box.locator(".archive-series-summary > div").first.wait_for()
        record("ARCHIVE_PERIOD",dict(restored=True))
    elif route=="history":
        picker=page.get_by_label("Період історії")
        picker.select_option("6")
        page.wait_for_function("()=>{const r=RakursProductCharts.getRange();return r&&r.end-r.start===21600000}")
        require(picker.input_value()=="6","history range")
        record("HISTORY_PERIOD",dict(hours=6))
    elif route=="inverter":
        panel=page.locator(".product-equipment-history")
        if panel.get_attribute("open") is None:
            panel.locator("summary").first.click()
        picker=panel.get_by_label("Показник обладнання",exact=True)
        picker.select_option("output_frequency")
        require(picker.input_value()=="output_frequency","inverter metric")
        panel.locator(".product-echarts").first.scroll_into_view_if_needed(timeout=15000)
        panel.locator(".product-echarts[data-engine=echarts]").first.wait_for(timeout=15000)
        record("METRIC_PICKER",dict(metric=picker.input_value()))
    elif route=="load":
        panel=page.locator(".load-profile")
        panel.get_by_role("button",name="Макс. 5-хв середнє").click()
        require(panel.get_by_role("button",name="Відкрити в архіві").is_disabled()
                and panel.locator(".load-hour").count()==168,"load weekly grid or raw link")
        record("LOAD_PEAK",dict(weekly_cells=168,raw_link_disabled=True))
    elif route=="grid":
        panel=page.locator(".grid-day")
        panel.get_by_role("button",name="Найбільша різниця між фазами").click()
        require(panel.locator(".grid-voltage").count()>=3 and panel.locator(".grid-selected").first.is_visible(),
                "grid phase selection")
        record("GRID_PHASES",dict(selection="max_spread"))


def overview_controls(page,record):
    for key,title in (("grid","Мережа"),("load","Офіс"),("battery","Акумулятор")):
        node=page.locator(f".rv7-desktop [data-node='{key}']")
        if key=="load":
            node.press("Enter")
        else:
            node.click()
        dialog=page.locator(".rv7-dialog-root .rv7-panel")
        dialog.get_by_role("heading",name=title,exact=True).wait_for()
        close=dialog.get_by_role("button",name="Закрити деталі",exact=True)
        require(close.evaluate("b=>{const r=b.getBoundingClientRect();return r.top>=0&&r.bottom<=innerHeight}"),
                "dialog close outside viewport")
        if key=="load":
            page.keyboard.press("Escape")
        else:
            close.click()
        dialog.wait_for(state="detached")
        require(page.evaluate("()=>!document.querySelector('.layout').inert"),"background remains locked")
        record("OVERVIEW_DIALOG",dict(node=key,closed=True))


def event_controls(page,record):
    bar=page.locator(".event-filter")
    device=bar.get_by_label("Пристрій подій")
    require(device.locator("option").count()==3,"expected two event devices")
    selection={}
    for label,value in (("Період подій","24"),("Важливість подій","warning"),
                        ("Пристрій подій",device.locator("option").nth(1).get_attribute("value")),
                        ("Пристрій подій",device.locator("option").nth(2).get_attribute("value"))):
        with page.expect_response(lambda r:urlsplit(r.url).path=="/api/v1/events") as response:
            bar.get_by_label(label,exact=True).select_option(value)
        resp=response.value
        require(resp.status==200,"events API")
        query=parse_qs(urlsplit(resp.url).query)
        if label=="Важливість подій":
            selection["severity"]="warning"
        if label=="Пристрій подій":
            selection["device"]=value
        require(query.get("offset")==["0"] and all(query.get(k)==[v] for k,v in selection.items())
                and micros(query["end"][0])-micros(query["start"][0])==86400000000,"event filter query")
        payload=resp.json()
        rows=payload["events"]
        if "severity" in selection:
            require(all(r["severity"].lower() in ("warn","warning") for r in rows),"wrong event severity")
        require(all(r["device_key"]==selection["device"] for r in rows if "device" in selection),
                "events from wrong device")
        page.wait_for_function("""n=>document.querySelector('.event-filter').parentElement
            .querySelectorAll('.events-list .event-row').length===n""",arg=len(rows))
        panel=bar.locator("..")
        if not rows:
            panel.get_by_text("Подій обладнання поки немає",exact=True).wait_for()
        words={"error":"аварія","critical":"аварія","alarm":"аварія","warning":"попередження",
               "warn":"попередження","info":"інформація"}
        require(panel.locator(".event-severity").all_text_contents()==[
            words.get(str(row.get("severity") or "info").lower(),str(row.get("severity")).lower())
            for row in rows],"event severity")
        require(bar.get_by_role("button",name="Назад").is_disabled() and
                bar.get_by_role("button",name="Далі").is_enabled()==bool(payload.get("has_more")),
                "event paging")
        record("EVENT_FILTER",dict(filter=label,rows=len(rows)))


def config_controls(page,route,record):
    if route=="settings":
        cards=page.locator(".settings-inverter-card")
        require(cards.count()>=2,"two configured device cards")
        for container,target in ((cards.nth(0),".settings-fields"),(cards.nth(1),".settings-fields"),
                                 (page.locator(".settings-instructions"),".shared-bus-rules")):
            button=container.locator("summary").first
            body=container.locator(target).first
            require(body.is_hidden(),"expected closed panel")
            button.click()
            body.wait_for(state="visible")
            button.click()
            body.wait_for(state="hidden")
        record("CONFIG_DISCLOSURES",dict(cards=2,instructions=True))
    else:
        require(page.locator(".system-device-grid .product-phase-card").count()==2,"device health count")
        box=page.locator(".capture-review")
        picker=box.locator("select").first
        require(picker.locator("option").count()==2,"two eligible devices required")
        original=picker.input_value()
        for index in (1,0):
            picker.select_option(index=index)
            require((picker.input_value()==original)==(index==0)
                    and not box.locator(".capture-review-result").inner_text().strip(),"review selector")
        record("SYSTEM_DEVICES",dict(restored=True,review_submitted=False))


ALIGNED="/api/v1/history/range"
PLOTS=("load","battery","grid","pv","soc")


def check_axis(reports,start,end,lines):
    step=300000000
    require(reports and start<end,"no aligned responses")
    origin=cursor=start
    signature=reports[0]["source_signature"]
    count=missing=zeros=0
    for i,report in enumerate(reports):
        last=micros(report["last"])
        require(report["history_grid"]=="utc5_clipped_v1" and report["source_signature"]==signature
                and micros(report["first"])==cursor and (not i or cursor%step==0)
                and cursor<last<=min(end,cursor+25*3600000000),"invalid archive seam")
        for b in report["buckets"]:
            if report.get("bucket_format")=="common-compact-v1":
                require(len(b) in (27,28),"unknown compact row")
                a,z=micros(b[0]),micros(b[1])
                values=[b[j] for j in (7,10,13,16,19)]
            else:
                a,z=micros(b["start"]),micros(b["end"])
                values=[b["channels"][k]["mean_kw"] for k in PLOTS[:-1]]+[b["aligned_values"]["soc"]]
            require(cursor==a and z==min((a//step+1)*step,end) and z<=last,"split, missing or duplicate bucket")
            for key,value in zip(PLOTS,values):
                x,y=lines[key][count]
                require(x==(a+z)//2-origin and (y is None if value is None else y==float(decimal(value))),
                        f"aligned chart mismatch {key} {count}")
                missing+=int(y is None)
                zeros+=int(y==0)
            cursor=z
            count+=1
        require(cursor==last,"incomplete chunk")
    require(cursor==end and all(len(lines[k])==count for k in PLOTS),"chart coverage")
    return dict(chunks=len(reports),buckets=count,series=len(PLOTS),missing=missing,zeros=zeros)


def verify_windows(page,responses,hours,record):
    requests=sorted(responses,key=lambda r:parse_qs(urlsplit(r.url).query)["start"][0])
    require(len(requests)==hours//24,"unexpected number of aligned requests")
    bounds=page.evaluate("RakursProductCharts.getRange()")
    graphs=page.locator(".full-trends .trend-card:not(.trend-generator) .product-echarts[data-engine=echarts]")
    graphs.nth(4).wait_for(timeout=12000)
    raw=graphs.evaluate_all("""xs=>xs.map(g=>g.chartInstance().getOption().series.find(s=>s.id==='line-0').data)""")
    require(len(raw)==5,"expected all five charts")
    lines=dict(zip(("pv","load","soc","grid","battery"),raw))
    reports=[]
    times=[]
    for response in requests:
        query=parse_qs(urlsplit(response.url).query)
        data=response.json()
        require(response.status==200 and query["grid"]==["utc5"] and
                all(micros(query[k][0])==micros(data[v]) for k,v in (("start","first"),("end","last"))),
                "archive response clipped or wrong grid")
        reports.append(data)
        times.append(round(response.request.timing["responseEnd"]))
    result=check_axis(reports,bounds["start"]*1000,bounds["end"]*1000,lines)
    contract=all(r.get("generator_history")=="verified_master_full_interval_v1" and r.get("generator_source")=="master_only" for r in reports)
    expected_gen=[]
    if contract:
        for report in reports:
            for b in report["buckets"]:
                if report.get("bucket_format")=="common-compact-v1":
                    require(len(b)==28,"missing GEN compact column")
                    a,z,v=micros(b[0]),micros(b[1]),decimal(b[27])
                else:
                    a,z,v=micros(b["start"]),micros(b["end"]),decimal(b["generator_mean_kw"])
                expected_gen.append(((a+z)//2-bounds["start"]*1000,v))
    gen=page.locator(".full-trends .trend-generator .product-echarts[data-engine=echarts]")
    if any(v is not None for _,v in expected_gen):
        gen.wait_for(timeout=12000)
        actual=gen.evaluate("g=>g.chartInstance().getOption().series.find(s=>s.id==='line-0').data")
        require(len(actual)==len(expected_gen),"GEN row count")
        require(all(x==a and (y is None if v is None else y==float(v)) for (x,y),(a,v) in zip(actual,expected_gen)),"GEN aligned values")
    else:
        require(gen.count()==0,"GEN graph without numeric source")
    record("ALIGNED_PARITY",dict(hours=hours,request_ms=times,gen_contract=contract,**result))

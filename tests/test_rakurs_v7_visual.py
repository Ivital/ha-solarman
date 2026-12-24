#!/usr/bin/env python3
"""Real Chromium screenshot + interaction acceptance for Rakurs V7.
Never connects to production or to any inverter. Fixture data is explicitly labeled.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

if __name__ == '__main__':
    from playwright.sync_api import sync_playwright
    from PIL import Image, ImageStat

    HERE = Path(__file__).resolve().parent
    FIXTURE = (HERE / "rakurs_v7_preview.html").as_uri()
    OUT = Path(os.environ.get("RAKURS_V7_SCREENSHOTS", "artifacts/rakurs-v7")).resolve()
    OUT.mkdir(parents=True, exist_ok=True)

    CASES = [
        ("phone360", 360, 780),
        ("phone390", 390, 844),
        ("phone412", 412, 915),
        ("tablet768", 768, 1024),
        ("desktop1366", 1366, 768),
        ("desktop1920", 1920, 1080),
    ]
    report = []


    def verify_looks_nonblank(path: Path) -> None:
        im = Image.open(path).convert("RGB")
        stats = ImageStat.Stat(im)
        # Pixel-based smoke test, not a substitute for human visual review.
        if min(stats.stddev) < 8:
            raise AssertionError(f"Blank or monochrome browser screenshot: {path}")


    def ready(page) -> None:
        page.wait_for_selector(".rv7 [data-node='pv1']", state="attached", timeout=20000)
        page.wait_for_function(
            "() => !!document.querySelector('.rv7-echarts[data-engine=echarts]')",
            timeout=20000
        )
        page.evaluate("() => document.fonts.ready")


    def assert_no_horizontal_overflow(page, case: str) -> None:
        metrics = page.evaluate("""() => ({
          inner: window.innerWidth,
          scroll: document.documentElement.scrollWidth,
          content: document.querySelector('.rv7').getBoundingClientRect().width,
          right: document.querySelector('.rv7').getBoundingClientRect().right
        })""")
        if metrics["scroll"] > metrics["inner"] + 2:
            raise AssertionError(f"Horizontal overflow {case}: {metrics}")
        if metrics["right"] > metrics["inner"] + 2:
            raise AssertionError(f"Dashboard outside viewport {case}: {metrics}")


    def assert_direction_markers(board) -> None:
        # Check the rendered chevron orientation against the actual path tangent,
        # rather than trusting the direction attribute alone.
        issues = board.evaluate("""svg=>{
          const issues=[];
          for(const track of svg.querySelectorAll('[data-motion]')){
            const id=track.dataset.motion,dir=track.dataset.direction;
            const group=svg.querySelector('[data-arrow="'+id+'"]');
            if(!group||group.dataset.direction!==dir){issues.push(id+' missing direction');continue;}
            const len=track.getTotalLength(),paths=[...group.querySelectorAll('path')];
            if(paths.length!==(len>=160?2:1))issues.push(id+' count');
            for(const arrow of paths){
              const at=len*Number(arrow.dataset.position),a=track.getPointAtLength(Math.max(0,at-2)),b=track.getPointAtLength(Math.min(len,at+2));
              const m=arrow.transform.baseVal.consolidate().matrix,sign=dir==='reverse'?-1:1;
              const dot=(m.a*(b.x-a.x)+m.b*(b.y-a.y))*sign;
              const style=getComputedStyle(arrow),rect=arrow.getBoundingClientRect();
              if(dot<=0||rect.width<6||rect.height<6||style.fill!=='rgb(255, 255, 255)'||style.stroke!=='rgb(22, 39, 59)'||style.display==='none'||Number(style.opacity)<.99)issues.push(id+' unreadable or reversed');
            }
          }
          for(const group of svg.querySelectorAll('[data-arrow]')){
            if(!svg.querySelector('[data-motion="'+group.dataset.arrow+'"]'))issues.push(group.dataset.arrow+' fabricated');
          }
          return issues;
        }""")
        assert not issues, issues


    def assert_graph_connections(page, mobile: bool) -> None:
        selector = ".rv7-mobile" if mobile else ".rv7-desktop"
        board = page.locator(selector)
        assert board.is_visible(), f"{selector} should be visible"
        assert board.locator("[data-node]").count() == 8
        assert board.locator("[data-flow]").count() == 7
        assert board.locator(".rv7-monitor-art").count() == 7
        assert board.locator("[data-node='pv1'] .rv7-monitor-art").count() == 1
        assert board.locator("[data-node='pv2'] .rv7-monitor-art").count() == 1
        assert board.locator("[data-node='battery'] .rv7-monitor-art").count() == 1
        assert board.locator(".rv7-node-bg").first.evaluate("(el) => getComputedStyle(el).fill") in ("rgba(0, 0, 0, 0)", "transparent")
        # Check actual transformed geometry rather than untransformed local getBBox.
        result = board.evaluate("""svg => {
          const nodes=[...svg.querySelectorAll('[data-node]')];
          const wires=[...svg.querySelectorAll('[data-flow]')];
          const edges={pv1:['pv1','inv1'],pv2:['pv2','inv2'],inv1:['inv1','bus'],
                       inv2:['inv2','bus'],load:['bus','load'],battery:['bus','battery'],grid:['bus','grid']};
          const bounds=svg.getBoundingClientRect(), issues=[];
          const rect=id=>svg.querySelector('[data-node="'+id+'"] '+(id==='bus'?'.rv7-monitor-hub':'.rv7-monitor-art')).getBoundingClientRect();
          const screen=p=>p.matrixTransform(svg.getScreenCTM());
          const distance=(p,r)=>Math.hypot(Math.max(r.left-p.x,0,p.x-r.right),Math.max(r.top-p.y,0,p.y-r.bottom));
          for(const wire of wires){
            const id=wire.getAttribute('data-flow'),pair=edges[id],len=wire.getTotalLength();
            if(!pair||!len){issues.push(id+' invalid');continue;}
            if(distance(screen(wire.getPointAtLength(0)),rect(pair[0]))>8)issues.push(id+' source gap');
            if(distance(screen(wire.getPointAtLength(len)),rect(pair[1]))>8)issues.push(id+' destination gap');
            for(const n of nodes){
              const other=n.getAttribute('data-node');
              if(pair.includes(other))continue;
              const art=rect(other);
              for(let i=1;i<100;i++){
                const p=screen(wire.getPointAtLength(len*i/100));
                if(p.x>art.left+2&&p.x<art.right-2&&p.y>art.top+2&&p.y<art.bottom-2){issues.push(id+' crosses '+other);break;}
              }
            }
          }
          for(const n of nodes){
            const r=n.getBoundingClientRect();
            if(r.left<bounds.left-3||r.right>bounds.right+3||r.top<bounds.top-3||r.bottom>bounds.bottom+3)issues.push(n.getAttribute('data-node')+' clipped');
          }
          return {nodes:nodes.map(x=>x.getAttribute('data-node')),edges:wires.map(x=>x.getAttribute('data-flow')),issues};
        }""")
        assert set(result["nodes"]) == {"pv1", "pv2", "inv1", "inv2", "bus", "load", "battery", "grid"}
        assert set(result["edges"]) == {"pv1","pv2","inv1","inv2","load","battery","grid"}
        assert not result["issues"], result["issues"]
        assert board.locator("[data-flow='pv1'].is-active").count() == 1
        assert board.locator("[data-flow='pv2'].is-active").count() == 1
        assert board.locator("[data-flow='grid'].is-idle").count() == 1
        assert_direction_markers(board)




    with sync_playwright() as p:
        executable = os.environ.get("CHROMIUM_PATH")
        browser = p.chromium.launch(
            headless=True,
            executable_path=executable or None,
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )
        try:
            for name, width, height in CASES:
                for theme in ("light", "dark"):
                    context = browser.new_context(
                        viewport={"width": width, "height": height},
                        device_scale_factor=1,
                        locale="uk-UA",
                        color_scheme=theme,
                        reduced_motion="reduce",
                    )
                    page = context.new_page()
                    errors = []
                    page.on("pageerror", lambda exc: errors.append(str(exc)))
                    page.goto(FIXTURE + "?theme=" + theme, wait_until="load")
                    ready(page)
                    assert_no_horizontal_overflow(page, f"{name}/{theme}")
                    assert_graph_connections(page, width <= 600)
                    assert "Архів" in page.locator(".rv7-pill").first.inner_text()
                    assert "Онлайн" not in page.locator(".rv7-top").inner_text()
                    assert page.locator(".rv7 [data-node='pv1']").count() == 2
                    assert page.locator(".rv7-engineering-section[open]").count() == 0
                    assert page.locator(".rv7-warnings").count() == 0
                    assert "Що саме потребує перевірки" not in page.locator(".rv7:not(.overview-engineering-host)").inner_text()
                    image = OUT / f"{name}_{theme}_viewport.png"
                    page.screenshot(path=str(image), full_page=False, animations="disabled")
                    verify_looks_nonblank(image)
                    full = OUT / f"{name}_{theme}_full.png"
                    page.screenshot(path=str(full), full_page=True, animations="disabled")
                    verify_looks_nonblank(full)
                    if errors:
                        raise AssertionError(f"Page errors {name}/{theme}: {errors}")
                    report.append({"case": name, "theme": theme, "viewport": [width, height],
                                   "viewport_image": image.name, "full_image": full.name,
                                   "overflow": False, "page_errors": 0})
                    standard_paths = page.locator((".rv7-mobile" if width <= 600 else ".rv7-desktop") + " [data-flow]").evaluate_all("(els)=>els.map(e=>e.getAttribute('d'))")
                    page.get_by_role("button",name="Голограма",exact=True).click()
                    assert_graph_connections(page,width <= 600)
                    assert_no_horizontal_overflow(page, f"{name}/{theme}/holo")
                    holo_paths = page.locator((".rv7-mobile" if width <= 600 else ".rv7-desktop") + " [data-flow]").evaluate_all("(els)=>els.map(e=>e.getAttribute('d'))")
                    assert standard_paths != holo_paths
                    holo = OUT / f"{name}_{theme}_holo.png"
                    page.screenshot(path=str(holo),full_page=True,animations="disabled")
                    verify_looks_nonblank(holo)
                    report[-1]["holo_image"] = holo.name
                    page.get_by_role("button",name="Основний",exact=True).click()
                    assert_graph_connections(page,width <= 600)
                    assert not errors, errors
                    context.close()
                    print(f"V7_CHROMIUM_{name.upper()}_{theme.upper()}_BOTH_LAYOUTS=PASS")

            mobile = browser.new_context(
                viewport={"width": 390, "height": 844},
                locale="uk-UA", reduced_motion="reduce"
            )
            page = mobile.new_page()
            page.goto(FIXTURE, wait_until="load")
            ready(page)

            # Interactivity is exercised by actual browser click and keyboard events.
            pv = page.locator(".rv7-mobile [data-node='pv1']")
            pv.click()
            sheet = page.locator(".rv7-panel")
            assert sheet.is_visible()
            assert "Deye №1" in sheet.inner_text()
            page.keyboard.press("Escape")
            assert page.locator(".rv7-panel").count() == 0
            print("V7_BROWSER_NODE_DETAILS_ESCAPE=PASS")
            battery=page.locator(".rv7-mobile [data-node='battery']")
            assert battery.get_attribute("data-conflict")=="true"
            assert battery.locator(".rv7-node-conflict").count()==1
            battery.click()
            assert sheet.is_visible()
            assert "SOC двох Deye (не сума)" in sheet.inner_text()
            assert "Deye №1: 72,0 %" in sheet.inner_text()
            assert "Deye №2: 73,8 %" in sheet.inner_text()
            assert "Різниця: 1,8 в. п." in sheet.inner_text()
            page.screenshot(path=str(OUT/"mobile_shared_soc_conflict.png"))
            page.keyboard.press("Escape")
            page.locator("[data-profile=load]").click()
            print("V7_BROWSER_SHARED_SOC_CONFLICT=PASS")

            # Inspect historical playback at a chosen timestamp: do not carry newest PV value.
            first_label = page.locator(".rv7-mobile [data-node='pv1'] .rv7-node-value").text_content()
            assert "5,100 кВт" in first_label, "Dashboard must retain the latest MySQL reading until the user selects an archive time"
            slider = page.locator(".rv7-time-control input[type='range']")
            slider.fill("0")
            page.wait_for_timeout(100)
            after_label = page.locator(".rv7-mobile [data-node='pv1'] .rv7-node-value").text_content()
            assert first_label != after_label, (first_label, after_label)
            assert "Архів" in page.locator(".rv7-card-meta").first.inner_text()
            page.screenshot(path=str(OUT / "mobile_archive_cursor.png"), full_page=True)
            play = page.locator(".rv7-play")
            assert "Відтворити архів" in play.inner_text()
            play.click()
            assert play.get_attribute("aria-pressed") == "true"
            old = page.locator(".rv7-time-control input[type='range']").input_value()
            page.wait_for_timeout(1450)
            advanced = page.locator(".rv7-time-control input[type='range']").input_value()
            assert advanced != old, "Explicit archived playback must move the timestamp"
            page.get_by_role("button", name="Пауза").click()
            assert page.get_by_role("button", name="Відтворити архів").get_attribute("aria-pressed") == "false"
            print("V7_BROWSER_EXPLICIT_ARCHIVE_PLAY_PAUSE=PASS")
            print("V7_BROWSER_HISTORY_CURSOR_UPDATES_SVG=PASS")
            # Verify actual ECharts runtime, two linked grids and an exact point selected by a real click.
            board=page.locator(".rv7-echarts")
            assert board.locator("canvas").count()>=1
            assert board.evaluate("""el=>{const o=echarts.getInstanceByDom(el).getOption();return echarts.version==="6.1.0"&&o.grid.length===2&&o.axisPointer[0].link[0].xAxisIndex==="all"&&o.dataZoom.length===2&&o.series.some(s=>s.id==="pv1"&&s.connectNulls===false)}""")
            assert board.evaluate("""el=>{const o=echarts.getInstanceByDom(el).getOption();const s=o.series.filter(x=>['pv1','pv2','load'].includes(x.id));return s.length===3&&new Set(s.map(x=>x.lineStyle.color)).size===3}""")
            page.locator("[data-profile=soc]").click()
            assert board.evaluate("""el=>{const o=echarts.getInstanceByDom(el).getOption();return o.grid.length===1&&o.yAxis.length===1&&o.yAxis[0].name==="SOC, %"&&o.series.some(s=>s.id==="soc"&&s.yAxisIndex===0)}""")
            page.locator("[data-profile=power]").click()
            assert board.evaluate("""el=>{const o=echarts.getInstanceByDom(el).getOption();return o.grid.length===1&&o.yAxis[0].name==="кВт"&&!o.series.some(s=>s.id==="soc")}""")
            page.locator("[data-profile=load]").click()
            page.locator(".rv7-sample-statistics summary").click()
            assert page.locator(".rv7-sample-table tbody tr").count()>0
            page.locator(".rv7-sample-statistics summary").click()
            print("RAKURS_OVERVIEW_SOC_POWER_AND_SAMPLE_STATISTICS=PASS")
            assert page.locator(".rv7-chart-card .rv7-ranges .rv7-range").evaluate_all("els=>els.every(e=>getComputedStyle(e).whiteSpace==='nowrap')")
            before=board.get_attribute("data-selected")
            pos=board.evaluate("""el=>{const c=echarts.getInstanceByDom(el),o=c.getOption(),points=o.series.find(s=>s.id==='pv1').data.filter(p=>p[1]!==null),p=points[Math.floor(points.length/2)],xy=c.convertToPixel({gridIndex:0},p),r=el.getBoundingClientRect();return [r.left+xy[0],r.top+xy[1]]}""")
            board.scroll_into_view_if_needed()
            pos=board.evaluate("""el=>{const c=echarts.getInstanceByDom(el),points=c.getOption().series.find(s=>s.id==='pv1').data.filter(p=>p[1]!==null),p=points[Math.floor(points.length/2)],xy=c.convertToPixel({gridIndex:0},p),r=el.getBoundingClientRect();return [r.left+xy[0],r.top+xy[1]]}""")
            page.mouse.click(*pos)
            page.wait_for_function("(old)=>document.querySelector('.rv7-echarts').dataset.selected!==old",arg=before)
            selected=board.get_attribute("data-selected")
            board.evaluate("el=>echarts.getInstanceByDom(el).dispatchAction({type:'dataZoom',start:20,end:80})")
            assert board.evaluate("el=>echarts.getInstanceByDom(el).getOption().dataZoom[0].start")>0
            page.get_by_role("button",name="Скинути масштаб").click()
            assert board.evaluate("el=>echarts.getInstanceByDom(el).getOption().dataZoom[0].start")==0
            assert board.get_attribute("data-selected")==selected
            page.screenshot(path=str(OUT/"echarts_exact_cursor_zoom.png"),full_page=True)
            # Check the fast path updates only marker/cursor series and preserves
            # underlying measured series and current zoom.
            board.evaluate("""el=>{const c=echarts.getInstanceByDom(el),original=c.setOption.bind(c);window.__cursorPatches=[];c.setOption=(option,opts)=>{window.__cursorPatches.push({full:!!opts?.notMerge,ids:(option.series||[]).map(s=>s.id)});return original(option,opts)};}""")
            page.locator('input[aria-label="Час архівного запису"]').evaluate("""s=>{s.value=String(Number(s.value)===0?Number(s.max):0);s.dispatchEvent(new Event('input',{bubbles:true}));}""")
            assert page.evaluate("""()=>window.__cursorPatches.some(p=>!p.full&&p.ids.length>0&&p.ids.every(id=>id.endsWith('-selected')||id.startsWith('cursor-')))""")
            print("RAKURS_CURSOR_FAST_PATH=PASS")
            print("RAKURS_ECHARTS_REAL_CANVAS_LINKED_CURSOR_ZOOM_CLICK=PASS")

            # Dedicated engineering workspace, both physical device reports and registers.
            page.locator("#rv7-engineering > summary").click()
            assert page.locator(".rv7-engineer").is_visible()
            assert page.locator(".rv7-engineer tbody tr").count() == 5
            page.locator(".rv7-engineer-sources > summary").click()
            assert "Спільний вузол" in page.locator(".rv7-engineer").inner_text() or \
                   "Відмінні звіти" in page.locator(".rv7-engineer").inner_text()
            assert page.locator(".rv7-engineer a[href='#/registers']").count() == 1
            page.screenshot(path=str(OUT / "mobile_engineering.png"), full_page=True)
            assert page.locator(".rv7-diagram-card").is_visible()
            print("V7_BROWSER_ENGINEER_MODE_AND_RETURN=PASS")

            # Missing data and zero values must differ visually in the rendered browser.
            page.goto(FIXTURE + "?scenario=empty", wait_until="load")
            page.wait_for_selector(".rv7-mobile [data-node='pv1']")
            assert "—" in page.locator(".rv7-mobile [data-node='pv1']").text_content()
            assert "Немає" in page.locator(".rv7-pill").first.inner_text()
            page.screenshot(path=str(OUT / "mobile_empty_db.png"), full_page=True)
            page.goto(FIXTURE + "?scenario=zero", wait_until="load")
            page.wait_for_selector(".rv7-mobile [data-node='pv1']")
            assert "0,000 кВт" in page.locator(".rv7-mobile [data-node='pv1']").text_content()
            print("V7_BROWSER_ZERO_VS_MISSING=PASS")

            # A real animated SVG moves only recorded nonzero energy branches.
            animated = browser.new_context(viewport={"width":390,"height":844}, reduced_motion="no-preference")
            ap=animated.new_page()
            ap.goto(FIXTURE,wait_until="load")
            ready(ap)
            flow=ap.locator(".rv7-mobile [data-motion=pv1]")
            assert flow.count()==1
            assert flow.get_attribute("data-direction")=="forward"
            assert float(ap.locator(".rv7-mobile [data-flow=pv1]").evaluate("(e)=>getComputedStyle(e).opacity")) < 0.5
            head=ap.locator(".rv7-mobile .rv7-monitor-comet-head").first
            head.wait_for(state="attached")
            coords=lambda: head.evaluate("(e)=>[e.getAttribute('cx'),e.getAttribute('cy')]")
            initial=coords()
            ap.wait_for_timeout(450)
            assert initial!=coords()
            # Moving light follows static geometry instead of allocating new polylines.
            trail=ap.locator(".rv7-mobile .rv7-stream-tail").first
            before=trail.get_attribute("d")
            offset=trail.get_attribute("stroke-dashoffset")
            ap.wait_for_timeout(180)
            assert trail.get_attribute("d")==before
            assert trail.get_attribute("stroke-dashoffset")!=offset
            assert ap.locator(".rv7-mobile [data-motion=grid]").count()==0
            ap.get_by_role("button",name="Анімація енергопотоків").click()
            paused=coords()
            ap.wait_for_timeout(250)
            assert paused==coords()
            assert_direction_markers(ap.locator(".rv7-mobile"))
            ap.get_by_role("button",name="Анімація енергопотоків").click()
            ap.wait_for_timeout(250)
            assert paused!=coords()
            ap.emulate_media(reduced_motion="reduce")
            assert ap.locator(".rv7-mobile .rv7-monitor-comets").first.evaluate("(e)=>getComputedStyle(e).display")=="none"
            for scenario,direction,label in [("archive","forward","Заряд"),("discharge","reverse","Розряд"),("battery-idle","none","Потік відсутній"),("battery-conflict","unknown","Розбіжність даних")]:
                ap.goto(FIXTURE+"?scenario="+scenario,wait_until="load")
                ready(ap)
                battery=ap.locator(".rv7-mobile .rv7-battery-power")
                assert label in battery.text_content()
                assert battery.get_attribute("data-battery-state")==direction
                arrow=ap.locator(".rv7-mobile [data-arrow=battery]")
                if direction in {"forward","reverse"}:
                    assert arrow.count()==1 and arrow.get_attribute("data-direction")==direction
                else:
                    assert arrow.count()==0
                assert ap.locator(".rv7-mobile [data-motion=battery]").count()==(1 if direction in {"forward","reverse"} else 0)
            for theme in ("light","dark"):
                for scenario,node,direction,label in [
                    ("archive","battery","forward","Заряд"),("discharge","battery","reverse","Розряд"),
                    ("grid-import","grid","reverse","Імпорт"),("grid-export","grid","forward","Експорт"),
                    ("grid-conflict","grid","unknown","Розбіжність даних"),("grid-missing","grid","none","Немає даних"),
                    ("archive","grid","none","Потік відсутній"),("load-agreed","load","forward",None)]:
                    ap.goto(FIXTURE+"?scenario="+scenario+"&theme="+theme,wait_until="load")
                    ready(ap)
                    for mode in ("Основний","Голограма"):
                        ap.get_by_role("button",name=mode,exact=True).click()
                        board=ap.locator(".rv7-mobile")
                        assert_direction_markers(board)
                        arrows=board.locator(f"[data-arrow='{node}']")
                        if direction in ("forward","reverse"):
                            assert arrows.count()==1 and arrows.get_attribute("data-direction")==direction
                        else:
                            assert arrows.count()==0
                        if label:
                            assert label in board.locator(f"[data-node='{node}']").text_content()
                        if scenario in ("grid-import","grid-export","discharge"):
                            ap.screenshot(path=str(OUT/f"direction_{scenario}_{theme}_{'holo' if mode=='Голограма' else 'standard'}.png"),full_page=True,animations="disabled")
            ap.goto(FIXTURE+"?scenario=unaligned",wait_until="load")
            ready(ap)
            node=ap.locator(".rv7-mobile [data-node=battery]")
            assert node.get_attribute("data-report-issue")=="unaligned"
            assert node.get_attribute("data-conflict") is None
            assert "Різні часові мітки" in node.get_attribute("aria-label")
            ap.goto(FIXTURE+"?scenario=unit-mismatch",wait_until="load")
            ready(ap)
            node=ap.locator(".rv7-mobile [data-node=grid]")
            assert node.get_attribute("data-report-issue")=="unit_mismatch"
            assert node.get_attribute("data-conflict") is None
            assert ap.locator(".rv7-mobile [data-arrow=grid]").count()==0
            ap.emulate_media(reduced_motion="no-preference")
            ap.goto(FIXTURE+"?scenario=idle-all",wait_until="load")
            ready(ap)
            assert ap.locator(".rv7-mobile [data-motion]").count()==0
            ap.wait_for_function("RakursV7.diagnostics().flowFrames===0").dispose()
            animated.close()
            print("RAKURS_REPORT_COMPARABILITY_AND_IDLE_RAF=PASS")
            print("RAKURS_STATIC_DIRECTION_CHEVRONS_LIGHT_DARK_REDUCED_MOTION=PASS")
            print("RAKURS_BATTERY_CHARGE_DISCHARGE_IDLE_CONFLICT=PASS")
            print("RAKURS_REAL_ANIMATION_DIRECTION_PAUSE_REDUCED_MOTION=PASS")

            # Responsive rules respect OS motion preferences; no animated fake telemetry.
            state = page.evaluate("""() => ({
              animation: getComputedStyle(document.querySelector('.rv7-flow-foot')).animationName,
              ui: document.querySelector('.rv7')?.className || ''
            })""")
            assert "is-playing" not in state["ui"]
            assert_no_horizontal_overflow(page, "mobile_interactions")
            page.goto(FIXTURE+"?engine=svg",wait_until="load")
            page.wait_for_selector(".rv7-chart-line",timeout=20000)
            assert page.locator(".rv7-echarts").count()==0
            page.screenshot(path=str(OUT/"svg_fallback.png"),full_page=True)
            print("RAKURS_ECHARTS_OFFLINE_SVG_FALLBACK=PASS")
            mobile.close()
        finally:
            browser.close()

    (OUT / "report.json").write_text(json.dumps(
        {"tested": len(report), "cases": report, "result": "PASS",
         "notes": "Actual Chromium rendering against clearly labeled offline archive fixture"},
        ensure_ascii=False, indent=2), encoding="utf-8")
    print("RAKURS_V7_REAL_BROWSER_SCREENSHOTS=PASS")

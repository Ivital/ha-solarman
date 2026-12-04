#!/usr/bin/env python3
"""Check real diagram SVG direction attributes in Chromium, isolated fixtures only."""
from pathlib import Path

STATIC=Path(__file__).resolve().parents[1]/"deploy/rakurs/standalone/static"
if __name__ == "__main__":
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True,args=["--no-sandbox","--disable-dev-shm-usage"])
        try:
            for width,height in ((1440,900),(390,844)):
                page=browser.new_page(viewport={"width":width,"height":height},reduced_motion="reduce")
                errors=[]
                page.on("pageerror",lambda error:errors.append(str(error)))
                page.set_content("<main id='host'></main>")
                for name in ("rakurs-v7-model.js","rakurs-v7.js"):
                    page.add_script_tag(path=str(STATIC/name))
                for scene in ("standard","holo"):
                    for mode,expected in (
                        ("import",{"pv1":"forward","inv1":"reverse","inv2":"forward","grid":"reverse","load":"forward","battery":"forward"}),
                        ("export",{"pv1":"forward","inv1":"reverse","inv2":"forward","grid":"forward","load":"forward","battery":"reverse"}),
                        ("opposite",{"pv1":"forward","inv1":"reverse","inv2":"forward","grid":"reverse","load":"forward"}),
                        ("stale",{}),
                        ("night",{"inv1":"reverse","inv2":"forward","grid":"reverse","load":"forward"}),
                    ):
                        actual=page.evaluate("""({scene,mode,mobile})=>{
                          const now=Date.now(),stamp=new Date(now-(mode==='stale'?240000:5000)).toISOString();
                          const row=(n,report_only=true)=>({value_decimal:n,unit:'кВт',quality:'good',
                            ingest_source:'rakurs_verified_decoder',register_verified:true,observed_at_utc:stamp,report_only});
                          const devices=[1,2].map(slot=>({slot_no:slot,device_key:'fixture_'+slot,values:{
                            pv_power:row(slot===1&&mode!=='night'?2:0,false),
                            output_power:row(slot===1?-.3:.2,false),
                            grid_power:row(mode==='export'?-1:1),
                            load_power:row(1.2),
                            battery_power:row(mode==='night'?.01:mode==='export'?.8:mode==='opposite'&&slot===2?.8:-.8)
                          }}));
                          const snap=RakursV7Model.snapshot({devices,now,status:{collector_active:true}});
                          const svg=RakursV7.diagram(snap,()=>{},mobile,scene);
                          document.querySelector('#host').replaceChildren(svg);
                          return Object.fromEntries(Array.from(svg.querySelectorAll('[data-arrow]')).map(el=>[el.dataset.arrow,el.dataset.direction]));
                        }""",{"scene":scene,"mode":mode,"mobile":width<600})
                        assert actual==expected,(width,scene,mode,actual,expected)
                        assert page.locator("[data-flow]").count()==7
                        assert page.locator("[data-motion]").count()==len(expected)
                        assert not errors,errors
                page.close()
            print("RAKURS_V87_SVG_DIRECTIONS_DESKTOP_MOBILE=PASS")
        finally:
            browser.close()

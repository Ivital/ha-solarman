#!/usr/bin/env python3
"""Browser regression using isolated synthetic fixtures, never production data."""
from pathlib import Path

STATIC=Path(__file__).resolve().parents[1]/"deploy/rakurs/standalone/static"

if __name__ == "__main__":
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True,args=["--no-sandbox","--disable-dev-shm-usage"])
        try:
            page=browser.new_page(viewport={"width":1440,"height":900},reduced_motion="reduce")
            errors=[]
            page.on("pageerror",lambda error:errors.append(str(error)))
            page.set_content("<main id='host'></main>")
            # Serve only the two real local scripts in a minimal DOM.
            for name in ("rakurs-v7-model.js","rakurs-v7.js"):
                page.add_script_tag(path=str(STATIC/name))
            page.evaluate("""()=>{
              const at=Date.now()-5000;
              const stamp=new Date(at).toISOString();
              const old=new Date(at-45000).toISOString();
              const make=(slot,load)=>({slot_no:slot,device_key:'fixture_'+slot,values:Object.fromEntries(
                ['pv_power','load_power','battery_soc','battery_power','grid_power','output_power'].map(k=>[k,{
                  value_decimal:k==='load_power'?load:k==='battery_soc'?95:1,
                  unit:k==='battery_soc'?'%':'кВт',observed_at_utc:stamp,
                  quality:'good',ingest_source:'rakurs_verified_decoder',register_verified:true,
                  report_only:['load_power','battery_power','grid_power'].includes(k)
                }]))});
              window.fixtureDevices=[make(1,1.25),make(2,2.5)];
              window.fixtureStatus={collector_active:true};
              window.frameCalls=0;window.historyCalls=0;window.holdHistory=false;window.failHistory=false;
              const realNow=Date.now.bind(Date);window.clockShift=0;
              Date.now=()=>realNow()+window.clockShift;
              window.advanceFixture=(load)=>{
                clockShift+=360000;
                const stamp=new Date(Date.now()-5000).toISOString();
                fixtureDevices=fixtureDevices.map((d,i)=>({...d,values:Object.fromEntries(
                  Object.entries(d.values).map(([k,r])=>[k,{...r,observed_at_utc:stamp,
                    value_decimal:k==='load_power'?(i?9:load):r.value_decimal}]))}));
                return RakursV7.updateDevices(document.querySelector('#host'),fixtureDevices,fixtureStatus);
              };
              const delayed=()=>new Promise(resolve=>setTimeout(()=>resolve({points:[{
                observed_at_utc:old,value_decimal:8,unit:'кВт',quality:'good'
              }]}),250));
              RakursV7.render(document.querySelector('#host'),{
                devices:fixtureDevices,status:fixtureStatus,historyLoader:delayed,
                historyRangeLoader:delayed,commonHistoryLoader:async(a,b)=>{
                  historyCalls++;
                  if(holdHistory)await window.historyGate;
                  await new Promise(r=>setTimeout(r,250));
                  if(failHistory)throw Error("injected history failure");
                  const buckets=[];
                  for(let t=Date.parse(a);t<Date.parse(b);t+=300000){
                    const end=Math.min(t+300000,Date.parse(b)),seconds=(end-t)/1000;
                    buckets.push({start:new Date(t).toISOString(),end:new Date(end).toISOString(),state:"full",covered_seconds:seconds,expected_seconds:seconds,
                    channels:Object.fromEntries(["pv","load","grid","battery"].map(k=>[k,{mean_kw:2}])),
                    aligned_values:{pv1:1,pv2:1,soc:95,"soc-other":95}});
                  }
                  return {scope:"common_eight_stream_history",method:"common_covered_linear_segments_signed_sum_before_direction_split_bracket_v2",estimated:true,aggregation_verified:false,physical_loss_verified:false,resolution:"common_bucket_mean",bucket_seconds:300,source_signature:"a".repeat(64),state:"estimated",first:a,last:b,buckets,aligned_axis:"interval_midpoint_utc_v1",soc_method:"bounded_interval_mean",aligned_channels:["pv1","pv2","pv","load","battery","grid","soc","soc-other"]};
                },frameLoader:async()=>{frameCalls++;return {devices:[]}}
              });
            }""")
            page.wait_for_function("RakursV7.canAutoRefresh()")
            status = page.locator(".rv7-status .rv7-pill").first
            assert status.inner_text()=="Дані неповні"
            assert status.get_attribute("title")=="Свіжі окремі звіти · немає повного пакета"
            assert page.locator(".rv7-collector-state").inner_text()=="Опитування активне"
            assert page.locator('[data-kpi=load] strong').inner_text()=="1,250 кВт"
            assert page.evaluate("frameCalls")==0
            page.evaluate("""()=>{
              window.savedCard=document.querySelector('.rv7-chart-card');
              window.savedSlider=document.querySelector('.rv7-time-control input[type=range]');
              window.savedGraph=document.querySelector('.rv7-chart-box svg');
              window.savedCalls=historyCalls;
            }""")
            assert page.evaluate("""()=>RakursV7.updateDevices(document.querySelector('#host'),
              fixtureDevices.map((d,i)=>({...d,values:{...d.values,load_power:{...d.values.load_power,
              value_decimal:i?9:1.35}}})),fixtureStatus)""")
            page.wait_for_function("RakursV7.canAutoRefresh()")
            assert page.locator('[data-kpi=load] strong').inner_text()=="1,350 кВт"
            assert page.evaluate("frameCalls")==0
            assert page.evaluate("savedCard===document.querySelector('.rv7-chart-card') && savedSlider===document.querySelector('.rv7-time-control input[type=range]') && savedGraph===document.querySelector('.rv7-chart-box svg') && historyCalls===savedCalls")
            assert page.evaluate("()=>{holdHistory=true;window.historyGate=new Promise(r=>{window.releaseHistory=r});return advanceFixture(1.45)}")
            page.wait_for_function("historyCalls>savedCalls")
            assert page.locator('[data-kpi=load] strong').inner_text()=="1,450 кВт"
            assert page.evaluate("savedCard===document.querySelector('.rv7-chart-card') && savedGraph===document.querySelector('.rv7-chart-box svg') && savedSlider===document.querySelector('.rv7-time-control input[type=range]')")
            assert page.locator(".rv7-chart-status").count()==0
            page.evaluate("()=>{holdHistory=false;releaseHistory();}")
            page.wait_for_function("RakursV7.canAutoRefresh()")
            assert page.evaluate("savedCard===document.querySelector('.rv7-chart-card') && savedSlider===document.querySelector('.rv7-time-control input[type=range]')")
            assert page.locator(".rv7-chart-box svg").count()>0
            page.evaluate("()=>{savedGraph=document.querySelector('.rv7-chart-box svg');failHistory=true;}")
            assert page.evaluate("advanceFixture(1.55)")
            page.wait_for_function("RakursV7.canAutoRefresh()")
            assert page.locator('[data-kpi=load] strong').inner_text()=="1,550 кВт"
            assert page.evaluate("savedCard===document.querySelector('.rv7-chart-card') && savedGraph===document.querySelector('.rv7-chart-box svg')")
            assert "Збережено попередній" in page.locator(".rv7-history-error").inner_text()
            page.evaluate("()=>{failHistory=false;}")
            print("RAKURS_LIVE_CHART_IDENTITY_AND_FAILED_REFRESH=PASS")
            slider=page.locator('.rv7-time-control input[type=range]')
            slider.evaluate("el=>el.dispatchEvent(new Event('input',{bubbles:true}))")
            page.wait_for_function("frameCalls>0")
            page.locator('.rv7-diagram-card[data-frame-state="ready"]').wait_for()
            assert "Архів" in page.locator(".rv7-status .rv7-pill").first.inner_text()
            assert not page.evaluate("RakursV7.canAutoRefresh()")
            assert not errors,errors
            print("RAKURS_V86_10_LIVE_ARCHIVE_ISOLATION=PASS")
        finally:
            browser.close()

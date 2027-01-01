"use strict";
/* Route-local analytics, with shared range and API ownership in the core. */
(function(root){
  function create({main,state,api,current,addStatusMessage,section,element,add,time:rawTime,number,pretty,createEmpty,localValue,productCharts,sharedCursor,makeProductChart,openArchivePoint,deviceLabel,deviceReading,storedDeviceNote,fetchParallelDevices,ranges}){
  const cleanTimestamp=value=>String(value??"").replace(/(\d{2}:\d{2}:\d{2})\.\d{1,6}(?!\d)/g,"$1");
  const time=value=>cleanTimestamp(rawTime(value));
async function renderPairComparison(host,devices,cycle,mode="latest"){
  host.replaceChildren();host.dataset.comparisonMode=mode;
  const controls=element("div","grid-day-controls"), plots=element("div","pair-plots"), detail=element("section","pair-detail");
  const power=element("select","");
  power.setAttribute("aria-label","Показник потужності");
  for(const [key,label] of [["2","Вихідна потужність"],["4","Генерація PV"]]){
    const opt=element("option","",label);opt.value=key;power.appendChild(opt);
  }
  const peak=element("button","rv7-range","Найбільша різниця температур");
  peak.type="button";peak.disabled=true;
  const chosen=ranges.analysis||ranges.overview,rangeMode=element("select","");
  rangeMode.setAttribute("aria-label","Період порівняння інверторів");
  for(const [value,name] of [["latest","Останні 24 години"],["shared","Спільний інтервал (до 24 годин)"]]){
    const opt=element("option","",name);opt.value=value;opt.disabled=value==="shared"&&!chosen;rangeMode.appendChild(opt);
  }
  rangeMode.value=mode;rangeMode.disabled=true;
  const note=element("p","subtle pair-comparison-range");
  const reload=element("button","rv7-range","Оновити порівняння");reload.type="button";reload.disabled=true;
  const request=()=>renderPairComparison(host,devices,cycle,rangeMode.value).catch(()=>{if(current(cycle)&&host.isConnected)plots.replaceChildren(createEmpty("Історія порівняння недоступна","Повторіть запит."));});
  rangeMode.onchange=reload.onclick=request;
  add(controls,rangeMode,power,peak,reload);
  add(host,element("h2","","Порівняння інверторів · температура та потужність"),controls,note,plots,detail);
  plots.textContent="Читання архіву…";
  const end=mode==="shared"?chosen?.end:null;
  const query=Number.isFinite(end)?"?"+new URLSearchParams({start:new Date(Math.max(chosen.start,end-86400000)).toISOString(),end:new Date(end).toISOString()}):"";
  let data;
  try{data=await api("/parallel/comparison"+query);}catch(_error){
    if(current(cycle)&&host.isConnected)plots.replaceChildren(createEmpty("Історія порівняння недоступна","Повторіть запит."));return;
  }finally{rangeMode.disabled=reload.disabled=false;}
  if(!current(cycle)||!host.isConnected)return;
  const frames=data.paired_frames||data.frames||[];
  const ts=frames.map(f=>Date.parse(f.t)),fullStart=Date.parse(data.start),fullEnd=Date.parse(data.end);
  note.textContent=Number.isFinite(fullStart)&&Number.isFinite(fullEnd)?"Період · "+time(data.start)+" — "+time(data.end):"Період архіву недоступний";
  if(!frames.length||!Number.isFinite(fullStart)||!Number.isFinite(fullEnd)||fullEnd<=fullStart){plots.textContent="За цей період немає вимірювань.";return;}
  let from=fullStart,to=fullEnd,active=frames.length-1,markers=[];
  const inherited=productCharts()?.getCursor(),exact=inherited?frames.findIndex(f=>productCharts().canonical(f.t)===inherited):-1;if(exact>=0)active=exact;
  function action(label,fn){
    const b=element("button","rv7-range",label);b.type="button";b.onclick=fn;return b;
  }
  const availablePeak=frames.findIndex(f=>f.t===data.peak);
  peak.disabled=availablePeak<0;peak.onclick=()=>{active=availablePeak;sharedCursor(frames[active].t);if(ts[active]<from||ts[active]>to){from=fullStart;to=fullEnd;draw();}else inspect(active);};
  function inspect(i){
    active=i;const f=frames[i],offset=Number(power.value);
    for(const update of markers)update(i);
    const shown=v=>v==null?"—":pretty(Number(v),3);
    const pair=f.t===data.peak?data.peak_pair:null;
    const selectedAt=Date.parse(f.t);
    const sampleFor=index=>{
      let best=null,bestDistance=Infinity;
      for(const candidate of frames){
        const value=candidate.v[index];
        if(value==null||value===""||!Number.isFinite(Number(value)))continue;
        const stamp=candidate.sample_times?.[index]||candidate.t,at=Date.parse(stamp);
        if(!Number.isFinite(at))continue;
        const distance=Math.abs(at-selectedAt);
        if(distance<=90000&&distance<bestDistance){best={value:Number(value),timestamp:stamp};bestDistance=distance;}
      }
      return best;
    };
    const temperatureSamples=[sampleFor(0),sampleFor(1)];
    const diff=pair?pretty(Number(pair.delta_c),2)+" °C":temperatureSamples.every(Boolean)?pretty(Math.abs(temperatureSamples[0].value-temperatureSamples[1].value),2)+" °C":"—";
    detail.replaceChildren(element("strong","",time(f.t)+" · "+(pair?"Зіставлена різниця температур ":"Різниця температур ")+diff),
      element("small","pair-detail-note","Час запису показаний окремо для температури й потужності; максимум відхилення від точки графіка — 90 с."));

    const reading=(sample,unit)=>{
      const cell=element("span","pair-detail-reading");
      cell.appendChild(element("strong","",sample?shown(sample.value)+" "+unit:"— "+unit));
      cell.appendChild(element("small","",sample?time(sample.timestamp):"Немає запису поруч"));
      return cell;
    };
    for(const d of devices){
      const slot=Number(d.slot_no)-1, row=element("div","pair-detail-row");
      const temperature=sampleFor(slot),output=sampleFor(offset+slot);
      add(row,element("strong","",deviceLabel(d)),reading(temperature,"°C"),reading(output,"кВт"));
      for(const [sample,key,label] of [[temperature,"inverter_temperature","температура"],[output,offset===2?"output_power":"pv_power","потужність"]]){
        const b=action("Архів · "+label,()=>openArchivePoint(key,sample.timestamp,d.device_key));
        b.disabled=!sample;row.appendChild(b);
      }
      detail.appendChild(row);
    }
  }
  function draw(){
    plots.replaceChildren();markers=[];
    const indices=frames.map((_,i)=>i).filter(i=>ts[i]>=from&&ts[i]<=to);
    // Every plotted row is a mutually nearest pair on one shared time coordinate.
    const gap=180000;
    const node=(tag,attrs={},txt)=>{const n=document.createElementNS("http://www.w3.org/2000/svg",tag);for(const [k,v] of Object.entries(attrs))n.setAttribute(k,v);if(txt!==undefined)n.textContent=txt;return n;};
    for(const [offset,title,unit] of [[0,"Температура інверторів","°C"],[Number(power.value),power.selectedOptions[0].textContent,"кВт"]]){
      const titlebar=element("div","grid-day-head"),legend=element("div","pair-legend");
      const stats=element("div","equipment-pair-stats");
      for(const d of devices){
        const col=offset+Number(d.slot_no)-1,values=indices.map(i=>frames[i].v[col]).filter(v=>v!=null&&v!==""&&Number.isFinite(Number(v))).map(Number);
        const card=element("div","product-phase-card");card.dataset.slot=String(d.slot_no);
        add(card,element("small","",deviceLabel(d)+" · межі "+values.length+" точок"),element("strong","",values.length?pretty(Math.min(...values),3)+" — "+pretty(Math.max(...values),3)+" "+unit:"—"));
        stats.appendChild(card);
      }
      for(const d of devices)legend.appendChild(element("span","pair-slot-"+d.slot_no,deviceLabel(d)));
      titlebar.appendChild(element("h3","",title+" · "+unit));add(plots,titlebar,stats);
      const series=indices.flatMap(i=>frames[i].v.slice(offset,offset+2)).filter(v=>v!=null).map(Number);
      if(!series.length){plots.appendChild(element("p","subtle","За вибраний період немає вимірювань."));continue;}
      const low=series.reduce((a,b)=>Math.min(a,b)),high=series.reduce((a,b)=>Math.max(a,b)),pad=Math.max((high-low)*.12,.1);
      const svg=node("svg",{class:"chart product-timeseries",viewBox:"0 0 640 195",role:"group",tabindex:0,"aria-label":title+". Стрілки вибирають час."});
      const x=t=>50+(t-from)/(to-from)*578,y=v=>153-(v-low+pad)/(high-low+2*pad)*123;
      for(let n=0;n<4;n++){
        const v=low-pad+(high-low+pad*2)*n/3,t=from+(to-from)*n/3;
        const formatAxisTime=productCharts()?.formatAxisTime;
        const tick=formatAxisTime?formatAxisTime(t,from,to):localValue(new Date(t)).slice(-5);
        add(svg,node("line",{x1:50,x2:628,y1:y(v),y2:y(v),class:"product-gridline"}),node("text",{x:44,y:y(v)+4,"text-anchor":"end",class:"product-axis"},pretty(v,2)),node("text",{x:x(t),y:180,"text-anchor":n===0?"start":n===3?"end":"middle",class:"product-axis"},tick));
      }
      for(const d of devices){
        const slot=Number(d.slot_no)-1,color=slot?"#d47a13":"#387de0",col=offset+slot;
        let path="",last=null;
        for(const i of indices){
          const val=frames[i].v[col];if(val==null)continue;
          const begin=last===null||ts[i]-last>gap;
          path+=(begin?" M":" L")+x(ts[i])+" "+y(Number(val));last=ts[i];
          if(begin)svg.appendChild(node("circle",{cx:x(ts[i]),cy:y(Number(val)),r:2,fill:color}));
        }
        svg.appendChild(node("path",{d:path,fill:"none",stroke:color,"stroke-width":2.4,"stroke-dasharray":slot?"7 4":"none"}));
      }
      const cursor=node("line",{y1:24,y2:153,class:"product-cursor"}),label=node("text",{x:625,y:15,"text-anchor":"end",class:"product-chart-label"});
      add(svg,cursor,label);markers.push(i=>{cursor.setAttribute("x1",x(ts[i]));cursor.setAttribute("x2",x(ts[i]));label.textContent=time(frames[i].t);});
      function pick(e){
        const matrix=svg.getScreenCTM();if(!matrix)return;
        const point=svg.createSVGPoint();point.x=e.clientX;point.y=e.clientY;
        const target=from+(point.matrixTransform(matrix.inverse()).x-50)/578*(to-from);
        if(!indices.length)return;
        const idx=indices.reduce((a,b)=>Math.abs(ts[a]-target)<=Math.abs(ts[b]-target)?a:b);
        if(active!==idx)inspect(idx);
        if(e.type==="click")sharedCursor(frames[idx].t);
      }
      svg.onclick=pick;svg.onpointermove=e=>{if(e.pointerType==="mouse")pick(e);};
      svg.onkeydown=e=>{if(["Home","End","ArrowLeft","ArrowRight"].includes(e.key)){e.preventDefault();if(!indices.length)return;const n=indices.indexOf(active);inspect(indices[e.key==="Home"?0:e.key==="End"?indices.length-1:Math.max(0,Math.min(indices.length-1,n+(e.key==="ArrowLeft"?-1:1)))]);sharedCursor(frames[active].t);}};
      const modern=makeProductChart({lines:devices.map(d=>{const slot=Number(d.slot_no)-1;return {label:deviceLabel(d),slot:slot+1,key:offset===0?"inverter_temperature":offset===4?"pv_power":"output_power",dashed:slot===1,points:indices.filter(i=>frames[i].v[offset+slot]!=null).map(i=>({observed_at_utc:frames[i].t,sample_at_utc:frames[i].sample_times?.[offset+slot]||frames[i].t,pair_skew_seconds:frames[i].pair_skew_seconds?.[offset+slot]??0,source_kind:"mutual_nearest_pair",value_decimal:frames[i].v[offset+slot]}))};}),unit,start:from,end:to,maxGap:gap,zoom:true,hideSubseconds:true,hideTooltipTimestamps:true,initialStamp:frames[active].t,onSelect:stamp=>{const idx=frames.findIndex(f=>productCharts().canonical(f.t)===productCharts().canonical(stamp));if(idx>=0)inspect(idx);},onLinkedSelect:stamp=>{const idx=frames.findIndex(f=>productCharts().canonical(f.t)===productCharts().canonical(stamp));if(idx>=0)inspect(idx);},fallback:()=>svg});
      if(modern)markers.push(i=>modern.showStamp(ts[i],null,frames[i].t));
      if(!modern)titlebar.appendChild(legend);
      plots.appendChild(modern||svg);if(!modern)window.RakursV7?.fitChart?.(svg);
    }
    inspect(active);
  }
  controls.appendChild(action("Година навколо точки",()=>{const duration=Math.min(3600000,fullEnd-fullStart);from=Math.max(fullStart,Math.min(ts[active]-duration/2,fullEnd-duration));to=from+duration;draw();}));
  controls.appendChild(action("Усі 24 години",()=>{from=fullStart;to=fullEnd;draw();}));
  power.onchange=draw;draw();
}

async function renderEnergyBalance(cycle,host,devices){
  const box=element("details","product-analytics parallel-energy-balance"),controls=element("div","product-analytics-controls"),out=element("div","");
  const period=element("select","");period.setAttribute("aria-label","Період балансу");
  for(const [value,label] of [["day","Доба"],["month","Місяць"],["year","Рік"]]){const option=element("option","",label);option.value=value;period.appendChild(option);}
  const date=element("input","");date.type="date";date.setAttribute("aria-label","Дата балансу");
  const stamps=devices.flatMap(d=>Object.values(d.values||{}).map(v=>Date.parse(v?.observed_at_utc))).filter(Number.isFinite);
  const anchor=Math.max(...stamps);
  const fmtDate=t=>{const p=new Intl.DateTimeFormat("en-CA",{timeZone:"Europe/Kyiv",year:"numeric",month:"2-digit",day:"2-digit"}).formatToParts(t);return ["year","month","day"].map(k=>p.find(x=>x.type===k).value).join("-");};
  date.value=fmtDate(Number.isFinite(anchor)?anchor:Date.now());
  const run=element("button","rv7-range","Розрахувати баланс");run.type="button";
  const source=element("select","");source.setAttribute("aria-label","Джерело енергобалансу");
  for(const [value,label] of [["branch-calendar-v1","Лічильники гілок · V1"],["native_branch_sum","Інтеграл V2 · мережа: сума гілок"],["master_external_ct","Інтеграл V2 · мережа: CT MASTER · не підтверджено"]]){
    const o=element("option","",label);o.value=value;source.appendChild(o);
  }
  add(controls,period,date,source,run);
  add(box,element("summary","","Енергетичний баланс · узгоджені інтервали"),controls,out);host.appendChild(box);
  const labels={pv1:"PV Deye №1",pv2:"PV Deye №2",load_energy_total:"Офіс",grid_import_total:"Імпорт мережі",grid_export_total:"Експорт мережі",battery_charge_total:"Заряд АКБ",battery_discharge_total:"Розряд АКБ"};
  let revision=0;
  const val=v=>v==null?"—":pretty(Number(v),3);
  const invalid=()=>{revision++;run.disabled=false;out.replaceChildren(element("p","subtle","Параметри змінено. Розрахуйте баланс."));};
  period.onchange=date.onchange=source.onchange=invalid;
  async function refresh(){
    if(!box.open||!current(cycle)||!date.value)return;
    const token=++revision;run.disabled=true;out.replaceChildren(element("p","subtle","Читання узгоджених лічильників…"));
    try{
      if(source.value!=="branch-calendar-v1"){
        const scope=source.value,requestedDate=date.value,requestedPeriod=period.value;
        out.replaceChildren(element("p","subtle","Читання зведеного періоду…"));
        const data=await api("/parallel/site-rollup?"+new URLSearchParams({period:requestedPeriod,date:requestedDate}));
        if(!current(cycle)||token!==revision||!box.open)return;
        const s=data.scenarios?.[scope];
        if(data.schema!=="rakurs-site-daily-rollup-v2"||data.cache!=="persisted_v2"||data.date!==requestedDate||data.period!==requestedPeriod||!s){
          out.replaceChildren(createEmpty("Зведений період недоступний","Дані V1 не підставляються. Перевірте період або стан служби Rollup."));return;
        }
        const M=window.RakursV7Model,view=M.siteRollupView(data,scope),ct=scope==="master_external_ct"?M.siteRollupCtCheck(data):null;
        const fmt=(v)=>v==null?"—":M.formatNumber(v,3)+" кВт·год";
        out.replaceChildren(element("p","subtle","П'ять каналів, включно з генератором. "+(scope==="native_branch_sum"?"Мережа: сума нативних гілок.":"Мережа: зовнішній CT MASTER.")+" Фізичний напрямок та межа обліку ще не підтверджені. Нев'язка не є виміряними втратами."));
        if(ct?.state==="suspect")out.appendChild(element("p","status-warning","CT MASTER бачить лише "+M.formatNumber(100*ct.ratio,0)+" % імпорту суми гілок ("+fmt(ct.ctKwh)+" проти "+fmt(ct.branchKwh)+"). Схоже, трансформатори струму охоплюють не весь ввід, тому нев'язку за CT MASTER не показано. Перевірте схему підключення CT на об'єкті."));
        const stats=element("div","weather-stats");
        for(const [label,value,note] of [["Надходження",s.incoming_kwh,"PV + імпорт + розряд + генератор"],["Витрати",s.outgoing_kwh,"Офіс + експорт + заряд + зворотний потік генератора"],["Нев'язка",ct?.state==="suspect"?null:s.residual_kwh,ct?.state==="suspect"?"Не розраховано: CT MASTER не охоплює весь ввід":"Надходження мінус витрати"]]){
          const tile=element("div","weather-stat");add(tile,element("small","",label),element("strong","",fmt(value)),element("small","subtle",note));stats.appendChild(tile);
        }
        add(out,stats,element("p","subtle","Покриття: "+val(s.coverage_pct)+"% · "+s.available_days+" / "+s.elapsed_days+" діб із даними · "+val(Number(s.covered_seconds)/3600)+" год покрито · "+val(Number(s.excluded_seconds)/3600)+" год виключено. Підсумок тільки за покритими відрізками, не повний облік за неповного покриття."));
        const tiles=element("div","weather-stats");
        for(const [label,ch,dir] of [["PV","pv","positive"],["Офіс","load","positive"],["Імпорт мережі","grid","positive"],["Експорт мережі","grid","negative"],["Заряд АКБ","battery","negative"],["Розряд АКБ","battery","positive"],["Генератор · вхід","generator","positive"],["Генератор · зворотний потік","generator","negative"]]){
          const tile=element("div","weather-stat");add(tile,element("small","",label),element("strong","",fmt(s.totals?.[ch]?.[dir+"_kwh"])));tiles.appendChild(tile);
        }
        out.appendChild(tiles);
        const detail=element("details",""),wrap=element("div","weather-table-scroll"),table=element("table",""),head=element("thead",""),tr=element("tr",""),body=element("tbody","");
        detail.appendChild(element("summary","","Покриття календарних діб"));
        for(const label of ["Доба · Київ","Стан","Покрито, год","Минуло, год"])tr.appendChild(element("th","",label));head.appendChild(tr);
        const states={estimated:"Оцінено",unavailable:"Немає сумісних даних",missing:"Не матеріалізовано",needs_rebuild:"Потрібен перерахунок",replay_rebuild_required:"Відновлено записи · потрібен перерахунок"};
        for(const d of s.days||[]){const row=element("tr","");for(const x of [d.date,states[d.state]||"Невідомий стан",val(Number(d.covered_seconds)/3600),val(Number(d.elapsed_seconds)/3600)])row.appendChild(element("td","",x));body.appendChild(row);}
        add(table,head,body);wrap.appendChild(table);detail.appendChild(wrap);out.appendChild(detail);
        const actions=element("div","product-analytics-controls"),exportButton=element("button","rv7-range","CSV · баланс V2");
        exportButton.type="button";exportButton.onclick=()=>{
          const csv=M.siteRollupCsv(view),url=URL.createObjectURL(new Blob([csv],{type:"text/csv;charset=utf-8"}));
          const a=element("a","");a.href=url;a.download="rakurs-rollup-v2-"+scope+"-"+data.period+"-"+data.date+".csv";document.body.appendChild(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);
        };
        actions.appendChild(exportButton);out.appendChild(actions);
        const compare=element("details","v2-period-comparison"),tools=element("div","product-analytics-controls"),result=element("div","");
        const reference=element("input","");reference.type="date";reference.value=requestedDate;reference.setAttribute("aria-label","Дата порівняння V2");
        const btn=element("button","rv7-range","Порівняти V2");btn.type="button";add(tools,reference,btn);add(compare,element("summary","","Порівняння періодів V2 · Генератор"),tools,result);out.appendChild(compare);
        let comparisonRevision=0;
        reference.onchange=()=>{comparisonRevision++;btn.disabled=false;result.replaceChildren();};
        btn.onclick=async()=>{
          if(!reference.value)return;
          const id=++comparisonRevision,referenceDate=reference.value;
          btn.disabled=true;result.replaceChildren(element("p","subtle","Читання періоду порівняння…"));
          try{
            const previous=await api("/parallel/site-rollup?"+new URLSearchParams({period:requestedPeriod,date:referenceDate}));
            if(!current(cycle)||token!==revision||id!==comparisonRevision||!box.open||!compare.isConnected)return;
            if(previous.date!==referenceDate||previous.period!==requestedPeriod)throw Error("Wrong comparison period");
            const other=M.siteRollupView(previous,scope),comparison=M.siteRollupComparison(view,other);
            const tableWrap=element("div","weather-table-scroll"),t=element("table",""),h=element("thead",""),row=element("tr",""),b=element("tbody","");
            for(const name of ["Канал",data.date,previous.date,"Різниця, кВт·год","Зміна, %"])row.appendChild(element("th","",name));h.appendChild(row);
            for(const r of comparison.rows){const tr=element("tr","");for(const v of [r.label,fmt(r.raw),fmt(r.previous),M.formatNumber(r.delta,3),M.formatNumber(r.percent,2)])tr.appendChild(element("td","",v));b.appendChild(tr);}
            add(t,h,b);tableWrap.appendChild(t);
            result.replaceChildren(element("p","subtle","Покриття: "+M.formatNumber(view.coverage,2)+"% / "+M.formatNumber(other.coverage,2)+"%. "+(comparison.comparable?"Порівнювані завершені періоди однакової тривалості та ревізії джерел.":"Різницю не розраховано: потрібні завершені періоди однакової тривалості, повне покриття та однакова ревізія джерел.")),tableWrap);
          }catch(_){if(current(cycle)&&token===revision&&id===comparisonRevision&&compare.isConnected)result.replaceChildren(createEmpty("Порівняння недоступне","Інші методи обліку не підставляються."));}
          finally{if(id===comparisonRevision)btn.disabled=false;}
        };
        return;
      }
      const data=await api("/energy/balance?"+new URLSearchParams({period:period.value,date:date.value,method:"branch-calendar-v1"}));
      if(!current(cycle)||token!==revision||!box.open)return;
      if(!data.summary||data.counter_scope!=="branch_gross_sum"){out.replaceChildren(createEmpty("Баланс недоступний","Немає повного розрахунку обох гілок. Повторіть запит."));return;}
      const s=data.summary;out.replaceChildren(element("p","subtle","Баланс за приростами лічильників обох гілок Deye на спільних календарних межах. Імпорт/експорт та заряд/розряд — валова сума гілок, не нетто-облік у спільній точці. Межі можуть бути оцінені. Нев’язка не дорівнює виміряним втратам."));
      const stats=element("div","weather-stats");
      for(const [label,value,note] of [["Надходження",s.incoming_kwh,"PV + імпорт + розряд"],["Витрати",s.outgoing_kwh,"Офіс + експорт + заряд"],["Нев'язка",s.residual_kwh,"Надходження мінус витрати"]]){
        const tile=element("div","weather-stat");add(tile,element("small","",label),element("strong","",val(value)+(value==null?"":" кВт·год")),element("small","subtle",note));stats.appendChild(tile);
      }
      add(out,stats,element("p","subtle",s.matched_buckets+" / "+s.expected_buckets+" інтервалів · "+s.exact_intervals+" точних · "+s.estimated_intervals+" оцінених · "+pretty(s.coverage_pct,2)+"% тривалості узгоджених вікон. Підсумки лише за ними."));
      if(data.consumption){
        const c=data.consumption,peak=c.peak_interval_load,tiles=element("div","weather-stats");
        for(const [label,value,unit,note] of [["Середнє навантаження",c.mean_load_kw,"кВт","Енергія / тривалість узгоджених вікон"],["Найбільше середнє навантаження",peak?.average_kw,"кВт",peak?"Вікно "+time(peak.first_at)+" – "+time(peak.last_at):"Немає узгоджених вікон"],["Сальдо мережі",c.net_grid_import_kwh,"кВт·год","Сума імпорту − сума експорту гілок"],["PV / споживання",c.pv_to_load_energy_ratio_pct,"%","Відношення енергій, не частка автономності"]]){
          const tile=element("div","weather-stat");add(tile,element("small","",label),element("strong","",val(value)+(value==null?"":" "+unit)),element("small","subtle",note));tiles.appendChild(tile);
        }
        add(out,element("h3","","Профіль споживання"),tiles,element("p","subtle","Пікове середнє за вибраним інтервалом не є миттєвим максимумом. Сума лічильників обох Deye; усі показники лише за узгодженими вікнами."));
      }
      const diagram=productCharts()?.balanceDiagram?.(s);
      if(diagram)add(out,element("h3","","Структура енергетичних потоків"),diagram,element("p","subtle","Потоки через спільний вузол обліку. Нев’язка позначається окремо; це не виміряні втрати та не розподіл від конкретного джерела до споживача."));
      const compare=element("details",""),compareControls=element("div","product-analytics-controls"),compareOut=element("div","");
      const reference=element("input","");reference.type="date";reference.value=date.value;reference.setAttribute("aria-label","Дата періоду порівняння");
      const compareRun=element("button","rv7-range","Порівняти");compareRun.type="button";
      const periodLabel=period.options[period.selectedIndex].textContent;
      add(compareControls,reference,compareRun);add(compare,element("summary","","Порівняння періодів · "+periodLabel),compareControls,compareOut);out.appendChild(compare);
      let compareRevision=0;
      reference.onchange=()=>{compareRevision++;compareRun.disabled=false;compareOut.replaceChildren();};
      compareRun.onclick=async()=>{
        if(!reference.value)return;
        const id=++compareRevision,requested=reference.value;compareRun.disabled=true;
        compareOut.replaceChildren(element("p","subtle","Читання періоду порівняння…"));
        try{
          const previous=await api("/energy/balance?"+new URLSearchParams({period:data.period,date:requested,method:"branch-calendar-v1"}));
          if(!current(cycle)||token!==revision||id!==compareRevision||!box.open||!compare.isConnected)return;
          const result=previous.counter_scope===data.counter_scope&&previous.summary?productCharts()?.balanceComparison?.(s,previous.summary):null;
          if(!result){compareOut.replaceChildren(createEmpty("Порівняння недоступне","Немає узгоджених лічильників в одному з періодів."));return;}
          const wrap=element("div","weather-table-scroll"),table=element("table",""),head=element("thead",""),body=element("tbody",""),tr=element("tr","");
          for(const label of ["Канал",data.date,previous.date,"Різниця, кВт·год","Зміна, %"])tr.appendChild(element("th","",label));head.appendChild(tr);
          for(const r of result.rows){const row=element("tr","");for(const value of [r.label,val(r.value),val(r.previous),val(r.delta),val(r.percent)])row.appendChild(element("td","",value));body.appendChild(row);}
          add(table,head,body);wrap.appendChild(table);
          compareOut.replaceChildren(element("p","subtle","Покриття: "+pretty(s.coverage_pct,2)+"% / "+pretty(previous.summary.coverage_pct,2)+"%. "+(result.comparable?"Різниця підсумків за повними періодами; тривалість періодів може різнитися.":"Неповне покриття: зміна не розраховується.")),wrap);
        }catch(_){if(current(cycle)&&token===revision&&id===compareRevision&&compare.isConnected)compareOut.replaceChildren(createEmpty("Порівняння недоступне","Повторіть запит."));}
        finally{if(id===compareRevision)compareRun.disabled=false;}
      };
      const allocation=data.allocation_bounds;
      if(allocation){
        const fmtRange=(m,unit)=>m?.lower_pct==null?"—":pretty(Number(m.lower_pct),2)+(Number(m.lower_pct)===Number(m.upper_pct)?"":" – "+pretty(Number(m.upper_pct),2))+unit;
        const bounds=element("div","weather-stats");
        for(const [key,label,note] of [
          ["pv_to_load","Пряме покриття офісу від PV","Частка навантаження; без приписування розряду АКБ до сонця"],
          ["pv_retained","Локально залишена PV-енергія","Частка PV, що могла піти в офіс або заряд АКБ"],
          ["nongrid_to_load","Покриття без прямого імпорту","PV + розряд АКБ; не доказ відновлюваного походження"],
          ["grid_to_load","Прямий імпорт для офісу","Частка навантаження, яку могла забезпечити мережа"]
        ]){
          const m=allocation.metrics?.[key],tile=element("div","weather-stat");
          const energy=m?.lower_kwh==null?"—":val(m.lower_kwh)+" – "+val(m.upper_kwh)+" кВт·год";
          add(tile,element("small","",label),element("strong","",fmtRange(m,"%")),element("small","subtle",energy),element("small","subtle",note));bounds.appendChild(tile);
        }
        add(out,element("h3","","Межі розподілу енергії"),bounds,
          element("p","subtle","Розрахункові межі ідеалізованої моделі, а не виміряне власне споживання чи автономність. "+allocation.accepted_intervals+" інтервалів · "+pretty(allocation.coverage_pct,2)+"% тривалості. Виключено: неповні/неузгоджені "+allocation.excluded.missing_or_unaligned+", розбіжність спільних звітів "+allocation.excluded.shared_not_aligned+", ненульова нев’язка "+allocation.excluded.nonzero_residual+"."));
      }
      const sampling=data.sampling?.channels;
      if(sampling){
        const gaps=Object.entries(sampling).filter(([,r])=>r.max_gap_seconds!=null);
        if(gaps.length){
          const longest=Math.max(...gaps.map(([,r])=>Number(r.max_gap_seconds)));
          const names=gaps.filter(([,r])=>Number(r.max_gap_seconds)===longest).map(([k])=>labels[k]||k);
          add(out,element("p","subtle","Найбільший проміжок між записами у врахованих інтервалах: "+pretty(longest/60,1)+" хв · "+names.join(", ")+". Покриття меж лічильників не підтверджує безперервність телеметрії."));
        }
      }
      if(s.channels){const channels=element("div","weather-stats");for(const [key,label] of Object.entries(labels)){const tile=element("div","weather-stat");add(tile,element("small","",label),element("strong","",val(s.channels[key])+" кВт·год"));channels.appendChild(tile);}out.appendChild(channels);}
      out.appendChild(element("h3","","Порівняння приростів лічильників гілок"));
      const scroll=element("div","weather-table-scroll"),table=element("table",""),head=element("thead",""),tr=element("tr",""),rows=element("tbody","");
      for(const label of ["Канал","Однакові прирости","Різні прирости","Недоступні"])tr.appendChild(element("th","",label));head.appendChild(tr);
      for(const [key,r] of Object.entries(data.shared_comparison)){const row=element("tr","");for(const v of [labels[key]||key,r.equal,r.different,r.unavailable])row.appendChild(element("td","",String(v)));rows.appendChild(row);}
      add(table,head,rows);scroll.appendChild(table);out.appendChild(scroll);
      const detail=element("details",""),wrap=element("div","weather-table-scroll"),t=element("table",""),h=element("thead",""),r=element("tr",""),b=element("tbody","");
      detail.appendChild(element("summary","","Інтервали та нев'язка"));
      for(const title of ["Інтервал · Київ","Стан","Надходження, кВт·год","Витрати, кВт·год","Нев'язка, кВт·год"])r.appendChild(element("th","",title));h.appendChild(r);
      const stateLabels={exact:"Точні межі",estimated:"Оцінено",partial:"Часткове покриття",incomplete:"Неповні дані",future:"Майбутній інтервал"};
      for(const item of data.buckets){const row=element("tr","");for(const v of [item.local_key,stateLabels[item.state]||item.state,val(item.balance?.incoming_kwh),val(item.balance?.outgoing_kwh),val(item.balance?.residual_kwh)])row.appendChild(element("td","",v));b.appendChild(row);}
      add(t,h,b);wrap.appendChild(t);detail.appendChild(wrap);out.appendChild(detail);
    }catch(_){if(current(cycle)&&token===revision&&box.open)out.replaceChildren(createEmpty("Баланс недоступний","Перевірте період та повторіть запит."));}
    finally{if(token===revision)run.disabled=false;}
  }
  run.onclick=refresh;box.addEventListener("toggle",()=>{if(box.open)refresh();else{revision++;run.disabled=false;}});
}
function renderInverterAnalytics(cycle,host,devices){
  const box=element("details","product-analytics parallel-inverter-analytics"),controls=element("div","product-analytics-controls"),out=element("div","");
  const date=element("input","");date.type="date";date.setAttribute("aria-label","Дата аналітики інверторів");
  const stamps=devices.flatMap(d=>Object.values(d.values||{}).map(v=>Date.parse(v?.observed_at_utc))).filter(Number.isFinite);
  const anchor=stamps.length?Math.max(...stamps):Date.now();
  const parts=new Intl.DateTimeFormat("en-CA",{timeZone:"Europe/Kyiv",year:"numeric",month:"2-digit",day:"2-digit"}).formatToParts(anchor);
  date.value=["year","month","day"].map(k=>parts.find(p=>p.type===k).value).join("-");
  const run=element("button","rv7-range","Розрахувати аналітику");run.type="button";
  add(controls,date,run);add(box,element("summary","","Аналітика інверторів та MPPT · доба"),controls,out);host.appendChild(box);
  const val=v=>v==null?"—":pretty(Number(v),3);
  let rev=0;
  function table(headers,rows){
    const wrap=element("div","weather-table-scroll"),t=element("table",""),head=element("thead",""),h=element("tr",""),body=element("tbody","");
    for(const label of headers)h.appendChild(element("th","",label));head.appendChild(h);
    for(const values of rows){const r=element("tr","");for(const v of values){const c=element("td","");if(typeof v==="object"&&v!==null)c.appendChild(v);else c.textContent=String(v);r.appendChild(c);}body.appendChild(r);}
    add(t,head,body);wrap.appendChild(t);return wrap;
  }
  function renderResourceComparison(host,profile,requestedDate,token){
    const geometry=profile?.geometry_scenario;
    if(geometry?.basis!=="geometry_plane"||!geometry.parameters)return;
    const details=element("details","parallel-pv-resource"),body=element("div",""),run=element("button","rv7-range","Розрахувати питомий виробіток");
    run.type="button";
    add(details,element("summary","","Питомий виробіток та сонячний ресурс"),element("p","subtle","Паспортні кВтₚ фізичних інверторів, геометрія підключених MPPT, сценарний PR, CAMS та NASA. Відхилення від моделі не є виміряними втратами чи доказом несправності. Лічильники аналізуються окремо від наявності метеоданих."),run,body);host.appendChild(details);
    let revision=0;
    details.addEventListener("toggle",()=>{if(!details.open){revision++;run.disabled=false;}});
    run.onclick=async()=>{
      if(!details.open||!current(cycle)||token!==rev)return;
      const id=++revision,q=new URLSearchParams({date:requestedDate,period:"day",basis:"geometry_plane",thermal:"1",coverage:"completed-v1"});
      for(const [k,v] of Object.entries(geometry.parameters))if(v!=null)q.set(k,String(v));
      run.disabled=true;body.replaceChildren(element("p","subtle","Зіставлення лічильників і сонячного ресурсу…"));
      try{
        const d=await api("/weather/pv-comparison?"+q);
        if(!current(cycle)||token!==rev||id!==revision||!details.open||!details.isConnected)return;
        if(d.coverage_contract!=="completed_intervals_v1"||d.scenario?.basis!=="physical_inverter"||d.date!==requestedDate||d.period!=="day"||!Array.isArray(d.arrays)||d.arrays.length!==2||!d.arrays.every(a=>a.counter_only&&a.common_counter_only&&a.common))throw Error("Invalid physical comparison");
        const rows=d.arrays.map(a=>{
          const cap=d.scenario.arrays.find(i=>i.slot===a.slot)?.kwp,raw=a.counter_only,both=a.common_counter_only,matched=a.common;
          return ["Deye №"+a.slot,val(cap),val(raw.archive_kwh),val(raw.archive_specific_kwh_kwp),raw.hours+"/"+d.completed_hours,val(both.archive_specific_kwh_kwp),both.hours,val(matched.archive_kwh),val(matched.scenario_kwh),val(matched.archive_to_scenario_pct),matched.hours];
        });
        body.replaceChildren(element("p","subtle","Завершені години: "+d.completed_hours+" / "+d.expected_hours+" · майбутні: "+d.future_interval_hours+" · геометрія: "+(d.scenario.orientation_state==="confirmed"?"підтверджена":"попередня або невідома")+". Порівняння з моделлю лише на спільних годинах обох Deye; походження архівних лічильників не верифіковане цим звітом."),
          table(["Інвертор","DC, кВтₚ","Архів, кВт·год","Питомий, кВт·год/кВтₚ","Години лічильника","Спільний питомий, кВт·год/кВтₚ","Спільні години лічильника","Архів на спільному ресурсі, кВт·год","Модель, кВт·год","Архів/модель, %","Спільні години ресурсу"],rows));
      }catch(_){if(current(cycle)&&token===rev&&id===revision&&details.isConnected)body.replaceChildren(createEmpty("Порівняння недоступне","Потрібні фізична топологія та сумісний звіт. Значення не підставляються."));}
      finally{if(id===revision)run.disabled=false;}
    };
  }
  function peakLink(stats,key,device){
    const b=element("button","rv7-range",stats?.max_at?time(stats.max_at):"—");b.type="button";b.disabled=!stats?.max_at;
    b.onclick=()=>{if(stats?.max_at)openArchivePoint(key,stats.max_at,device);};return b;
  }
  async function refresh(){
    if(!box.open||!current(cycle)||!date.value)return;
    const token=++rev;run.disabled=true;out.replaceChildren(element("p","subtle","Читання архіву інверторів…"));
    try{
      const [data,profile]=await Promise.all([api("/parallel/inverter-analytics?"+new URLSearchParams({date:date.value,alignment:"bounded-v1"})),api("/weather/pv-profile").catch(()=>null)]);
      if(!current(cycle)||token!==rev||!box.open)return;
      if(data.state!=="available"){out.replaceChildren(createEmpty("Аналітика недоступна",data.state==="sample_limit"?"Перевищено ліміт вибірки; результат не усічено.":"Немає коректних записів за добу."));return;}
      out.replaceChildren(element("p","subtle",data.frame_count+" часових міток · "+(data.invalid_samples??0)+" некоректних записів · "+(data.conflicting_samples??0)+" суперечливих груп виключено. Середні — за записами, не за тривалістю. PV та AC не дають ККД без повного енергетичного балансу; потужності можуть належати різним сторонам перетворення."));
      out.appendChild(table(["Інвертор","PV сер. / макс., кВт","AC сер. / макс., кВт","Температура сер. / макс., °C","Спільні PV / AC записи","Пік PV · архів"],
        data.inverters.map(d=>["Deye №"+d.slot,val(d.pv.mean)+" / "+val(d.pv.max),val(d.ac_output.mean)+" / "+val(d.ac_output.max),val(d.temperature.mean)+" / "+val(d.temperature.max),d.simultaneous_pv_ac_samples,peakLink(d.pv,"pv_power",d.device_key)])));
      const topology=profile?.topology?.state==="configured"?profile.topology:null;
      const configured=topology&&Array.isArray(topology.trackers)&&Array.isArray(topology.inverters)&&topology.trackers.length===4;
      const tracker=(slot,n)=>configured?topology.trackers.find(t=>Number(t.slot)===Number(slot)&&Number(t.mppt)===Number(n)):null;
      const installed=(slot,n)=>!configured||Number(tracker(slot,n)?.strings)>0;
      add(out,element("h3","",configured?"Підключені MPPT":"Чотири MPPT"),element("p","subtle",configured?"В аналітиці лише фізично підключені трекери; непідключені входи залишаються у технічному каталозі.":"Фізичний паспорт не підтверджено; показано технічні канали, а не встановлені масиви."),table(["Трекер","Потужність сер. / макс., кВт","Напруга сер., В","Струм сер., А","Спільні P/U/I","Активні P/U/I","Макс. |P−UI|, кВт","Пік · архів"],
        data.inverters.flatMap(d=>d.trackers.filter(t=>installed(d.slot,t.mppt)).map(t=>["Deye №"+d.slot+" / MPPT "+t.mppt,val(t.power.mean)+" / "+val(t.power.max),val(t.voltage.mean),val(t.current.mean),t.aligned_triplets,t.active_triplets,val(t.active_absolute_residual_kw.max),peakLink(t.power,"pv"+t.mppt+"_power",d.device_key)]))),
        element("p","subtle","P−UI — різниця збереженої потужності та добутку напруги на струм. Активні точки: P ≥ "+data.active_power_floor_kw+" кВт, U та I > 0. Це перевірка узгодженості показників, не діагноз несправності."));
      if(data.comparison_method!=="mutual_nearest_unique_signal_tolerance_unweighted_v2"||!data.aligned_comparisons)throw Error("Missing aligned comparison contract");
      add(out,element("h3","","Порівняння за узгодженими часовими парами"),element("p","subtle","Взаємно найближчі пари без повторів: до 2 с для потужності й MPPT, до 30 с для температури. Це статистичне зіставлення, не доказ одночасного фізичного вимірювання. Середні за записами."),table(["Показник","Пари","Записи №1 / №2","Розкид / допуск, с","Deye №1 · сер.","Deye №2 · сер.","Макс. абсолютна різниця"],
        [["pv_power","PV, кВт"],["output_power","AC, кВт"],["inverter_temperature","Температура, °C"],["pv1_power","MPPT 1, кВт"],["pv2_power","MPPT 2, кВт"]].map(([k,label])=>{const r=data.aligned_comparisons[k];return [label,r?.matched_pairs??0,(r?.slot1_samples??0)+" / "+(r?.slot2_samples??0),val(r?.max_skew_seconds)+" / "+val(r?.allowed_skew_seconds),val(r?.slot1.mean),val(r?.slot2.mean),val(r?.absolute_difference.max)];})));
      if(configured){
        const matched=data.aligned_comparisons.pv_power;
        const rows=topology.inverters.map(inv=>{
          const kwp=Number(inv.kwp),mean=matched?.["slot"+inv.slot]?.mean;
          return ["Deye №"+inv.slot,val(kwp),val(mean),mean!=null&&Number.isFinite(Number(mean))&&kwp>0?val(Number(mean)/kwp):"—"];
        });
        add(out,element("h3","","Нормована генерація на узгоджених парах"),table(["Інвертор","DC кВтₚ","Середня PV, кВт","кВт / кВтₚ"],rows),
          element("p","subtle","Не питомий виробіток за добу: середня потужність за зіставленими записами / паспортна DC потужність. Різний азимут, нахил, затінення, температура й обмеження можуть пояснювати різницю; це не діагноз несправності."));
        const rows2=topology.trackers.filter(t=>Number(t.strings)>0).map(t=>["Deye №"+t.slot+" / MPPT "+t.mppt,val(t.kwp),String(t.plane??"—")]);
        out.appendChild(table(["Фізичний MPPT","DC кВтₚ","Геометричний масив"],rows2));
        renderResourceComparison(out,profile,date.value,token);
      }
      for(const d of data.inverters)out.appendChild(element("p","subtle","Deye №"+d.slot+" · PV − сума всіх технічних MPPT: середнє "+val(d.pv_minus_mppt_sum_kw.mean)+" кВт · "+d.pv_minus_mppt_sum_kw.count+" спільних записів."));
    }catch(_){if(current(cycle)&&token===rev&&box.open)out.replaceChildren(createEmpty("Аналітика недоступна","Повторіть запит."));}
    finally{if(token===rev)run.disabled=false;}
  }
  date.onchange=()=>{rev++;run.disabled=false;out.replaceChildren(element("p","subtle","Дата змінена. Розрахуйте аналітику."));};
  run.onclick=refresh;box.addEventListener("toggle",()=>{if(box.open)refresh();else{rev++;run.disabled=false;}});
}
function renderAnomalies(cycle,host,devices){
  const box=element("details","product-analytics parallel-anomalies"),controls=element("div","product-analytics-controls"),out=element("div","");
  const date=element("input","");date.type="date";date.setAttribute("aria-label","Дата діагностики аномалій");
  const stamps=devices.flatMap(d=>Object.values(d.values||{}).map(v=>Date.parse(v?.observed_at_utc))).filter(Number.isFinite);
  const parts=new Intl.DateTimeFormat("en-CA",{timeZone:"Europe/Kyiv",year:"numeric",month:"2-digit",day:"2-digit"}).formatToParts(stamps.length?Math.max(...stamps):Date.now());
  date.value=["year","month","day"].map(k=>parts.find(p=>p.type===k).value).join("-");
  const run=element("button","rv7-range","Перевірити аномалії");run.type="button";
  add(controls,date,run);add(box,element("summary","","Діагностика аномалій · доба"),controls,out);host.appendChild(box);
  const names={balance_residual:"Нев'язка енергобалансу",shared_counter_difference:"Розбіжність спільного лічильника",mppt_power_residual:"MPPT: P − UI",pv_sum_residual:"PV: розбіжність суми MPPT",pv_pair_difference:"Різниця PV двох Deye",soc_pair_difference:"Розбіжність SOC",load_above_history:"Споживання вище історичної медіани",counter_reset:"Зменшення лічильника",counter_invalid:"Некоректний лічильник",sample_invalid:"Некоректний запис",sample_conflict:"Суперечливі записи одного каналу",counter_quality:"Перевірка лічильників",sample_quality:"Перевірка записів"};
  const categories={data_quality:"Якість даних",consistency:"Узгодженість",observation:"Спостереження"};
  const units={kWh:"кВт·год",kW:"кВт",percentage_points:"в. п."};
  let rev=0;
  const val=v=>v==null?"—":pretty(Number(v),3);
  function table(headers,rows){
    const wrap=element("div","weather-table-scroll"),t=element("table",""),head=element("thead",""),tr=element("tr",""),body=element("tbody","");
    for(const h of headers)tr.appendChild(element("th","",h));head.appendChild(tr);
    for(const vals of rows){const r=element("tr","");for(const v of vals){const c=element("td","");if(typeof v==="object"&&v!==null)c.appendChild(v);else c.textContent=String(v);r.appendChild(c);}body.appendChild(r);}
    add(t,head,body);wrap.appendChild(t);return wrap;
  }
  async function refresh(){
    if(!box.open||!current(cycle)||!date.value)return;
    const token=++rev;run.disabled=true;out.replaceChildren(element("p","subtle","Зіставлення архівних записів…"));
    try{
      const data=await api("/parallel/anomalies?"+new URLSearchParams({date:date.value,alignment:"bounded-v1",diagnostics:"context-v1"}));
      if(!current(cycle)||token!==rev||!box.open)return;
      out.replaceChildren(element("p","subtle","Діагностика відхилень за архівом вимірювань. Різна конфігурація панелей, обмеження потужності й неповне покриття можуть пояснювати відхилення."));
      const stats=element("div","weather-stats");
      for(const [key,label] of Object.entries(categories)){
        const tile=element("div","weather-stat"),events=data.events.filter(e=>e.category===key);
        add(tile,element("small","",label),element("strong","",String(events.length)),element("small","subtle","Групи за годинами та каналами"));stats.appendChild(tile);}
      add(out,stats,element("p","subtle",(data.diagnostics_version==="context-v1"?data.completed_full_balance_hours+" / "+data.completed_hours:data.full_balance_hours+" / "+data.expected_hours)+" повних завершених годин енергобалансу · "+data.valid_frame_count+" часових міток · "+(data.conflicting_samples??0)+" суперечливих груп виключено. "+(data.sample_state==="sample_limit"?"Ліміт вибірки: перевірки миттєвих показників не виконано.":data.sample_state==="no_data"?"Миттєві записи відсутні.":"PV та SOC: однозначні пари до 2 с у межах години; решта перевірок зберігають свої критерії.")));
      if(data.diagnostics_version==="context-v1"){
        const coverage=element("p","subtle anomaly-coverage","Завершені години: "+data.completed_hours+" із "+data.calendar_hours+" · повний баланс: "+data.completed_full_balance_hours+" · неповні завершені: "+data.completed_incomplete_balance_hours+" · поточна година: "+data.ongoing_hours+" · майбутні: "+data.future_hours+" (не пропуски). Зріз: "+time(data.as_of_utc));
        out.appendChild(coverage);
        const tele=data.telemetry,teleBox=element("section","anomaly-telemetry");
        add(teleBox,element("h3","","Поточна телеметрія"),element("p","subtle","Контроль останнього фізичного кадру та декодованого PV, включно з виміряним нулем. Не є покриттям вибраної історичної доби."));
        const states={fresh:"Свіжі дані",raw_only:"Є сирий кадр, немає свіжого декодування",decoded_only:"Є декодоване значення, немає свіжого сирого кадру",invalid_time:"Некоректний час",stale:"Застарілі записи",no_data:"Немає записів"};
        for(const d of tele?.devices||[])add(teleBox,element("p","subtle","Deye №"+d.slot_no+" · "+(states[d.state]||"Невідомо")+" · сирий кадр: "+(d.last_raw_utc?time(d.last_raw_utc):"—")+" · декодування PV: "+(d.last_decoded_utc?time(d.last_decoded_utc):"—")));
        if(!tele?.devices?.length)teleBox.appendChild(element("p","subtle","Немає підтверджених даних моніторингу."));
        out.appendChild(teleBox);
        const pv=data.pv_context||{},pvBox=element("section","anomaly-pv-context");
        add(pvBox,element("h3","","Контекст сонячної генерації"),element("p","subtle","Абсолютна різниця PV між Deye не використовується як ознака несправності: різні кВтₚ, геометрія, ресурс та обмеження можуть пояснювати різницю."));
        if(pv.configured){
          for(const slot of [1,2]){
            const mean=pv.mean_kw_per_kwp?.[slot];
            add(pvBox,element("p","subtle","Deye №"+slot+" · "+val(pv.installed_kwp?.[slot])+" кВтₚ · нормована середня PV: "+(mean==null?"—":val(mean)+" кВт/кВтₚ")));
          }
          for(const p of pv.planes||[])add(pvBox,element("p","subtle","Масив "+p.plane+" · азимут "+val(p.azimuth)+"° · нахил "+val(p.tilt)+"° · "+val(p.kwp)+" кВтₚ"));
          pvBox.appendChild(element("p","subtle","Пар: "+pv.normalized_pairs+" · геометрія: "+(pv.orientation_state==="confirmed"?"підтверджена":"попередня або невідома")+" · не добовий питомий виробіток і не діагноз."));
        }else pvBox.appendChild(element("p","subtle","Паспорт відсутній; нормалізація та перевірка підключених MPPT не виконані."));
        out.appendChild(pvBox);
      }
      for(const [key,label] of [["pv_power","PV"],["battery_soc","SOC"]]){const r=data.sample_alignment?.[key];if(r)add(out,element("p","subtle",label+" · пари в межах години: "+r.matched_within_hour+" · записів №1 / №2: "+r.slot1_samples+" / "+r.slot2_samples+" · на межі години виключено: "+r.crossed_hour_excluded));}
      const filter=element("select","");filter.setAttribute("aria-label","Категорія аномалій");
      for(const [k,label] of [["all","Усі категорії"],...Object.entries(categories)]){const opt=element("option","",label);opt.value=k;filter.appendChild(opt);}
      const list=element("div","anomaly-events");add(out,filter,list);
      function render(){
        const events=data.events.filter(e=>filter.value==="all"||e.category===filter.value);
        list.replaceChildren();
        if(!events.length){list.appendChild(element("p","subtle","Немає зареєстрованих відхилень у цій категорії. Перевірте кількість виконаних перевірок: нуль перевірок не підтверджує норму."));return;}
        list.appendChild(table(["Година · Київ","Категорія","Перевірка","Канал","Кількість","Відхилення / поріг","Архів"],events.map(e=>{
          const b=element("button","rv7-range",e.peak_at?time(e.peak_at):"—");b.type="button";b.disabled=!(e.signal_key&&e.device_key&&e.peak_at);
          b.onclick=()=>openArchivePoint(e.signal_key,e.peak_at,e.device_key);
          const unit=units[data.thresholds?.[e.rule]?.unit]||"";
          return [e.local_key,categories[e.category]||e.category,names[e.rule]||e.rule,(e.slot?"Deye №"+e.slot+" · ":"")+(e.signal_key||"Станція"),e.count,val(e.value)+" / "+val(e.threshold)+" "+unit,b];
        })));
      }
      filter.onchange=render;render();
      const detail=element("details","");detail.appendChild(element("summary","","Покриття перевірок і пороги"));
      const checks=new Set([...Object.keys(data.thresholds||{}),...Object.keys(data.evaluated||{})]);
      detail.appendChild(table(["Правило","Виконано","Абсолютний поріг","Відносний поріг"],[...checks].map(k=>{const p=data.thresholds?.[k];return [names[k]||k,data.evaluated?.[k]||0,p?val(p.absolute)+" "+(units[p.unit]||p.unit):"—",p?val(Number(p.relative)*100)+"%":"—"];})));
      const screen=data.pv_context?.mppt_screen;
      if(screen?.trackers?.length){
        const section=element("section","anomaly-mppt-screen");
        add(section,element("h4","","Узгодженість MPPT за добу"),
          element("p","subtle","У комплекті P, U та I мають однаковий час. Неповні мітки містять лише частину придатних значень. Перевірка порога починається від 100 Вт за P або U × I."),
          table(["Вхід","Комплектів","Неповних міток","P = 0","I = 0","Поза округленням","Інший крок","Перевірено","Понад поріг"],
            screen.trackers.map(t=>["Deye №"+t.slot+" / MPPT "+t.mppt,t.complete,t.partial,t.zero_power,t.zero_current,t.outside_rounding,t.off_grid,t.screened,t.over_threshold])),
          element("p","subtle","Для оцінки округлення прийнято найближчий крок 1 Вт, 0,1 В та 0,1 А. Значення з іншим кроком вилучено з цієї оцінки. Вихід за межі округлення сам по собі не свідчить про несправність."),
          element("h4","","Сумарна PV та потужність підключених MPPT"),
          table(["Інвертор","Входи MPPT","Повних міток","Неповних міток","Перевірено","Понад поріг"],
            screen.pv_sums.map(t=>["Deye №"+t.slot,t.inputs.join(", "),t.complete,t.incomplete,t.screened,t.over_threshold])),
          element("p","subtle","Зіставлено архівні сигнали одного інвертора за спільною міткою. Сумарна PV може походити з тих самих регістрів. Фізична точність потребує окремої перевірки."));
        detail.appendChild(section);
      }
      add(detail,element("p","subtle","Для числових відхилень використовується більший з абсолютного та відносного порогів. Пороги сценарні, не паспортні. Профіль споживання — медіана до "+data.history_days+" попередніх завершених діб."));out.appendChild(detail);
    }catch(_){if(current(cycle)&&token===rev&&box.open)out.replaceChildren(createEmpty("Діагностика недоступна","Повторіть запит."));}
    finally{if(token===rev)run.disabled=false;}
  }
  date.onchange=()=>{rev++;run.disabled=false;out.replaceChildren(element("p","subtle","Дата змінена. Повторіть діагностику."));};
  run.onclick=refresh;box.addEventListener("toggle",()=>{if(box.open)refresh();else{rev++;run.disabled=false;}});
}
async function renderParallel(cycle) {
  addStatusMessage();
  section("Паралельна система Deye",
    "SUN-20K-SG05LP3-EU-SM2 · два інвертори · спільна АКБ");
  const howto=element("a","parallel-open-link","Схема RS485, Unit ID і налаштування TRB145");
  howto.href="#/settings";
  main.appendChild(howto);
  let devices;
  try { devices = await fetchParallelDevices(cycle,true); }
  catch (_error) {
    main.appendChild(createEmpty("Не вдалося прочитати інвертори",
      "Перевірте MySQL і повторіть запит."));
    return;
  }
  if (!current(cycle)) return;
  if (!devices?.length) {
    main.appendChild(createEmpty("Інверторів у базі поки немає",
      "Після очищення бази дані з'являться після першого завантаження."));
    return;
  }
  const strip=element("section","product-analytics pair-strip");
  const model=window.RakursV7Model;
  let snapshot=model.snapshot({devices,status:state.status}),system=model.systemProjection(snapshot);
  const provenance=element("p","subtle pair-provenance");
  main.appendChild(provenance);
  const freshness=element("div","weather-stats");
  function paintLiveSummary(nextDevices){
  const telemetry=model.telemetryState(snapshot),reports=snapshot.reports;
  provenance.textContent=telemetry.link+" · "+telemetry.data+" · "+(system.at?time(system.at):"Немає координати спільного пакета");
  freshness.replaceChildren();strip.replaceChildren();
  for(const d of nextDevices){
    const stamps=Object.values(d.values||{}).map(v=>Date.parse(v?.observed_at_utc)).filter(Number.isFinite);
    const last=stamps.length?Math.max(...stamps):null,age=last===null?null:(Date.now()-last)/1000;
    const status=d.telemetry_error?"Помилка читання":age===null?"Немає записів":age< -60?"Некоректний час":age<=120?"Свіжі записи":age<=600?"Затримка":"Архівні записи";
    const tile=element("div","weather-stat");
    add(tile,element("small","","Deye №"+d.slot_no+" · "+status),element("strong","",last===null?"—":time(new Date(last).toISOString())),element("small","subtle",age!==null&&age>=0?"Останній запис інвертора · давність: "+(age<3600?Math.max(0,Math.round(age/60))+" хв":pretty(age/3600,1)+" год"):"Останній запис інвертора"));
    freshness.appendChild(tile);
  }
  for(const [key,label] of [["load_power","Офіс"],["grid_power","Мережа"],["battery_power","АКБ"],["battery_soc","Заряд АКБ"]]){
    const card=element("div","pair-shared"),report=reports?.[key],value=system.values[key];
    const note=value?(key==="battery_soc"?"MASTER · Deye №1":"Узгоджена сума звітів · фізичний підсумок не підтверджений"):"Немає узгодженого пакета";
    const detail=value?value.sample_times_utc.map((t,i)=>"Deye №"+(i+1)+": "+time(t)).join(" · "):report?.reading?.valid?"Окремий звіт Deye №1: "+model.fmt(report.reading)+" · "+time(report.reading.observed_at_utc):"Немає придатного звіту";
    add(card,element("small","",label),element("strong","",value?model.pairedMetricText(value):"—"),element("span","subtle",detail),element("span","pair-report "+(value?"":"pair-report-warning"),note));
    card.title=note+" · "+detail;strip.appendChild(card);
  }
  }
  main.appendChild(freshness);
  paintLiveSummary(devices);
  const evidence=element("details","product-analytics pair-field-freshness"),evidenceWrap=element("div","weather-table-scroll"),evidenceTable=element("table",""),evidenceHead=element("thead",""),evidenceRow=element("tr",""),evidenceBody=element("tbody","");
  const freshnessNote=element("p","subtle");
  add(evidence,element("summary","","Свіжість ключових показників"),freshnessNote);
  for(const name of ["Показник","Значення","Стан","Фактичні вимірювання · Київ","Давність, с"])evidenceRow.appendChild(element("th","",name));evidenceHead.appendChild(evidenceRow);
  const fields=()=>[["PV · Deye №1",snapshot.sources[0]?.reading],["PV · Deye №2",snapshot.sources[1]?.reading],
    ...[["pv_power","PV · сума"],["load_power","Офіс"],["grid_power","Мережа"],["battery_power","АКБ"],["battery_soc","SOC MASTER"],["battery_current","Струм АКБ"],["generator_power","Генератор"]].map(([k,label])=>[label,system.values[k]])];
  const states={fresh:"Свіжий запис",stale:"Застарілий запис",missing:"Немає підтверджених даних",invalid_time:"Некоректний час"};
  const freshnessRows=fields().map(([label,value])=>{
    const tr=element("tr","");
    const cells=[label,model.pairedMetricText(value),"—","—","—"].map(v=>element("td","",v));
    add(tr,...cells);
    evidenceBody.appendChild(tr);return {tr,cells};
  });
  let freshnessTimer=null;
  function refreshFreshness(){
    const now=Date.now();
    freshnessNote.textContent="Знімок: "+cleanTimestamp(model.displayTime(new Date(snapshot.now_utc_ms).toISOString()))+" · стан на "+cleanTimestamp(model.displayTime(new Date(now).toISOString()))+". Поріг 120 с. Давність за найстарішим фактичним виміром.";
    const nextFields=fields();
    for(const [i,{tr,cells}] of freshnessRows.entries()){
      const value=nextFields[i][1];cells[1].textContent=model.pairedMetricText(value);
      const f=model.readingFreshness(value,now);
      tr.dataset.freshness=f.state;cells[2].textContent=states[f.state];
      cells[3].textContent=f.stamps.filter(Boolean).map(x=>cleanTimestamp(model.displayTime(x))).join(" · ")||"—";
      cells[4].textContent=model.formatNumber(f.oldest_seconds,3);
    }
  }
  function tickFreshness(){
    freshnessTimer=null;
    if(!current(cycle)||!evidence.isConnected||!evidence.open)return;
    refreshFreshness();freshnessTimer=root.setTimeout(tickFreshness,5000);
  }
  refreshFreshness();
  evidence.addEventListener("toggle",()=>{if(freshnessTimer!==null){root.clearTimeout(freshnessTimer);freshnessTimer=null;}if(evidence.open)tickFreshness();});
  add(evidenceTable,evidenceHead,evidenceBody);evidenceWrap.appendChild(evidenceTable);evidence.appendChild(evidenceWrap);
  const comparison=element("section","product-analytics pair-comparison");
  const grid = element("div", "parallel-devices");
  const liveBalance=element("section","product-analytics pair-live-balance");
  let residualBaseline;
  function paintLiveBalance(){
  liveBalance.replaceChildren();
  const balance=system.balance;
  add(liveBalance,element("h2","","Миттєвий баланс · Генератор"),element("p","subtle",balance.state==="available"?"Оцінка на тому самому пакеті, що на головній. Фізичний підсумок не підтверджений. Нев’язка не є виміряними втратами; звіт p3_0195 рахується з тих самих потужностей (АКБ + PV − вихід інвертора), тому пояснює нев’язку, а не перевіряє її. Статус оцінює відхилення від звичайної нічної нев’язки (власне споживання інверторів).":"Немає повного підтвердженого пакета з генератором; баланс не розраховано."));
  if(balance.state==="available"){
    const tiles=element("div","weather-stats");
    const baseline=residualBaseline?.state==="available"?{kw:residualBaseline.baseline_kw}:null;
    const review=model.uiBalanceReview(balance,null,system.losses,baseline);
    const tilesList=[["PV",system.values.pv_power?.number],["Генератор",system.values.generator_power?.number],["Надходження",balance.incoming],["Витрати",balance.outgoing],["Нев’язка",balance.residual]];
    if(review.lossKw!==null)tilesList.push(["Втрати інверторів (звіт Deye)",review.lossKw]);
    if(review.baselineKw!==null)tilesList.push(["Звичайна нев’язка (ніч, 7 діб)",review.baselineKw],["Відхилення від звичайної",review.deviationKw]);
    for(const [label,v] of tilesList){
      const tile=element("div","weather-stat");add(tile,element("small","",label),element("strong","",v==null?"—":model.pretty(v,3)+" кВт"));tiles.appendChild(tile);
    }
    add(liveBalance,tiles,element("p","subtle","Координата пакета: "+time(system.at)+" · Δt "+model.pretty(balance.span_seconds,3)+" с"));
  }
  }
  if(system.balance?.state==="available")Promise.resolve().then(()=>api("/energy/balance?method=night-baseline-v1")).then(value=>{residualBaseline=value;if(current(cycle)&&liveBalance.isConnected)paintLiveBalance();},()=>{});
  paintLiveBalance();
  add(main,strip,liveBalance,evidence,grid,comparison);
  renderEnergyBalance(cycle,main,devices);
  renderInverterAnalytics(cycle,main,devices);
  renderAnomalies(cycle,main,devices);
  renderPairComparison(comparison,devices,cycle).catch(()=>{if(current(cycle))comparison.appendChild(createEmpty("Історія порівняння недоступна","Спробуйте оновити сторінку."));});
  const liveDevicePainters=new Map();
  await Promise.all(devices.map(async (device,i) => {
    const query = "?device=" + encodeURIComponent(device.device_key);
    const card = element("article", "parallel-device");
    const heading = element("div", "parallel-device-head");
    const deviceState=element("span","parallel-state");
    add(heading,element("strong","parallel-device-name",deviceLabel(device,i)),deviceState);
    card.appendChild(heading);
    card.appendChild(element("p", "parallel-device-model",
      device.model || "SUN-20K-SG05LP3-EU-SM2"));
    const metrics = element("div", "parallel-metric-list");
    const fieldsToShow = [["pv_power","Генерація PV"],["output_power","Вихід AC (− споживання)"],["inverter_temperature","Температура"]];
    const commonStamp=element("p","subtle");
    card.appendChild(commonStamp);
    function paintDevice(next){
      const v=next?.values||{};
      deviceState.textContent=!next||next.telemetry_error?"Недоступно":Object.values(v).some(r=>r?.value_decimal!=null)?"Є показники":"Очікування показників";
      const stamps=new Set(fieldsToShow.map(([key])=>v[key]?.observed_at_utc));
      const sharedTime=stamps.size===1&&v.pv_power?.observed_at_utc;
      commonStamp.hidden=!sharedTime;commonStamp.textContent=sharedTime?cleanTimestamp(storedDeviceNote(v.pv_power)):"";
      metrics.replaceChildren();
      for(const [key,label] of fieldsToShow){
        const tile=element("div","parallel-reading");
        add(tile,element("small","",label),element("strong","",deviceReading(v,key)));
        if(!sharedTime)tile.appendChild(element("span","",cleanTimestamp(storedDeviceNote(v[key]))));
        metrics.appendChild(tile);
      }
    }
    paintDevice(device);liveDevicePainters.set(device.device_key,paintDevice);
    card.appendChild(metrics);
    const open=element("button","rv7-range equipment-open-inverter","Сторінка інвертора");open.type="button";
    open.addEventListener("click",()=>{
      state.selectedDeviceKey=device.device_key;state.selectedSlotNo=Number(device.slot_no);
      try{root.localStorage.setItem("rakurs.selectedDeye",device.device_key);}catch(_error){}
      root.location.hash="#/inverter";
    });
    card.appendChild(open);grid.appendChild(card);
    const result = await Promise.allSettled([
      api("/parallel/modbus-fields" + query),
      api("/parallel/raw" + query + "&limit=1"),
      api("/parallel/events" + query),
    ]);
    if (!current(cycle)) return;
    const [fields, raw, events] = result;
    const fieldList = fields.status === "fulfilled" ?
      (fields.value.fields || []) : [];
    const info = element("div", "parallel-demo-counters");
    for (const [label, count] of [
      ["Поля Modbus", fields.status === "fulfilled" ? fieldList.length : "—"],
      ["Регістри останнього кадру", raw.status === "fulfilled" ? raw.value.total : "—"],
      ["Останні події (до 50)", events.status === "fulfilled" ? (events.value.events || []).length : "—"]
    ]) {
      const item = element("div", "parallel-demo-counter");
      add(item, element("strong", "", String(count || 0)),
        element("small", "", label));
      info.appendChild(item);
    }
    card.appendChild(info);
    const rawPanel = element("details", "parallel-raw-viewer");
    rawPanel.appendChild(element("summary", "", "Регістри Modbus"));
    const rawArea = element("div", "parallel-raw-table");
    rawPanel.appendChild(rawArea);
    const rawMore = element("button", "more-button", "Показати регістри");
    rawMore.type = "button";
    rawPanel.appendChild(rawMore);
    card.appendChild(rawPanel);
    let rawOffset = 0;
    const totalRaw = raw.status === "fulfilled" ? Number(raw.value.total || 0) : 0;
    const pollUid = raw.status === "fulfilled" ? (raw.value.poll?.poll_uid || "") : "";
    async function loadRaw() {
      rawMore.disabled = true;
      try {
        const data = (await api("/parallel/raw" + query +
            "&limit=200&offset=" + rawOffset +
            (pollUid ? "&poll_uid=" + encodeURIComponent(pollUid) : ""))).raw_registers || [];
        if (!current(cycle)) return;
        for (const entry of data) {
          const row = element("div", "parallel-raw-row");
          add(row, element("code", "", String(entry.register_address)),
            element("span", "", "FC" + entry.function_code),
            element("strong", "", String(entry.raw_uint16)));
          rawArea.appendChild(row);
        }
        rawOffset += data.length;
        rawMore.textContent = "Показано " + rawOffset + " із " + totalRaw +
          (rawOffset < totalRaw ? " · ще 200" : "");
        rawMore.hidden = rawOffset >= totalRaw || data.length === 0;
      } catch (_error) {
        rawArea.appendChild(createEmpty("Регістри недоступні",
          "Не вдалося прочитати записи MySQL."));
      } finally {
        if (current(cycle)) rawMore.disabled = false;
      }
    }
    rawMore.addEventListener("click", loadRaw);
    if(raw.status!=="fulfilled"){
      rawMore.hidden=true;rawArea.appendChild(createEmpty("Регістри недоступні","Помилка API. Оновіть сторінку."));
    }else if (!totalRaw) {
      rawMore.hidden = true;
      rawArea.appendChild(createEmpty("Регістри відсутні",
        "Поки немає збережених регістрів для цього інвертора."));
    }else{
      const poll=raw.value.poll;
      rawPanel.insertBefore?.(element("p","subtle","Остання збережена сесія · "+(poll?.observed_at_utc?time(poll.observed_at_utc):"час невідомий")+" · "+(poll?.quality||"якість невідома")),rawArea);
    }

    const allPanel=element("details","parallel-raw-viewer parallel-register-coverage");
    allPanel.appendChild(element("summary","","Усі зчитані регістри"));
    const allNote=element("p","subtle","Останнє збережене значення кожної адреси; часові мітки можуть відрізнятися.");
    const allArea=element("div","parallel-raw-table");
    const allMore=element("button","more-button","Завантажити всі доступні адреси");
    allMore.type="button";
    add(allPanel,allNote,allArea,allMore);card.appendChild(allPanel);
    let allRows=null,allOffset=0;
    allMore.onclick=async()=>{
      allMore.disabled=true;
      try{
        if(allRows===null){
          const data=await api("/parallel/raw-latest"+query);
          if(!current(cycle))return;
          allRows=data.raw_registers||[];
          allNote.textContent="Зчитано "+data.observed_addresses+" із "+data.catalog_addresses+
            " адрес каталогу. Час наведено окремо для кожного значення.";
          if(!allRows.length)allArea.appendChild(createEmpty("Очікування показників","Сирі значення ще не надійшли."));
        }
        for(const entry of allRows.slice(allOffset,allOffset+200)){
          const row=element("div","parallel-raw-row");
          add(row,element("code","",String(entry.register_address)),
              element("span","","FC"+entry.function_code),
              element("strong","",String(entry.raw_uint16)),
              element("small","",entry.observed_at_utc?time(entry.observed_at_utc):"—"));
          allArea.appendChild(row);
        }
        allOffset=Math.min(allRows.length,allOffset+200);
        allMore.textContent="Показано "+allOffset+" із "+allRows.length+(allOffset<allRows.length?" · ще 200":"");
        allMore.hidden=allOffset>=allRows.length;
      }catch(error){
        if(current(cycle))allNote.textContent="Не вдалося отримати регістри MySQL.";
      }finally{if(current(cycle))allMore.disabled=false;}
    };

    const fieldPanel = element("details", "parallel-raw-viewer parallel-field-viewer");
    fieldPanel.appendChild(element("summary", "",
      "Параметри Modbus — " + (fields.status==="fulfilled"?fieldList.length:"недоступні")));
    const fieldArea = element("div", "parallel-raw-table");
    fieldPanel.appendChild(fieldArea);
    const fieldMore = element("button", "more-button", "Показати параметри");
    fieldMore.type = "button";
    fieldPanel.appendChild(fieldMore);
    card.appendChild(fieldPanel);
    let fieldOffset = 0;
    function loadFields() {
      for (const entry of fieldList.slice(fieldOffset, fieldOffset + 80)) {
        const row = element("div", "parallel-field-row");
        const shown = entry.value_decimal !== null &&
          entry.value_decimal !== undefined ? number(entry.value_decimal) :
          (entry.value_text || "—");
        add(row, element("code", "", entry.field_key),
          element("span", "", entry.field_name),
          element("strong", "", shown + " " + (entry.unit || "")));
        fieldArea.appendChild(row);
      }
      fieldOffset += Math.min(80, fieldList.length - fieldOffset);
      fieldMore.textContent = "Показано " + fieldOffset + " із " + fieldList.length;
      fieldMore.hidden = fieldOffset >= fieldList.length;
    }
    fieldMore.addEventListener("click", loadFields);
    if(fields.status!=="fulfilled"){
      fieldMore.hidden=true;fieldArea.appendChild(createEmpty("Параметри недоступні","Помилка API. Оновіть сторінку."));
    }else if (!fieldList.length) {
      fieldMore.hidden = true;
      fieldArea.appendChild(createEmpty("Поля Modbus відсутні",
        "Для цього інвертора немає записів каталогу."));
    }
  }));
  // One read cycle at a time; never re-render archive controls or charts.
  async function liveTick(){
    if(!current(cycle)||!strip.isConnected)return;
    try{
      if(!document.hidden){
        const [pair,status]=await Promise.allSettled([fetchParallelDevices(cycle,true),api("/status")]);
        if(!current(cycle)||!strip.isConnected)return;
        const next=pair.status==="fulfilled"&&Array.isArray(pair.value)?pair.value:[];
        const nextStatus=status.status==="fulfilled"?status.value:null;
        const safe=next.length===2?next:devices.map(d=>({...d,values:{},paired_snapshot:null,telemetry_error:true}));
        snapshot=model.snapshot({devices:safe,status:nextStatus});system=model.systemProjection(snapshot);
        paintLiveSummary(safe);paintLiveBalance();refreshFreshness();
        for(const [key,paint] of liveDevicePainters)paint(safe.find(d=>d.device_key===key));
      }
    }catch(_error){
      // Preserve the last accepted snapshot if painting fails; do not reject a timer promise.
    }finally{
      if(current(cycle)&&strip.isConnected&&typeof root.setTimeout==="function")root.setTimeout(liveTick,30000);
    }
  }
  if(current(cycle)&&strip.isConnected&&typeof root.setTimeout==="function")root.setTimeout(liveTick,30000);
}
    return Object.freeze({renderParallel});
  }
  root.RakursParallelRoutes=Object.freeze({create});
})(window);


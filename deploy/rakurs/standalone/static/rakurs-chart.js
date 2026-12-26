"use strict";
/* RAKURS local ECharts 6.1.0 adapter. Pure history coordinates are exported for tests.
   Every point is a measured timestamp or an explicit null gap. */
(function(root,factory){
 const api=factory(root);
 if(typeof module==="object"&&module.exports)module.exports=api;
 else root.RakursChart=api;
})(typeof window!=="undefined"?window:globalThis,function(root){
 const M=root.RakursV7Model;
 function micros(stamp){
  if(typeof stamp!=="string"||!/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?Z$/.test(stamp))return NaN;
  const ms=Date.parse(stamp);if(!Number.isFinite(ms))return NaN;
  const fraction=(stamp.match(/\.(\d+)Z$/)?.[1]||"").padEnd(6,"0");
  return ms*1000+Number(fraction.slice(3));
 }
 function nearest(values,target){
  if(!values.length||!Number.isFinite(target))return -1;
  let lo=0,hi=values.length-1;
  while(lo<hi){const mid=(lo+hi)>>1;if(values[mid]<target)lo=mid+1;else hi=mid;}
  return lo>0&&target-values[lo-1]<=values[lo]-target?lo-1:lo;
 }
 function displayNumber(point,id){
  if(!point||!Number.isFinite(point.number))return null;
  const u=String(point.unit||"").trim();
  if(id==="soc")return u==="%"&&point.number>=0&&point.number<=100?point.number:null;
  if(u==="кВт"||u==="kW")return point.number;
  if(u==="Вт"||u==="W")return point.number/1000;
  return null;
 }
 // Read-only cursor lookup. Sorted normalized points retain their own timestamp.
 function priorPoint(points,stamp,maxAgeUs=90000000){
  if(!Array.isArray(points)||!Number.isFinite(maxAgeUs)||maxAgeUs<0)return null;
  const t=micros(stamp);if(!Number.isFinite(t))return null;
  let lo=0,hi=points.length;
  while(lo<hi){const mid=(lo+hi)>>>1;if(micros(points[mid].timestamp)<=t)lo=mid+1;else hi=mid;}
  const p=points[lo-1],lag=p?t-micros(p.timestamp):NaN;
  return Number.isFinite(lag)&&lag>=0&&lag<=maxAgeUs?p:null;
 }
 function lagLabel(point,stamp){
  if(!point)return "";
  const lag=micros(stamp)-micros(point.timestamp);
  if(!Number.isFinite(lag)||lag<=0)return "";
  return " · −"+(lag<1000000?"<1":Math.ceil(lag/1000000))+" с";
 }
 // bridgeUs>0 returns dashed connector segments across runs of missing points
 // that are at most that wide; the measured line itself still breaks there.
 function lineData(points,origin,id,maxGapUs=null,bridgeUs=0,tailFromUs=null){
  const input=points.map(p=>({x:micros(p.timestamp)-origin,y:displayNumber(p,id)})).filter(p=>Number.isFinite(p.x)).sort((a,b)=>a.x-b.x);
  const intervals=input.slice(1).map((p,i)=>p.x-input[i].x).filter(n=>n>0).sort((a,b)=>a-b);
  const cadence=intervals.length?intervals[Math.floor((intervals.length-1)/2)]:0;
  const maxGap=maxGapUs??Math.max(1200000000,3*cadence);
  const data=[],isolated=[];
  for(let i=0;i<input.length;i++){
   const p=input[i],prev=input[i-1],next=input[i+1];
   if(prev&&p.x-prev.x>maxGap)data.push([(prev.x+p.x)/2,null]);
   data.push([p.x,p.y]);
   if(p.y!==null&&(!prev||prev.y===null||p.x-prev.x>maxGap)&&(!next||next.y===null||next.x-p.x>maxGap))isolated.push([p.x,p.y]);
  }
  const bridges=[];
  if(bridgeUs>0){
   let last=-1;
   for(let i=0;i<input.length;i++){
    if(input[i].y===null)continue;
    if(last>=0&&i-last>1&&input[i].x-input[last].x<=bridgeUs)bridges.push([[input[last].x,input[last].y],[input[i].x,input[i].y]]);
    last=i;
   }
  }
  // Preliminary tail: on a minute grid the last two minutes can still be completed by late decoder writes, so they are
  // drawn dashed and as a separate series. Coarser grids are not split.
  let tail=[];
  if(tailFromUs!==null&&cadence>0&&cadence<=90000000){
   const k=data.findIndex(d=>d[0]>=tailFromUs);
   if(k>0&&k<data.length){tail=data.slice(k-1);data.length=k;}
  }
  return {data,isolated,bridges,tail};
 }
 // Compute tick spacing for the visible zoom window, not the original
 // full archive. Keep local calendar dates across midnight and DST.
 function timeAxisSpec(origin,last,width,zoom){
  const small=width<520,a=origin+last*((zoom?.start??0)/100),b=origin+last*((zoom?.end??100)/100);
  const span=(b-a)/1000;
  const dayFormat=new Intl.DateTimeFormat("uk-UA",{timeZone:"Europe/Kyiv",day:"2-digit",month:"2-digit",year:"numeric"});
  const crossesDay=dayFormat.format(new Date(a/1000))!==dayFormat.format(new Date(b/1000));
  const zone="Europe/Kyiv";
  const dtf=new Intl.DateTimeFormat("uk-UA",{timeZone:zone,...(span>=180*86400000?{month:"short",year:"numeric"}:span>=7*86400000?{day:"2-digit",month:"2-digit"}:{hour:"2-digit",minute:"2-digit",...(span<120000?{second:"2-digit"}:{})})});
  const shortDate=new Intl.DateTimeFormat("uk-UA",{timeZone:zone,day:"2-digit",month:"2-digit"});
  const tickSteps=[1,5,10,15,30,60,120,300,600,900,1800,3600,7200,10800,21600,43200,86400,172800,259200,604800].map(sec=>sec*1000000);
  const interval=tickSteps.find(n=>n>=(b-a)/(small?3:6))||tickSteps.at(-1);
  return {interval,formatter:x=>{
    const t=origin+x,d=new Date(t/1000),label=dtf.format(d);
    if(span>=7*86400000||!crossesDay)return label;
    return t-interval<a||dayFormat.format(d)!==dayFormat.format(new Date((t-interval)/1000))?shortDate.format(d)+" "+label:label;
  }};
 }
 function create(host,onPick,options={}){
  if(!root.echarts||root.echarts.version!=="6.1.0"||!host?.isConnected)return null;
  const chart=root.echarts.init(host,null,{renderer:"canvas",devicePixelRatio:Math.min(2,root.devicePixelRatio||1)});
  // Named gaps: a small HTML label over the band (a narrow markArea cannot hold a readable text).
  let gapLabelSpec=[];
  const paintGapLabels=()=>{
   try{
    if(getComputedStyle(host).position==="static")host.style.position="relative";
    let layer=host.querySelector(":scope > .rv7-gap-overlay");
    if(!gapLabelSpec.length){layer?.remove();return;}
    if(!layer){layer=document.createElement("div");layer.className="rv7-gap-overlay";layer.setAttribute("aria-hidden","true");host.appendChild(layer);}
    const rect=chart.getModel().getComponent("grid",0)?.coordinateSystem?.getRect();
    if(!rect){layer.replaceChildren();return;}
    const left=rect.x,right=rect.x+rect.width,labels=[];let edge=-1e9;
    for(const g of gapLabelSpec){
     const x1=chart.convertToPixel({xAxisIndex:0},g.a),x2=chart.convertToPixel({xAxisIndex:0},g.b);
     if(!Number.isFinite(x1)||!Number.isFinite(x2)||x2<left||x1>right)continue;
     const pill=document.createElement("span");pill.className="rv7-gap-pill";pill.textContent=g.span+" · обрив зв’язку";
     const w=pill.textContent.length*6.4+20,mid=(Math.max(x1,left)+Math.min(x2,right))/2,x=Math.max(left,Math.min(right-w,mid-w/2));
     if(x<edge+4)continue;
     edge=x+w;pill.style.left=x.toFixed(1)+"px";pill.style.top=(rect.y+4).toFixed(1)+"px";labels.push(pill);
    }
    layer.replaceChildren(...labels);
   }catch(_error){}
  };
  chart.on("finished",paintGapLabels);
  let state=null,disposed=false,rangeKey="",zoom=null,refresh=null,lastLayout=null,overlay=!!options.overlay,layoutInput=null;
  const pointCache=new WeakMap();
  let energyInterval=null;
  function intervalArea(){
   if(!state||!energyInterval)return [];
   const origin=micros(state.timestamps[0]),end=state.coords.at(-1);
   const a=Math.max(0,energyInterval.start*1000-origin),b=Math.min(end,energyInterval.end*1000-origin);
   return b>a?[[{xAxis:a},{xAxis:b}]]:[];
  }
  function setInterval(next){
   const previous=energyInterval;
   energyInterval=next&&Number.isFinite(next.start)&&Number.isFinite(next.end)&&next.end>next.start?{start:next.start,end:next.end}:null;
   if(!state||disposed)return false;
   const data=intervalArea();
   if(previous?.start===energyInterval?.start&&previous?.end===energyInterval?.end)return !!data.length;
   host.dataset.energyInterval=energyInterval?(data.length?"visible":"outside"):"";
   chart.setOption({series:Array.from({length:state.hasSoc?2:1},(_,i)=>({id:"cursor-"+i,markArea:{data}}))},{notMerge:false,lazyUpdate:false});
   return !!data.length;
  }
  const resize=()=>{if(!disposed&&host.clientWidth>0&&host.clientHeight>0){chart.resize();if(layoutInput&&(layoutInput.width<520)!==(host.clientWidth<520))refresh?.();}};
  const observer=typeof ResizeObserver==="function"?new ResizeObserver(resize):null;observer?.observe(host);
  const themeObserver=typeof MutationObserver==="function"?new MutationObserver(()=>{if(refresh)refresh();}):null;
  if(root.document?.body)themeObserver?.observe(root.document.body,{attributes:true,attributeFilter:["data-theme"]});
  chart.on("datazoom",()=>{const z=chart.getOption().dataZoom?.[0];if(!z)return;zoom={start:z.start,end:z.end};if(!state||!state.coords.length)return;const spec=timeAxisSpec(micros(state.timestamps[0]),Math.max(1,state.coords.at(-1)),host.clientWidth||400,zoom);chart.setOption({xAxis:Array.from({length:state.hasSoc?2:1},()=>({interval:spec.interval,axisLabel:{formatter:spec.formatter}}))},{notMerge:false,lazyUpdate:true,silent:true});});
  chart.getZr().on("click",e=>{
   if(!state)return;
   const xy=[e.offsetX,e.offsetY],gridIndex=chart.containPixel({gridIndex:0},xy)?0:state.hasSoc&&chart.containPixel({gridIndex:1},xy)?1:-1;
   if(gridIndex<0)return;
   const coord=chart.convertFromPixel({gridIndex},xy);
   const index=nearest(state.coords,Array.isArray(coord)?coord[0]:NaN);
   if(index>=0)onPick(state.timestamps[index]);
  });
  function update(present,timestamps,selected){
   if(disposed||!timestamps.length)return;
   const sameInput=layoutInput&&layoutInput.overlay===overlay&&layoutInput.timestamps===timestamps&&layoutInput.width===(host.clientWidth||400)&&layoutInput.present.length===present.length&&present.every((l,i)=>l===layoutInput.present[i]);
   if(sameInput&&state&&lastLayout){
    if(host.dataset.selected===(selected||""))return;
    const idx=state.indexByStamp.get(selected),x=idx===undefined?null:state.coords[idx];
    const series=present.map(l=>{const v=displayNumber(pointCache.get(l.points)?.byStamp.get(selected),l.id);return {id:l.id+"-selected",data:v!==null&&x!==null?[[x,v]]:[]};});
    for(let i=0;i<(state.hasSoc?2:1);i++)series.push({id:"cursor-"+i,markLine:{data:x===null?[]:[{xAxis:x}]}});
    chart.setOption({series},{notMerge:false,lazyUpdate:false});
    host.dataset.selected=selected||"";
    refresh=()=>{layoutInput=null;update(present,timestamps,selected);};
    return;
   }
   layoutInput={overlay,timestamps,width:host.clientWidth||400,present};
   const origin=micros(timestamps[0]),coords=timestamps.map(t=>micros(t)-origin);
   if(!Number.isFinite(origin)||coords.some(x=>!Number.isFinite(x)))throw Error("Unsupported archive timestamps");
   const last=Math.max(1,coords.at(-1)),key=timestamps[0]+"|"+timestamps.at(-1);
   if(key!==rangeKey){zoom=null;rangeKey=key;}
   const selectedIndex=timestamps.indexOf(selected),selectedX=selectedIndex>=0?coords[selectedIndex]:null;
   const hasSoc=present.some(l=>l.id==="soc"),hasPower=present.some(l=>l.id!=="soc");
   state={timestamps,coords,indexByStamp:new Map(timestamps.map((t,i)=>[t,i])),hasSoc:hasSoc&&hasPower&&!overlay};
   const css=getComputedStyle(host),color=name=>css.getPropertyValue(name).trim();
   const resolve=value=>value.startsWith("var(")?color(value.slice(4,-1)):value;
   const ink=color("--v7-ink"),muted=color("--v7-muted"),border=color("--v7-line"),bg=color("--v7-card"),accent=color("--v7-primary");
   const axisGrid=color("--ov-chart-grid")||border;
   const timeText=t=>M?.uiTime(t)||t;
   const width=host.clientWidth||400,small=width<520;
   const fontSize=small?12:13,left=small?47:62,right=small?13:24;
   const combined=overlay&&hasSoc&&hasPower,split=hasSoc&&hasPower&&!combined;
   const grids=split?[{left,right,top:23,height:"48%"},{left,right,top:"63%",bottom:64}]:[{left,right:combined?(small?45:54):right,top:23,bottom:64}];
   const spec=timeAxisSpec(origin,last,width,zoom),label=spec.formatter,step=spec.interval;
   const axis=(index,show)=>({type:"value",gridIndex:index,min:0,max:last,interval:step,axisLine:{lineStyle:{color:axisGrid}},axisTick:{show:false},axisLabel:{show,color:ink,formatter:label,hideOverlap:true,fontSize},splitLine:{show:true,lineStyle:{color:axisGrid,opacity:.48}},axisPointer:{show:true,snap:false,label:{show:false}}});
   // A battery that stays near full would be a flat line on 0–100 %: zoom the SOC scale to the observed band (never below 50 %).
   const socValues=present.filter(l=>l.id==="soc").flatMap(l=>l.points.map(p=>p.number)).filter(Number.isFinite),socFloor=socValues.length&&Math.min(...socValues)>=50?Math.min(90,Math.floor(Math.min(...socValues)/10)*10):0;
   const yAxis=(index,soc)=>({type:"value",gridIndex:combined?0:index,position:combined&&soc?"right":"left",...(soc?{min:socFloor,max:100,interval:(100-socFloor)/2}:{scale:false}),name:soc?"SOC, %":"кВт",nameLocation:"end",nameTextStyle:{color:ink,fontSize},axisLabel:{color:ink,fontSize,formatter:v=>String(v).replace(".",",")},axisLine:{show:false},axisTick:{show:false},splitLine:{lineStyle:{color:axisGrid,type:"dashed",opacity:.58}}});
   const lines=[],markers=[],isolated=[],bridged=[],tails=[];
   for(const l of present){
    const i=l.id==="soc"&&hasPower?1:0,xi=combined?0:i,clr=resolve(l.color);
    let prepared=pointCache.get(l.points);if(!prepared||prepared.origin!==origin||prepared.last!==last||prepared.id!==l.id){prepared={origin,last,id:l.id,...lineData(l.points,origin,l.id,l.paired?25000000:l.common?300000000:null,l.common?300000000:0,l.common?last-120000000:null),byStamp:new Map(l.points.map(p=>[p.timestamp,p]))};pointCache.set(l.points,prepared);}
    const {data,isolated:single,bridges:gaps,tail}=prepared;
    lines.push({id:l.id,name:l.label,type:"line",xAxisIndex:xi,yAxisIndex:i,data,connectNulls:false,showSymbol:false,smooth:false,animation:false,lineStyle:{color:clr,width:l.id==="soc"?2:2.4,type:l.id==="soc"?"dashed":"solid"},itemStyle:{color:clr},emphasis:{disabled:true},...(l.id==="pv1"||l.id==="pv2"?{areaStyle:{color:new root.echarts.graphic.LinearGradient(0,0,0,1,[{offset:0,color:clr+"25"},{offset:1,color:clr+"00"}])}}:{})});
    if(tail?.length>1){tails.push({id:l.id+"-tail",type:"line",xAxisIndex:xi,yAxisIndex:i,data:tail,connectNulls:false,showSymbol:false,smooth:false,animation:false,silent:true,tooltip:{show:false},lineStyle:{color:clr,width:l.id==="soc"?2:2.4,type:"dashed",opacity:.85},itemStyle:{color:clr},emphasis:{disabled:true},z:2});}
    if(gaps?.length)bridged.push({id:l.id+"-bridge",type:"line",xAxisIndex:xi,yAxisIndex:i,data:gaps.flatMap((g,k)=>k?[[(gaps[k-1][1][0]+g[0][0])/2,null],...g]:g),connectNulls:false,showSymbol:false,smooth:false,animation:false,silent:true,tooltip:{show:false},lineStyle:{color:clr,width:1.6,type:l.id==="soc"?"dotted":"dashed",opacity:.8},itemStyle:{color:clr},emphasis:{disabled:true},z:1});
    if(single.length)isolated.push({id:l.id+"-isolated",type:"scatter",xAxisIndex:xi,yAxisIndex:i,data:single,symbolSize:5,itemStyle:{color:clr},silent:true,tooltip:{show:false}});
    const point=prepared.byStamp.get(selected),v=displayNumber(point,l.id);
    markers.push({id:l.id+"-selected",type:"scatter",xAxisIndex:xi,yAxisIndex:i,data:v!==null&&selectedX!==null?[[selectedX,v]]:[],symbolSize:8,itemStyle:{color:clr,borderColor:bg,borderWidth:2},silent:true,tooltip:{show:false},z:8});
   }
   // Cursor is tied to the exact selected archive record on both grids.
   const cursorSeries=grids.map((_,i)=>({id:"cursor-"+i,type:"line",xAxisIndex:i,yAxisIndex:i,data:[],silent:true,tooltip:{show:false},
     markArea:{silent:true,itemStyle:{color:accent,opacity:.12},label:{show:false},data:intervalArea()},
     markLine:{silent:true,symbol:"none",label:{show:false},lineStyle:{color:accent,width:1.5,type:"dashed"},data:selectedX===null?[]:[{xAxis:selectedX}]}}));
   // Kyiv calendar boundaries are derived from real UTC instants. UTC
   // hourly traversal also handles the 23/25-hour DST days.
   const midnightFmt=new Intl.DateTimeFormat("en-GB",{timeZone:"Europe/Kyiv",hour:"2-digit",minute:"2-digit",hourCycle:"h23"});
   const midnight=[];
   for(let t=Math.ceil(origin/3600000000)*3600000000;t<origin+last&&midnight.length<32;t+=3600000000){
    if(t>origin&&midnightFmt.format(new Date(t/1000))==="00:00")midnight.push({xAxis:t-origin});
   }
   const calendarSeries=grids.map((_,i)=>({id:"calendar-"+i,type:"line",xAxisIndex:i,yAxisIndex:i,data:[],silent:true,tooltip:{show:false},markLine:{silent:true,symbol:"none",label:{show:false},lineStyle:{color:muted,width:1,type:"solid",opacity:.6},data:midnight}}));
   // Missing stretches are named on the chart: they are lost evidence (link or polling outage), not zero power.
   const gapClock=new Intl.DateTimeFormat("en-GB",{timeZone:"Europe/Kyiv",hour:"2-digit",minute:"2-digit",hourCycle:"h23"});
   const gapAreas=[],gapSpans=[],gapRef=present.find(l=>l.id!=="soc")||present[0];
   if(gapRef){
    const known=gapRef.points.map(p=>({x:micros(p.timestamp)-origin,y:displayNumber(p,gapRef.id)})).filter(p=>Number.isFinite(p.x)&&p.y!==null).sort((a,b)=>a.x-b.x);
    // A common series is named a gap as soon as it misses at least two grid steps; on the minute grid that is any outage of
    // three minutes or more (the old fixed five minutes hid a three-minute link loss behind a thin dashed bridge).
    const steps=known.slice(1).map((p,i)=>p.x-known[i].x).filter(n=>n>0).sort((a,b)=>a-b),cadence=steps.length?steps[Math.floor((steps.length-1)/2)]:0;
    const gapLimit=Math.max(gapRef.paired?25000000:gapRef.common?(cadence>0&&cadence<=90000000?120000000:300000000):1200000000,120000000);
    for(let i=1;i<known.length&&gapAreas.length<24;i++){
     const a=known[i-1].x,b=known[i].x;
     if(b-a<=gapLimit)continue;
     const span=gapClock.format(new Date((origin+a)/1000))+"–"+gapClock.format(new Date((origin+b)/1000)),text=span+" · обрив зв’язку";
     gapSpans.push({a,b,span});
     gapAreas.push([{xAxis:a,label:{show:false,formatter:()=>text}},{xAxis:b}]);
    }
   }
   gapLabelSpec=gapSpans;
   host.dataset.gapCount=String(gapAreas.length);
   host.dataset.tailCount=String(tails.length);
   // Narrow bands cannot hold a readable label: the same intervals go to the tooltip and to a caption under the chart.
   host.dataset.gapList=gapSpans.map(g=>g.span).join("; ");
   const gapSeries=grids.map((_,i)=>({id:"gaps-"+i,type:"line",xAxisIndex:i,yAxisIndex:i,data:[],silent:true,tooltip:{show:false},markArea:{silent:true,itemStyle:{color:"rgba(220,38,38,.07)",borderColor:"rgba(220,38,38,.35)",borderType:"dashed",borderWidth:1},data:gapAreas}}));
   const fmt=(value,id)=>value===null?"—":M?.uiMetric(value,id==="soc"?"%":"кВт")??String(value);
   const tooltip=(params)=>{
    const raw=Array.isArray(params)?params[0]?.axisValue:params?.axisValue;
    const idx=nearest(coords,Number(raw));if(idx<0)return "";
    const stamp=timestamps[idx];
    const inGap=gapSpans.find(g=>Number(raw)>=g.a&&Number(raw)<=g.b);
    return [(stamp===host.dataset.selected?"Вибраний час · ":"Наведення · ")+timeText(stamp),...(inGap?["Обрив зв’язку · "+inGap.span]:[]),...present.map(l=>{const p=(l.common||l.paired)?M?.historyPoint(l,stamp,priorPoint):priorPoint(l.points,stamp),v=displayNumber(p,l.id);return l.label+"  "+fmt(v,l.id)+(v===null?"":(l.paired||l.common)?"":lagLabel(p,stamp));})].join("\n");
   };
   const axes=grids.map((_,i)=>axis(i,i===grids.length-1));
   const layout={key,combined,timestamps:[...timestamps],theme:[ink,muted,border,bg,accent,axisGrid].join("|"),small,lines:present.map(l=>({id:l.id,color:l.color,points:l.points}))};
   const cursorOnly=lastLayout&&layout.combined===lastLayout.combined&&layout.key===lastLayout.key&&layout.timestamps.length===lastLayout.timestamps.length&&layout.timestamps.every((t,i)=>t===lastLayout.timestamps[i])&&layout.theme===lastLayout.theme&&layout.small===lastLayout.small&&layout.lines.length===lastLayout.lines.length&&layout.lines.every((l,i)=>l.id===lastLayout.lines[i].id&&l.color===lastLayout.lines[i].color&&l.points===lastLayout.lines[i].points);
   if(cursorOnly){chart.setOption({series:[...markers,...cursorSeries]},{notMerge:false,lazyUpdate:false});}
   else{
   chart.setOption({animation:false,backgroundColor:"transparent",textStyle:{fontFamily:"Inter, system-ui, sans-serif",color:ink},grid:grids,xAxis:axes,yAxis:combined?[yAxis(0,false),yAxis(1,true)]:grids.map((_,i)=>yAxis(i,i===1||hasSoc&&!hasPower)),axisPointer:{link:[{xAxisIndex:"all"}],lineStyle:{color:muted,width:1,type:"dashed"}},tooltip:{trigger:"axis",renderMode:"richText",confine:true,axisPointer:{type:"line",snap:false},formatter:tooltip,backgroundColor:bg,borderColor:border,textStyle:{color:ink,fontSize:12},padding:10},dataZoom:[{type:"inside",xAxisIndex:grids.map((_,i)=>i),filterMode:"none",zoomOnMouseWheel:"ctrl",moveOnMouseMove:true,preventDefaultMouseMove:false,...(zoom||{start:0,end:100})},{type:"slider",xAxisIndex:grids.map((_,i)=>i),filterMode:"none",height:19,bottom:13,showDetail:false,brushSelect:false,backgroundColor:bg,borderColor:border,fillerColor:accent+"20",handleStyle:{color:accent},textStyle:{color:muted},...(zoom||{start:0,end:100})}],series:[...lines,...bridged,...tails,...isolated,...markers,...cursorSeries,...calendarSeries,...gapSeries],graphic:!hasPower&&!hasSoc?[{type:"text",left:"center",top:"18%",style:{text:"Оберіть показники потужності",fill:muted,fontSize:12}}]:[]},{notMerge:true,lazyUpdate:false});
   }
   lastLayout=layout;
   host.dataset.engine="echarts";host.dataset.selected=selected||"";host.dataset.powerSeries=String(lines.filter(l=>l.id!=="soc").length);host.dataset.socLayout=hasSoc&&!hasPower?"only":combined?"overlay":"separate";host.dataset.energyInterval=energyInterval?(intervalArea().length?"visible":"outside"):"";
   refresh=()=>{layoutInput=null;update(present,timestamps,selected);};
  }
  return {update,setInterval,setOverlay(next){overlay=!!next;lastLayout=null;layoutInput=null;refresh?.();},instance:()=>chart,resetZoom(){zoom=null;chart.dispatchAction({type:"dataZoom",start:0,end:100});},dispose(){disposed=true;observer?.disconnect();themeObserver?.disconnect();chart.dispose();refresh=null;}};
 }
 return Object.freeze({micros,nearest,displayNumber,priorPoint,lagLabel,lineData,timeAxisSpec,create});
});

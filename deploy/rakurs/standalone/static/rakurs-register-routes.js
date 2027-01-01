"use strict";
/* Route-local engineering views. Dependencies are injected by the dashboard; no boot side effects. */
(function(root){
  const reasonLabels={
    extended_battery_unavailable:"Немає підтверджених даних модулів",not_applicable_mppt:"PV5–PV8 не застосовуються",
    not_applicable_can:"CAN BMS лише на Deye №1",source_unavailable:"Джерело недоступне",
    derived_not_commissioned:"Розрахункове поле",loss_calculation_unverified:"Втрати не підтверджені",
    alternative_mapping_unverified:"Альтернативна прив’язка",sentinel_observed:"Службове значення",
    mapping_conflict:"Конфлікт прив’язки",source_unverified:"Джерело не підтверджено",
    active_without_record:"Активне правило без запису",uncommissioned:"Не введено"
  };
  function matchesCoverage(field,filter){
    if(!filter)return true;
    if(filter.startsWith("policy:"))return field.register_policy?.state===filter.slice(7);
    if(filter==="verified")return field.physical_verified===1||field.physical_verified===true;
    if(filter==="catalog_overlap")return Boolean(field.overlap_words?.length);
    if(filter==="active_overlap")return Boolean(field.shared_active_words?.length);
    if(filter==="no_address")return addressList(field).length===0;
    if(filter==="active")return field.binding_active===1||field.binding_active===true;
    if(filter.startsWith("reason:"))return field.coverage_state==="missing"&&field.missing_reason===filter.slice(7);
    return field.coverage_state===filter;
  }
  function addressList(field){
    try{
      const a=typeof field.registers_json==="string"?JSON.parse(field.registers_json):field.registers_json;
      return Array.isArray(a)?a.filter(n=>Number.isInteger(n)&&n>=0&&n<=65535):[];
    }catch(_){return [];}
  }
  function create({main,state,api,current,addStatusMessage,section,panel,element,add,clear,pretty,time,createEmpty}){
const groupLabels={"Info":"Ідентифікація","Control":"Керування","Settings":"Налаштування","Grid Parameters":"Параметри мережі","Work Mode":"Режим роботи"};
function groupLabel(name){return groupLabels[name]||name||"Інше";}
const settingGroups=new Set(["Control","Settings","Grid Parameters","Work Mode"]);
function fieldKind(field){const g=field.group_name;return g==="Info"?"ідентифікація":settingGroups.has(g)?"налаштування":"вимірювання";}
const fieldLabels={
  "Device":"Тип пристрою","Device Modbus Address":"Адреса Modbus","Device Protocol Version":"Версія протоколу",
  "Device Serial Number":"Серійний номер","Device Rated Power":"Номінальна потужність",
  "Device MPPTs":"Кількість MPPT","Device Phases":"Кількість фаз",
  "Battery Equalization":"Напруга вирівнювання АКБ","Battery Absorption":"Напруга абсорбції АКБ",
  "Battery Float":"Напруга підтримання АКБ","Battery Capacity":"Ємність АКБ",
  "Battery Max Charging Current":"Максимальний струм заряду","Battery Max Discharging Current":"Максимальний струм розряду",
  "Battery Shutdown SOC":"SOC вимкнення","Battery Restart SOC":"SOC повторного запуску","Battery Low SOC":"Низький SOC",
  "Grid Voltage":"Напруга мережі","Time of Use":"Розклад роботи"
};
Object.assign(fieldLabels,{
 "Device MCU Board Version":"Версія плати MCU","Device ACI Version":"Версія ACI","Device MCU Version":"Версія MCU",
 "Device Control Board Firmware Version":"Прошивка плати керування","Device Communication Board Firmware Version":"Прошивка плати зв’язку",
 "Device Self-check":"Самоперевірка пристрою","Self-check time":"Час самоперевірки","Date & Time":"Дата й час","Summer time":"Літній час",
 "Battery Control Mode":"Режим керування АКБ","Battery Empty":"Напруга розрядженої АКБ","Zero Export power":"Потужність нульового експорту",
 "Battery Equalization Cycle":"Період вирівнювання АКБ","Battery Equalization Time":"Тривалість вирівнювання АКБ",
 "Battery Temperature Compensation":"Температурна компенсація АКБ","Battery Operation Mode":"Режим роботи АКБ",
 "Battery Wake Up":"Пробудження АКБ","Battery Resistance":"Опір АКБ","Battery Charging efficiency":"Ефективність заряджання АКБ",
 "Battery Shutdown Voltage":"Напруга вимкнення АКБ","Battery Restart Voltage":"Напруга повторного запуску АКБ","Battery Low Voltage":"Низька напруга АКБ",
 "Generator Operating Time":"Час роботи генератора","Generator Cooling Time":"Час охолодження генератора",
 "Battery Generator Charging Start Voltage":"Напруга початку заряду від генератора","Battery Generator Charging Start":"Поріг початку заряду від генератора",
 "Battery Generator Charging Current":"Струм заряду від генератора","Battery Grid Charging Start Voltage":"Напруга початку заряду від мережі",
 "Battery Grid Charging Start":"Поріг початку заряду від мережі","Battery Grid Charging Current":"Струм заряду від мережі",
 "Battery Generator Charging":"Заряд АКБ від генератора","Battery Grid Charging":"Заряд АКБ від мережі",
 "Generator":"Генератор","IO Mode":"Режим вводу/виводу","SmartLoad Off Voltage":"Напруга вимкнення SmartLoad",
 "SmartLoad Off":"Вимкнення SmartLoad","SmartLoad On Voltage":"Напруга ввімкнення SmartLoad","SmartLoad On":"Ввімкнення SmartLoad",
 "Generator Min PV Power":"Мінімальна потужність PV для генератора","Charging Signal":"Сигнал заряджання",
 "Energy Pattern":"Профіль енергоспоживання","Work Mode":"Режим роботи","Export Surplus Power":"Потужність експорту надлишків",
 "Export Surplus":"Експорт надлишків","Export Asymmetry":"Асиметрія експорту","PV Power":"Потужність PV",
 "MPPT multi-point scanning":"Багатоточкове сканування MPPT","Microinverter Export cut-off":"Відсікання експорту мікроінвертора",
 "Generator Peak shaving":"Обмеження піків генератора","Grid Peak shaving":"Обмеження піків мережі",
 "Generator On Grid":"Генератор у режимі мережі","Off Grid":"Автономний режим"
});
function fieldLabel(name){
  if(Object.prototype.hasOwnProperty.call(fieldLabels,name))return fieldLabels[name];
  const p=/^Program ([1-6]) (Time|Power|Voltage|SOC|Charging)$/.exec(name||"");
  if(p)return "Програма "+p[1]+" · "+({Time:"час",Power:"потужність",Voltage:"напруга",SOC:"SOC",Charging:"заряджання"}[p[2]]);
  return name||"";
}
function fieldQuality(f){
  if(f.coverage_state==="fresh")return "Фізичні дані · актуальні";
  if(f.coverage_state==="archived")return "Фізичні дані · архів";
  if(f.coverage_state==="unverified")return "Непідтверджений запис";
  if(f.coverage_state==="missing")return f.missing_reason_uk||(f.binding_active?"Активовано · немає запису":"Не декодовано");
  if(f.value_decimal==null&&f.value_text==null)return "Немає запису";
  if(["generated","simulated","demo","synthetic"].includes(f.quality))return "Запис не з обладнання";
  return f.quality==="good"?"Вимірювання":f.quality==="valid"?"Валідний запис":f.quality?"Якість: "+f.quality:"Якість не вказана";
}
function pageControls(host,drawPage){
  const bar=element("div","engineering-pagination");
  const prev=element("button","more-button","Назад"),next=element("button","more-button","Далі"),status=element("span","subtle");
  prev.type=next.type="button";status.setAttribute("aria-live","polite");
  let page=0,total=0;
  function render(){
    const size=100,pages=Math.max(1,Math.ceil(total/size));
    page=Math.max(0,Math.min(pages-1,page));
    const start=page*size,end=Math.min(start+size,total);
    drawPage(start,end);
    prev.disabled=page===0;next.disabled=page+1>=pages;
    status.textContent=total?(start+1)+"–"+end+" із "+total+" · Сторінка "+(page+1)+"/"+pages:"Немає збігів";
  }
  prev.addEventListener("click",()=>{if(!prev.disabled){page--;render();}});
  next.addEventListener("click",()=>{if(!next.disabled){page++;render();}});
  add(bar,prev,status,next);host.appendChild(bar);
  return {reset(n){total=n;page=0;render();}};
}
function wideReviewPanel(host,cycle){
  const details=element("details","product-analytics wide-cycle-review");
  details.appendChild(element("summary","","Інженерна звірка широкого Modbus-циклу"));
  add(details,element("p","subtle","Лише читання MySQL. Повторне декодування з чинними правилами, а не підтвердження фізичної калібровки. Для архівного циклу не заявляється актуальність вимірювань."));
  const controls=element("div","modbus-toolbar"),input=element("input","search-field"),slot=element("select",""),
        status=element("select",""),recent=element("button","more-button","Останній завершений"),exact=element("button","more-button","Перевірити UID"),body=element("div","");
  input.type="text";input.maxLength=41;input.placeholder="v100p_…_04";input.setAttribute("aria-label","UID архівного циклу");
  for(const [v,label] of [["","Обидва Deye"],["1","Deye №1"],["2","Deye №2"]]){
    const o=element("option","",label);o.value=v;slot.appendChild(o);
  }
  slot.setAttribute("aria-label","Інвертор інженерної звірки");
  for(const [v,label] of [["","Усі результати"],["PASS","PASS"],["PARTIAL","PARTIAL"],["FAIL","FAIL"],["outside","Поза циклом"]]){
    const o=element("option","",label);o.value=v;status.appendChild(o);
  }
  status.setAttribute("aria-label","Результат інженерної звірки");
  recent.type=exact.type="button";
  add(controls,input,recent,exact,slot,status);add(details,controls,body);host.appendChild(details);
  let revision=0,report=null;
  const show=v=>v===null||v===undefined?"—":Array.isArray(v)?v.join(", "):String(v);
  const timestamp=v=>v?String(v):"—"; // exact UTC including microseconds
  function draw(){
    if(!report||!current(cycle)||!body.isConnected)return;
    clear(body);
    const r=report;
    add(body,element("p","subtle","Результат: "+show(r.state)+" · "+show(r.reason||r.scope)),
        element("p","subtle","Цикл: "+show(r.cycle)+" · "+show(r.review_mode)+" · "+timestamp(r.first_at)+" — "+timestamp(r.last_at)));
    if(!Array.isArray(r.fields)||!Array.isArray(r.frames))return;
    add(body,element("p","subtle","Покрито правил: "+show(r.covered_bindings)+" / "+show(r.profile_enabled)+" · поза циклом: "+show(r.outside_cycle?.length)+" · розмах: "+show(r.span_seconds)+" с · "+JSON.stringify(r.counts||{})),
      element("p","subtle","Проєкція парного алгоритму: "+JSON.stringify(r.projection_counts||{})+" · не є незалежним HTTP/UI або фізичним прийманням."));
    const raw=element("details","");raw.appendChild(element("summary","","Первинні кадри, слова й часові мітки"));
    for(const f of r.frames.filter(f=>!slot.value||String(f.slot)===slot.value)){
      add(raw,element("p","subtle","Deye №"+show(f.slot)+" · кадр "+show(f.frame_id)+" · poll "+show(f.poll_id)+" · FC "+show(f.function_code)+" · адреса "+show(f.start)+" · запитано "+show(f.requested)+" / отримано "+show(f.raw_words)+" · "+timestamp(f.at)),
        element("p","subtle",show(f.words)));
    }
    body.appendChild(raw);
    const wrapper=element("div","table-wrap"),table=element("table","data-table"),head=element("thead",""),tr=element("tr",""),tbody=element("tbody","");
    ["Deye","Поле / сигнал","Адреса","UTC","Слова","Декодовано","MySQL","Парна проєкція","Якість / джерело","Версія правила","Результат"].forEach(v=>tr.appendChild(element("th","",v)));
    head.appendChild(tr);add(table,head,tbody);wrapper.appendChild(table);body.appendChild(wrapper);
    const matches=(status.value==="outside"?(r.outside_cycle||[]).map(x=>({...x,state:"outside",reason:"Не входить до діапазонів цього циклу"})):r.fields)
      .filter(x=>(!slot.value||String(x.slot)===slot.value)&&(!status.value||status.value===x.state));
    const pager=pageControls(body,(a,b)=>{
      clear(tbody);
      for(const x of matches.slice(a,b)){
        const row=element("tr","");
        [x.slot,show(x.field)+" / "+show(x.signal),x.start_address,timestamp(x.at),x.raw_words,
         show(x.decoded??x.decoded_text)+" "+show(x.unit),show(x.stored??x.stored_text)+" "+show(x.unit),
         show(x.paired_projection)+" · "+show(x.projection_state),
         show(x.stored_quality)+" / "+show(x.stored_source),x.mapping_revision,
         show(x.state)+" · "+show(x.reason)].forEach(v=>row.appendChild(element("td","",show(v))));
        tbody.appendChild(row);
      }
    });
    pager.reset(matches.length);
  }
  async function run(value){
    const token=++revision;report=null;clear(body);
    if(value!==null&&!/^v100p_[0-9a-f]{32}_04$/.test(value)){
      body.textContent="Введіть точний UID завершеного циклу v100p_…_04.";return;
    }
    recent.disabled=exact.disabled=true;body.textContent="Перевірка архіву…";
    try{
      const result=await api("/parallel/wide-review"+(value===null?"":"?cycle="+encodeURIComponent(value)));
      if(!current(cycle)||token!==revision||!body.isConnected)return;
      report=result;if(result.cycle)input.value=result.cycle;draw();
    }catch(_){
      if(current(cycle)&&token===revision&&body.isConnected)body.textContent="Перегляд недоступний (права адміністратора, архів або помилка читання).";
    }finally{if(token===revision){recent.disabled=exact.disabled=false;}}
  }
  recent.onclick=()=>run(null);exact.onclick=()=>run(input.value.trim());
  slot.onchange=status.onchange=draw;
}
function inventoryPanel(host,cycle,response){
  const inv=response.address_inventory;
  if(!inv)return;
  if(response.slot_no!==Number(state.selectedSlotNo)||(state.selectedDeviceKey&&response.device_key!==state.selectedDeviceKey))throw Error("device");
  const box=element("details","product-analytics register-inventory");
  box.dataset.slot=String(response.slot_no);
  function table(headers,rows,cls){
    const wrap=element("div","weather-table-scroll"),t=element("table","data-table "+cls),head=element("thead",""),tr=element("tr",""),body=element("tbody","");
    for(const h of headers)tr.appendChild(element("th","",h));
    head.appendChild(tr);
    for(const cells of rows){const row=element("tr","");for(const c of cells)row.appendChild(element("td","",String(c)));body.appendChild(row);}
    add(t,head,body);wrap.appendChild(t);return wrap;
  }
  const s=inv.device_state,translation={"Standby":"очікування","Self-test":"самоперевірка","Normal":"нормальна робота","Alarm":"тривога","Fault":"несправність"};
  const display=s.code==null?"немає підтвердженого коду":
    "код "+s.code+" · "+(translation[s.reference]||"немає назви в P3")+" · "+time(s.observed_at_utc)+" · кадр "+s.frame_id;
  add(box,element("summary","","Адреси, стан інвертора й розширені дані АКБ"),
    element("p","subtle","Deye №"+response.slot_no+" · "+(response.model||"модель невідома")+" · адреси разом із кодом функції у чинних правилах — "+inv.bound_fc_words+
      ", із підтвердженим записом — "+inv.verified_fc_words+". Фізичне покриття обладнання потребує окремої перевірки."),
    element("p","register-state","Регістр 500 · "+display+". Назви наведено за профілем P3. Відповідність прошивці потребує перевірки."),
    element("p","register-overlaps","Спільні адреси каталогу — "+inv.catalog_shared+" · спільні адреси активних правил у межах одного FC — "+inv.active_shared+
      ". Перетин може бути наслідком вибору різних бітів або розрахунку з тих самих регістрів."),
    element("p","subtle","Без адреси — "+inv.empty_fields.length+" · невірний перелік — "+inv.invalid_fields.length+
      " · невизначені активні прив’язки — "+inv.unresolved_active.length+". Виберіть потрібну категорію у фільтрі стану."));
  if(inv.active_shared)box.appendChild(table(["Функція","Адреса","Активні поля"],inv.active_overlaps.map(r=>["FC"+r.fc,r.address,r.keys.join(", ")]),"active-registers"));
  const refs=[["p3_0021",102,"Налаштована ємність","Ah"],["p3_0161",592,"Уточнена ємність за звітом","Ah"],
    ["p3_0027",108,"Налаштування заряду","A"],["p3_0028",109,"Налаштування розряду","A"]];
  const local=refs.map(([key,addr,name,unit])=>{
    const r=response.fields.find(f=>f.field_key===key);
    const good=r?.physical_verified===1&&r.binding_fc===3&&r.selected_words?.length===1&&r.selected_words[0]===addr&&r.unit===unit&&r.value_decimal!=null;
    return [name,addr,good?pretty(Number(r.value_decimal),3)+(unit==="Ah"?" А·год":" А"):"—",good?time(r.observed_at_utc):"—"];
  });
  add(box,table(["Запис Deye №"+response.slot_no,"Адреса","Значення","Час запису"],local,"local-battery-registers"),
    element("p","subtle","Значення 102 і 592 мають різне призначення. Ці записи та локальні струмові обмеження не підсумовуються і не задають параметри спільного банку."),
    element("h3","","Розширені запити АКБ · архів FC03"),
    element("p","subtle","Каталог містить "+inv.module_groups+" груп і "+inv.module_words+" адрес. Зв’язок груп з окремими фізичними АКБ не встановлено. Звіт BMS через CAN враховується окремо."));
  const tools=element("div","product-analytics-controls"),day=element("input",""),out=element("div","extended-result");
  day.type="date";day.max=new Intl.DateTimeFormat("sv-SE",{timeZone:"Europe/Kyiv"}).format(new Date());day.value=day.max;
  day.setAttribute("aria-label","Доба розширених запитів за Києвом");
  const load=element("button","more-button","Прочитати архів АКБ"),save=element("button","more-button","CSV запитів АКБ");
  load.type=save.type="button";save.disabled=true;
  add(tools,day,load,save);add(box,tools,out);host.appendChild(box);
  let rev=0,report=null;
  function reset(){rev++;report=null;save.disabled=true;load.disabled=false;clear(out);}
  day.addEventListener("input",reset);
  const labels={ok:"підтверджено",timeout:"таймаут",unverified:"не підтверджено",frame_error:"помилка кадру",
    TCP_RECEIVE_TIMEOUT:"таймаут відповіді",TCP_CONNECT_TIMEOUT:"таймаут підключення",TCP_SEND_TIMEOUT:"таймаут передавання"};
  const describe=outcomes=>Object.entries(outcomes).map(([k,v])=>(labels[k]||k.replace("exception_","виняток Modbus "))+" — "+v).join(" · ");
  load.onclick=async()=>{
    reset();
    if(!day.value||!day.checkValidity()){out.textContent="Оберіть добу за Києвом.";return;}
    const token=rev,date=day.value;
    load.disabled=true;out.textContent="Перевіряємо збережені кадри…";
    try{
      const d=await api("/modbus/extended-day?"+new URLSearchParams({day:date,device:response.device_key}));
      if(!current(cycle)||token!==rev||date!==day.value)return;
      if(d.data_source!=="mysql"||d.scope!=="extended_fc03_day_v1"||d.slot!==response.slot_no||d.day!==date||
         d.device_key!==response.device_key||d.module_identity_verified!==false||d.protocol_support_verified!==false||
         !["available","empty"].includes(d.state))throw Error("scope");
      clear(out);
      const note=element("p","extended-counts",date+" · Deye №"+d.slot+(d.complete_day?"":" · до "+time(d.end))+" · кадрів "+d.frames+
        " · адрес у перевірених запитах "+d.attempted_words+" · з відповідями "+d.answered_words);
      add(out,note,element("p","subtle",d.frames?describe(d.outcomes):"За цю добу в архіві немає розширених запитів."),
        element("p","subtle","Таймаут або порожній архів не доводить відсутності підтримки. Поле враховано лише за наявності всіх його слів в одній перевіреній відповіді. Значення модуля потребує окремого декодування."),
        table(["Група P3","Адрес у групі","Запитано","З відповіддю","Повні поля / усі"],d.modules.map(m=>[m.group,m.addresses.length,m.attempted,m.answered,m.complete_field_keys.length+" / "+m.fields]),"module-coverage"));
      if(d.ranges.length)out.appendChild(table(["Адреси","Результати","Останній час","Кадр"],d.ranges.map(r=>[r.start+"–"+(r.start+r.count-1),describe(r.outcomes),time(r.last_at),r.last_frame]),"extended-ranges"));
      report=d;save.disabled=!d.ranges.length;
    }catch(_){if(current(cycle)&&rev===token)out.textContent="Не вдалося перевірити архів розширених запитів.";}
    finally{if(rev===token)load.disabled=false;}
  };
  save.onclick=()=>{
    if(!report||report.day!==day.value)return;
    const rows=[["day","slot","start","count","outcome","attempts","range_last_utc","range_last_frame"]];
    for(const r of report.ranges)for(const [code,n] of Object.entries(r.outcomes))
      rows.push([report.day,report.slot,r.start,r.count,code,n,r.last_at,r.last_frame]);
    const csv=rows.map(r=>r.join(",")).join("\r\n")+"\r\n";
    const url=URL.createObjectURL(new Blob([csv],{type:"text/csv;charset=utf-8"})),a=document.createElement("a");
    a.href=url;a.download="rakurs-bms-"+report.slot+"-"+report.day+".csv";a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
  };
}

function registerPolicyPanel(host,response){
  const r=response.register_policy;
  if(r?.method!=="reference_register_policy_v1")return;
  const box=element("details","product-analytics register-policy");
  box.dataset.slot=String(response.slot_no);
  box.appendChild(element("summary","","Режими, генератор та актуальність регістрів"));
  const classes={identity:"Ідентифікація",settings:"Налаштування",telemetry:"Телеметрія",unclassified:"Некласифіковано"};
  const states={within_budget:"У межах вікового бюджету",over_budget:"Застарілий за політикою",verified_unclassified:"Підтверджено · без вікового нормативу",unverified:"Непідтверджено",missing:"Немає даних",invalid_time:"Некоректний час"};
  const roles={gen_config:"Налаштування генератора",gen_port_role:"IO Mode · кандидат призначення порту",work_mode:"Режим роботи · налаштування",device_state:"Стан пристрою · звіт",relay_report:"Релейний звіт",gen_counter_candidate:"Кандидат лічильника генератора",gen_measurement:"Вимірювання генератора"};
  const table=(headers,rows,cls)=>{
    const wrap=element("div","table-wrap"),t=element("table","data-table "+cls),head=element("thead",""),tr=element("tr",""),body=element("tbody","");
    for(const h of headers)tr.appendChild(element("th","",h));head.appendChild(tr);
    for(const {cells,data} of rows){const row=element("tr","");for(const [k,v] of Object.entries(data||{}))row.dataset[k]=String(v);for(const c of cells)row.appendChild(element("td","",String(c)));body.appendChild(row);}
    add(t,head,body);wrap.appendChild(t);return wrap;
  };
  add(box,element("p","subtle","Класи за адресами довідника V105.3. Чинні прив’язки й підтверджені кадри відділено від кандидатів каталогу. Вікові бюджети — діагностична політика, не новий графік опитування; поза бюджетом значення залишається архівним."),
    table(["Клас","Межа, с","Усього","У межах","Поза межами","Без нормативу","Непідтверджені","Без даних","Некоректний час"],
      Object.entries(classes).map(([k,label])=>{const c=r.counts[k];return {data:{policyClass:k},cells:[label,r.limits_seconds[k]??"—",c.total,c.within_budget,c.over_budget,c.verified_unclassified,c.unverified,c.missing,c.invalid_time]};}),"register-policy-counts"),
    element("p","subtle","Призначення порту генератора фізично не підтверджене. Код IO Mode, біт реле та виміряна потужність не доводять, що порт налаштовано саме як Generator Input. Значення режимів показано тільки як архівні звіти, без припущення щодо прошивки."),
    table(["Параметр","Адреса","Призначення за довідником","Звіт","Доказ","Актуальність"],
      r.focus.map(f=>({data:{policyField:f.field_key,evidenceVerified:f.evidence_verified},cells:[f.field_name_uk||fieldLabel(f.field_name)||f.field_key,f.addresses.join(", "),f.roles.map(k=>roles[k]||k).join(" · "),f.evidence_verified?(f.value_text??f.value_decimal??"—"):"—",f.evidence_verified?time(f.observed_at_utc)+" · кадр "+f.frame_id+" · опитування "+f.poll_id:"Немає підтвердженого кадру",states[f.policy.state]||"—"]})),"register-policy-focus"),
    element("p","subtle","Наявний у коді план ідентифікації: 0–7, 11–18, 19–22; ціль 120 с на діапазон, повтор при збої 30 с, пауза між запитами 15 с. Фактичний ритм опитування ще не перевірено. Налаштування інвертора не змінюються."));
  host.appendChild(box);
}

function derivedBalancePanel(host,response){
  const d=response.derived_summary;
  if(d?.method!=="modbus_derived_summary_v1")return;
  const L=d.losses||{},B=d.battery||{};
  const anyReady=[L.p3_0195,L.p3_0142,L.p3_0143,B.p3_0158,B.p3_0130,B.p3_0131].some(x=>x&&(x.state==="available"||x.state==="configured"));
  if(!anyReady)return;
  const box=element("details","product-analytics register-derived");
  box.open=true;
  box.dataset.slot=String(response.slot_no??"");
  box.appendChild(element("summary","","Розрахункові втрати (p3_0143) та цикли АКБ (p3_0130–p3_0131)"));
  const rows=[];
  if(L.p3_0195?.state==="available"){
    rows.push(["p3_0195","Розрахункові втрати (p3_0195)",pretty(Number(L.p3_0195.value),1)+" Вт","Розрахунок · АКБ(590) + PV1..4 − вихід інвертора, не окремий вимір",
      (L.p3_0195.observed_at_utc?time(L.p3_0195.observed_at_utc):"")+(L.p3_0195.frame_id?" · кадр "+L.p3_0195.frame_id:"")]);
  }
  if(L.p3_0142?.state==="available"){
    rows.push(["p3_0142","Добові втрати (p3_0142)",pretty(Number(L.p3_0142.value),2)+" кВт·год","Декодер · 514–536 (PV+Імп+Розр+Ген−Нав−Експ−Зар)",
      (L.p3_0142.observed_at_utc?time(L.p3_0142.observed_at_utc):"")+(L.p3_0142.frame_id?" · кадр "+L.p3_0142.frame_id:"")]);
  }
  if(L.p3_0143?.state==="available"){
    const pct=L.p3_0143.loss_pct_with_generator!=null?" ("+pretty(Number(L.p3_0143.loss_pct_with_generator),2)+"%)":"";
    const noGen=Number(L.p3_0143.generator_kwh)>0?" · без ген.: "+pretty(Number(L.p3_0143.without_generator_kwh),2)+" кВт·год"+
      (L.p3_0143.loss_pct_without_generator!=null?" ("+pretty(Number(L.p3_0143.loss_pct_without_generator),2)+"%)":""):"";
    rows.push(["p3_0143","Сумарні втрати (p3_0143)",pretty(Number(L.p3_0143.with_generator_kwh),2)+" кВт·год"+pct+noGen,
      "Розрахунок вебшару · 7 підтверджених 32-біт лічильників",
      "Нуль старту й генератор не підтверджені — використовувати прирости"+(L.p3_0143.same_frame?" · один кадр":"")+
      (L.p3_0143.observed_at_utc?" · "+time(L.p3_0143.observed_at_utc):"")]);
  }
  if(B.p3_0158?.state==="configured"){
    const regs=[B.p3_0158.configured_ah_reg102!=null?"рег. 102: "+pretty(Number(B.p3_0158.configured_ah_reg102),0)+" А·год":null,
      B.p3_0158.corrected_ah_reg592!=null?"рег. 592: "+pretty(Number(B.p3_0158.corrected_ah_reg592),0)+" А·год":null].filter(Boolean).join(" · ");
    rows.push(["p3_0158","Паспортна ємність АКБ (p3_0158)",pretty(Number(B.p3_0158.nominal_kwh),2)+" кВт·год",
      (B.p3_0158.module_count||"")+" × "+(B.p3_0158.model||"АКБ")+" ("+pretty(Number(B.p3_0158.nominal_voltage_v),1)+" В × "+pretty(Number(B.p3_0158.nominal_ah_if_parallel),0)+" А·год)",
      "Паспортна оцінка (90% DoD: "+pretty(Number(B.p3_0158.nominal_window_kwh_at_recommended_dod),2)+" кВт·год)"+(regs?" · "+regs:"")]);
  }
  if(B.p3_0130?.state==="available"){
    // Deye derives p3_0130/0131 from its own branch charge. The bank is
    // shared, so this is one inverter's share, not the bank's cycles; the
    // battery page sums both branches.
    rows.push(["p3_0130","Цикли АКБ за сьогодні · частка Deye №"+(response.slot_no??"")+" (p3_0130)",pretty(Number(B.p3_0130.cycles),3)+" циклів",
      "Розрахунок · заряд "+pretty(Number(B.p3_0130.charge_kwh),2)+" ÷ "+pretty(Number(B.p3_0130.base_kwh),2)+" кВт·год",
      "Лише заряд цього Deye; цикли всього банку — сума обох Deye на сторінці «Акумулятор»"+(B.p3_0130.observed_at_utc?" · "+time(B.p3_0130.observed_at_utc):"")]);
  }
  if(B.p3_0131?.state==="available"){
    rows.push(["p3_0131","Сумарні цикли АКБ · частка Deye №"+(response.slot_no??"")+" (p3_0131)",pretty(Number(B.p3_0131.cycles),2)+" циклів",
      "Розрахунок · заряд "+pretty(Number(B.p3_0131.charge_kwh),1)+" ÷ "+pretty(Number(B.p3_0131.base_kwh),2)+" кВт·год",
      "Частка Deye №"+(response.slot_no??"")+" (різні дати введення D1/D2)"+(B.p3_0131.observed_at_utc?" · "+time(B.p3_0131.observed_at_utc):"")]);
  }
  const wrap=element("div","table-wrap"),t=element("table","data-table register-derived-table"),head=element("thead",""),tr=element("tr",""),body=element("tbody","");
  ["Показник","Значення","Джерело / формула","Примітка / час"].forEach(h=>tr.appendChild(element("th","",h)));
  head.appendChild(tr);
  for(const [key,label,val,src,note] of rows){
    const row=element("tr","");row.dataset.derivedKey=key;
    [label,val,src,note].forEach(c=>row.appendChild(element("td","",c)));
    body.appendChild(row);
  }
  add(t,head,body);wrap.appendChild(t);
  add(box,element("p","subtle","Похідні показники обчислюються без зміни таблиці регістрів і фізичних лічильників покриття. p3_0195 та p3_0142 — підтверджені декодером; p3_0143, p3_0130 та p3_0131 — розрахункові."),wrap);
  host.appendChild(box);
}

async function renderModbus(cycle) {
  addStatusMessage();
  section("Довідник Modbus · Deye №"+state.selectedSlotNo,
    "Технічні параметри · лише читання · значення MySQL");
  const root = panel("Регістр і значення",
    "Пошук за назвою, групою або адресою регістра");
  root.className += " modbus-workspace";
  main.appendChild(root);
  wideReviewPanel(root,cycle);
  try {
    const response = await api("/modbus-fields");
    if (!current(cycle)) return;
    const fields = response.fields || [];
    root.appendChild(element("div", "modbus-stats",
      "Параметри: "+(response.catalog?.field_count??fields.length)+" · "+
      (response.catalog?.unique_field_addresses??new Set(fields.flatMap(addressList)).size) + " адрес у каталозі (не кількість зчитаних адрес)"));
    const coverage=response.coverage;
    if(coverage)root.appendChild(element("p","subtle","Активних правил: "+coverage.active+" · підтверджених: "+coverage.verified+" · до 120 с: "+coverage.fresh+" · архів: "+coverage.archived+" · непідтверджених: "+coverage.unverified+" · без запису: "+coverage.missing));
    inventoryPanel(root,cycle,response);
    registerPolicyPanel(root,response);
    derivedBalancePanel(root,response);
    const reasons=response.missing_reasons||{};
    const breakdown=Object.entries(reasons).filter(([key,n])=>Number.isInteger(n)&&n>0&&reasonLabels[key]);
    if(breakdown.length)root.appendChild(element("p","subtle",breakdown.map(([key,n])=>reasonLabels[key]+": "+n).join(" · ")));
    const toolbar = element("div", "modbus-toolbar");
    const search = element("input", "search-field");
    search.type = "search";
    search.placeholder = "Пошук за назвою, ключем, регістром…";
    search.setAttribute("aria-label", "Пошук Modbus");
    const group = element("select", "");
    group.setAttribute("aria-label", "Фільтр групи Modbus");
    const all = element("option", "", "Усі групи");
    all.value = "";
    group.appendChild(all);
    root.appendChild(element("p","subtle","Значення адреси у полі регістра належить архівному запису. Налаштований Unit ID каналу наведено в «Керуванні»."));
    const groups = [...new Set(fields.map(f => f.group_name || "Інше"))].sort((a,b)=>a.localeCompare(b,"uk",{numeric:true}));
    for (const name of groups) {
      const option = element("option", "", fields.find(f=>f.group_name===name)?.group_name_uk||groupLabel(name));
      option.value = name;
      group.appendChild(option);
    }
    toolbar.appendChild(search);
    toolbar.appendChild(group);
    const coverageFilter=element("select","");
    coverageFilter.setAttribute("aria-label","Стан декодування");
    for(const [key,label] of [["","Усі стани"],["verified","Підтверджені"],["fresh","Актуальні (120 с)"],["archived","Архівні"],["unverified","Непідтверджені"],["missing","Без запису"],["active","Активні правила"],["catalog_overlap","Перетини каталогу"],["active_overlap","Перетини активних правил"],["no_address","Без адреси"]]){
      const option=element("option","",label);option.value=key;coverageFilter.appendChild(option);
    }
    if(response.register_policy?.method==="reference_register_policy_v1")for(const [key,label] of [["within_budget","У межах диференційованого бюджету"],["over_budget","Поза диференційованим бюджетом"],["verified_unclassified","Підтверджені без нормативу"]]){
      const option=element("option","",label);option.value="policy:"+key;coverageFilter.appendChild(option);
    }
    for(const [key,n] of breakdown){
      const option=element("option","",reasonLabels[key]+" ("+n+")");
      option.value="reason:"+key;coverageFilter.appendChild(option);
    }
    toolbar.appendChild(coverageFilter);
    root.appendChild(toolbar);
    const indicator = element("p", "subtle");
    root.appendChild(indicator);
    const wrapper = element("div", "table-wrap");
    const table = element("table", "data-table modbus-table");
    const thead = element("thead", ""), tr = element("tr", "");
    ["Група", "Параметр", "Регістр", "Значення", "Од.", "Якість запису", "Дата й час"].forEach(t =>
      tr.appendChild(element("th", "", t)));
    thead.appendChild(tr);
    const tbody = element("tbody", "");
    add(table, thead, tbody);
    wrapper.appendChild(table);
    root.appendChild(wrapper);

    const prepared = fields.map(f => {
      const parsed=addressList(f),decimalAddresses=parsed.join(", ");
      const addresses=parsed.map(n=>"0x"+n.toString(16).toUpperCase().padStart(4,"0")).join(", ");
      const localized=f.field_name_uk||fieldLabel(f.field_name)||f.field_key;
      const localizedGroup=f.group_name_uk||groupLabel(f.group_name);
      const binding=f.selected_words?.length?"FC"+f.binding_fc+" · "+f.selected_words.join(", "):"";
      const overlap=f.overlap_words?.length?"Перетин · "+f.overlap_words.join(", "):"";
      return {field:f,addresses,decimalAddresses,localized,localizedGroup,binding,overlap,
        search:[f.field_name,f.field_key,f.group_name,localizedGroup,localized,addresses,decimalAddresses,f.missing_reason_uk].filter(Boolean).join(" ").toLocaleLowerCase("uk")};
    });
    let matches = prepared;
    function drawRows(start, end) {
      clear(tbody);wrapper.scrollTop=0;
      for (const item of matches.slice(start, end)) {
        const f = item.field;
        const row = element("tr", "");
        row.dataset.fieldKey=f.field_key;
        const value = f.value_label_uk ? f.value_label_uk+(f.value_text!=null?" ("+f.value_text+")":"") : f.value_text !== null && f.value_text !== undefined ?
          ({"Switch enabled":"Дозволено","Switch disabled":"Заборонено","Power on":"Увімкнено","Power off":"Вимкнено"})[f.value_text]||String(f.value_text) : f.value_decimal == null || f.value_decimal === "" ?
          "—" : pretty(Number(f.value_decimal), 3);
        [item.localizedGroup+" · "+fieldKind(f), item.localized!==f.field_name&&f.field_name&&f.field_name!=="(unnamed switch)" ? item.localized+" · "+f.field_name : item.localized,
         [item.addresses ? item.addresses+" ("+item.decimalAddresses+")" : "Без адреси",item.binding,item.overlap].filter(Boolean).join(" · "), value, f.unit_uk || f.unit || "—", fieldQuality(f),
         f.observed_at_utc ? time(f.observed_at_utc) : "—"].forEach(x =>
          row.appendChild(element("td", "", x)));
        tbody.appendChild(row);
      }
      indicator.textContent = "Знайдено параметрів: "+matches.length;
    }
    const pager=pageControls(root,drawRows);
    function filter() {
      const q = search.value.trim().toLocaleLowerCase("uk");
      const selected = group.value;
      matches = prepared.filter(item => (!selected ||
        (item.field.group_name || "Інше") === selected) &&
        item.search.includes(q) && matchesCoverage(item.field,coverageFilter.value));
      pager.reset(matches.length);
    }
    search.addEventListener("input", filter);
    group.addEventListener("change", filter);
    coverageFilter.addEventListener("change",filter);
    filter();
  } catch (_error) {
    root.appendChild(createEmpty("Modbus недоступний",
      "Не вдалося отримати довідник регістрів MySQL."));
  }
}
async function renderRegisterReference(cycle) {
  section("Регістри Deye · звірка V105.3",
    "Технічний довідник · адреси та формати регістрів");
  const root = element("section", "panel register-workspace");
  main.appendChild(root);
  const intro = element("div", "register-lead");
  add(intro, element("h2", "", "Що означають адреси регістрів?"),
    element("p", "", "Порівнюємо оригінальний документ MODBUS RTU V105.3 (10.07.2024) та наявний профіль deye_p3. Збіг номера адреси не підтверджує однакову функцію для SUN-20K-SG05LP3-EU-SM2."),
    element("p", "", "У цьому розділі немає Modbus-запитів, команд запису або автоматичного застосування масштабів. Реальні показники шукайте в розділі «Modbus»."));
  root.appendChild(intro);
  try {
    const response = await fetch("/static/register-reference-v1053.json", {
      credentials:"same-origin",cache:"no-store"});
    if (!response.ok) throw new Error("No register reference");
    const data = await response.json();
    if (!current(cycle)) return;
    if(!Array.isArray(data.entries)||!data.counts||new Set(data.entries.map(e=>e.address)).size!==data.entries.length||data.entries.some(e=>!Number.isInteger(e.address)||!["both","document_only","profile_only"].includes(e.origin)))throw Error("Некоректний каталог");
    const shared=data.entries.filter(e=>e.origin==="both").length,documentCount=data.entries.filter(e=>e.origin!=="profile_only").length,profileCount=data.entries.filter(e=>e.origin!=="document_only").length;
    if(shared!==data.counts.shared_addresses||documentCount!==data.counts.document_addresses||profileCount!==data.counts.profile_addresses||data.entries.length!==data.counts.union_addresses)throw Error("Неузгоджені підсумки каталогу");
    const totals = element("div", "register-stats");
    for (const [count,label] of [
      [data.counts.document_addresses,"Адреси в документі"],
      [data.counts.profile_addresses,"Адреси профілю"],
      [data.counts.shared_addresses,"Є в обох"],
      [data.counts.union_addresses,"Усього до звірки"]
    ]) {
      const tile = element("div", "register-stat");
      add(tile,element("strong", "", count), element("span", "", label));
      totals.appendChild(tile);
    }
    root.appendChild(totals);
    const gaps=data.entries.filter(e=>e.origin==="document_only").map(e=>e.address).sort((x,y)=>x-y),ranges=[];
    for(const n of gaps){const last=ranges[ranges.length-1];if(last&&n===last[1]+1)last[1]=n;else ranges.push([n,n]);}
    if(ranges.length){
      const gapBox=element("details","register-gaps"),gapHead=element("summary","","Не покрито профілем: "+gaps.length+" з "+data.counts.document_addresses+" адрес документа · "+ranges.length+" діапазонів");
      gapBox.appendChild(gapHead);
      gapBox.appendChild(element("p","register-note",ranges.map(r=>r[0]===r[1]?String(r[0]):r[0]+"–"+r[1]).join(", ")));
      root.appendChild(gapBox);
    }
    const toolbar = element("div", "register-toolbar");
    const search=element("input","search-field");
    search.type="search";search.placeholder="Адреса, 0xHEX, назва поля, розділ…";
    search.setAttribute("aria-label","Пошук у звірці регістрів");
    const origin=element("select","");
    origin.setAttribute("aria-label","Джерело адреси");
    for (const [val,label] of [
      ["","Усі адреси"],["both","У двох джерелах"],
      ["document_only","Лише V105.3"],["profile_only","Лише профіль"]
    ]) {const option=element("option","",label);option.value=val;origin.appendChild(option);}
    const zone=element("select","");
    zone.setAttribute("aria-label","Група регістрів");
    for (const [val,label] of [
      ["","Усі групи"],["identity","Ідентифікація"],
      ["settings","Налаштування"],["telemetry","Телеметрія"],
      ["custom","Спеціальні"],["battery","Батарейний пакет"],
      ["language","Мовні"],["profile","Інші адреси профілю"]
    ]) {const option=element("option","",label);option.value=val;zone.appendChild(option);}
    add(toolbar,search,origin,zone);root.appendChild(toolbar);
    const indicator=element("p","register-note");root.appendChild(indicator);
    const wrap=element("div","table-wrap"),table=element("table","data-table");
    const head=element("thead",""),tr=element("tr","");
    for(const label of ["Адреса","Джерело","Розділ V105.3","Назви полів профілю","Од. з профілю"])tr.appendChild(element("th","",label));
    head.appendChild(tr);
    const body=element("tbody","");add(table,head,body);wrap.appendChild(table);root.appendChild(wrap);
    const badges={both:"Два джерела",document_only:"Лише V105.3",profile_only:"Лише deye_p3"};
    let matched=[];
    function draw(start,end){
      clear(body);wrap.scrollTop=0;
      for(const entry of matched.slice(start,end)){
        const row=element("tr","register-row");
        add(row,element("td","",entry.address+" ("+entry.hex+")"));
        const cell=element("td",""),badge=element("span","register-badge "+entry.origin,badges[entry.origin]||"—");
        cell.appendChild(badge);row.appendChild(cell);
        add(row,element("td","",entry.zone),
          element("td","",entry.names.length?entry.names.join("; "):"Немає у профілі — див. джерело V105.3"),
          element("td","",entry.units.length?entry.units.join(", "):"—"));
        body.appendChild(row);
      }
      indicator.textContent="Знайдено адрес: "+matched.length+
        " · у документі 777 рядків, включно з повторними адресами";
    }
    const pager=pageControls(root,draw);
    function filter(){
      const query=search.value.trim().toLocaleLowerCase("uk");
      matched=data.entries.filter(entry=>
        (!origin.value||origin.value===entry.origin)&&(!zone.value||zone.value===entry.kind)&&
        (!query||[entry.address,entry.hex,entry.zone,...entry.names,...entry.units].join(" ").toLocaleLowerCase("uk").includes(query)));
      pager.reset(matched.length);
    }
    search.addEventListener("input",filter);
    origin.addEventListener("change",filter);
    zone.addEventListener("change",filter);
    filter();
    root.appendChild(element("p","register-note",
      "Довідник адрес не доводить сумісність конкретної прошивки. Особливо обережно: 60–499 — налаштування; 10000+ — окремий опис батарейних пакетів; 20000+ — мовні ресурси. Жодних записів FC05/06/10/15/16 застосунок не виконує."));
  } catch(_error){
    if(current(cycle))root.appendChild(createEmpty("Довідник поки недоступний",
      "Немає локального файла звірки. Показники MySQL залишаються доступними в інших розділах."));
  }
}
    return Object.freeze({renderModbus,renderRegisterReference});
  }
  root.RakursRegisterRoutes=Object.freeze({create,matchesCoverage,addressList});
})(window);

"use strict";
/* Route-local UI; uses the existing authenticated API and injected helpers. */
(function(root){
function reviewJsonl(input) {
  const lines=input.replace(/^\uFEFF/,"").split(/\r?\n/);
  if(lines.at(-1)==="")lines.pop();
  if(lines.length>100000)throw Error("Ліміт рядків");
  const errors=[],fields=new Map();let valid=0,invalid=0;
  const reject=(line,reason)=>{invalid++;if(errors.length<20)errors.push({line,reason});};
  for(let i=0;i<lines.length;i++){
    const line=lines[i];
    if(!line.trim()){reject(i+1,"Порожній рядок");continue;}
    if(line.length>1048576){reject(i+1,"Завеликий рядок");continue;}
    let row;
    try{row=JSON.parse(line);}catch(_){reject(i+1,"Некоректний JSON");continue;}
    if(row===null||typeof row!=="object"||Array.isArray(row)){reject(i+1,"Очікується JSON-об’єкт");continue;}
    valid++;
    for(const key of Object.keys(row)){
      if(fields.has(key))fields.set(key,fields.get(key)+1);
      else if(fields.size<1000)fields.set(key,1);
    }
  }
  return {lines:lines.length,valid,invalid,errors,fields:Array.from(fields,([key,count])=>({key,count})).sort((a,b)=>b.count-a.count).slice(0,30)};
}
// UI hint only: the API and dispatcher independently validate the full packet.
function archiveReplayCandidate(text){
  try{
    const lines=text.replace(/^\uFEFF/,"").split(/\r?\n/);
    if(lines.at(-1)==="")lines.pop();
    if(!lines.length||lines.length>1000)return false;
    const frames=new Set();
    for(const line of lines){
      const r=JSON.parse(line);
      if(!r||r.policy!=="bracket_good_vacant"||r.proof?.policy!=="historical_bracket_600_v1"||
         !Number.isSafeInteger(r.frame_id)||r.frame_id<=0||![1,2].includes(r.device))return false;
      frames.add(r.frame_id);
    }
    return frames.size<=64;
  }catch(_){return false;}
}
const V1066_DIGEST="bfafc001ea655db79d851b8cac8975e7153289255e2a4ccccd2f3c480dac1314";
function conditionalReceipt(hash){return hash===V1066_DIGEST;}
const JOB_PHASE={audit:"Перевірка архіву",approval:"Погодження плану",apply:"Запис в архів",verify:"Незалежна перевірка",plan_refresh:"Планування перерахунку",refresh:"Перерахунок",complete:"Завершено"};
const JOB_STATE={queued:"У черзі",running:"Виконується",waiting:"Очікує підтвердження",failed:"Помилка",done:"Завершено"};
function importJobLabel(j){
  const phase=JOB_PHASE[j.phase]||"Невідомо",state=JOB_STATE[j.state]||"Невідомо";
  return phase===state?phase:phase+" · "+state;
}
function importJobProgress(steps){
  const total=steps.length,done=steps.filter(s=>s.state==="done").length;
  return {total,done,failed:steps.filter(s=>s.state==="failed").length};
}
  function create({main,state,api,current,addStatusMessage,section,panel,element,add,time,createEmpty,displayDeviceKey,deviceLabel,settingsField,message,fetchInitialStatus}){
async function renderTable(path, sectionName, headings, fields, cycle) {
  addStatusMessage();
  section(sectionName, "Записи з MySQL rakurs");
  const root = panel();
  main.appendChild(root);
  try {
    const payload = await api(path);
    if (!current(cycle)) return;
    const source = payload.events || payload.devices || payload.batches || [];
    if (!source.length) { root.appendChild(createEmpty("Записів поки немає", "Наявні записи відображаються без підстановки значень.")); return; }
    const wrap = element("div", "table-wrap"), table = element("table", "data-table");
    const thead = element("thead", ""), tr = element("tr", "");
    headings.forEach(t => tr.appendChild(element("th", "", t)));
    thead.appendChild(tr);
    const tbody = element("tbody", "");
    source.forEach(item => {
      const row = element("tr", "");
      fields.forEach(field => {
        const raw = item[field];
        const displayed = field === "commissioned_at_utc" && !raw ?
          "Не зазначено" : field.endsWith("_utc") ? time(raw) :
          field === "kind" && raw === "inverter" ? "Інвертор" :
          field === "device_key" ? displayDeviceKey(raw) :
          (raw ?? "—");
        row.appendChild(element("td", "", displayed));
      });
      tbody.appendChild(row);
    });
    add(table, thead, tbody); wrap.appendChild(table); root.appendChild(wrap);
  } catch (_error) { if (current(cycle)) root.appendChild(createEmpty("База недоступна", "Не вдалося прочитати записи.")); }
}

function renderSharedRs485Guide(cfg) {
  const root=panel("Одна шина RS485 · два Deye · один TRB145",
    "Modbus Unit ID адресує інвертор. Parallel A/B (CAN), BMS і Meter-485 — окремі інтерфейси.");
  root.className+=" settings-panel shared-bus-guide";
  const chain=element("div","shared-bus-chain");
  for(const label of ["Rakurs · один Modbus master","VPN → Teltonika TRB145",
                      "Одна шина RS485 A/B","Deye №1 і Deye №2"])
    chain.appendChild(element("div","shared-bus-node",label));
  root.appendChild(chain);
  const buses=cfg.shared_rs485_buses||[];
  const physical=(cfg.devices||[]).filter(d=>d.member_kind==="physical" &&
    [1,2].includes(Number(d.slot_no)));
  root.appendChild(element("h3","","Підключення з конфігурації MySQL"));
  if(!physical.length) root.appendChild(element("p","parallel-warning",
    "Очікується введення каналу RS485 в експлуатацію."));
  const cards=element("div","shared-bus-inverters");
  for(const slot of [1,2]){
    const d=physical.find(item=>Number(item.slot_no)===slot);
    const card=element("div","shared-bus-inverter");
    card.appendChild(element("strong","","Deye №"+slot));
    const name=d?.display_name;
    if(!d)card.appendChild(element("span","","Фізичний інвертор не зареєстрований"));
    else if(name&&name!=="Deye №"+slot&&name!==d.device_key)card.appendChild(element("span","",name));
    card.appendChild(element("span","",
      "Modbus ID: "+(d?.slave_id??"не вказано")+" · "+(d?.parallel_role==="unverified"?"Роль у паралелі (ведучий/ведений) не задана в налаштуваннях RAKURS":d?.parallel_role||"роль невідома")));
    card.appendChild(element("small","",d?.member_verified && d?.transport_verified &&
      d?.verified_connection ? "Конфігурацію каналу підтверджено" :
      "Канал не введено в експлуатацію"));
    cards.appendChild(card);
  }
  root.appendChild(cards);
  for(const bus of buses){
    const card=element("div","shared-bus-result");
    card.appendChild(element("strong","",
      (bus.gateway_ip||"Шлюз не вказано")+":"+(bus.gateway_port||"—")+
      " · "+(bus.transports.join(", ")||"Режим не налаштовано")));
    card.appendChild(element("span","",
      "Слоти: "+(bus.slots.join(", ")||"—")+
      " · Modbus ID: "+(bus.slave_ids.join(", ")||"—")));
    card.appendChild(element("small",bus.ready?"shared-bus-valid":"shared-bus-alert",
      bus.ready ? "Канал налаштовано для опитування" :
      bus.issues.join("; ")));
    root.appendChild(card);
  }
  const rules=element("ul","shared-bus-rules");
  for(const rule of [
    "Два кабелі моніторингового Modbus RS485 з'єднуються паралельно на спільній шині A/B; Parallel A/B (CAN), BMS і Meter-485 не використовувати для цього.",
    "Для спільного TRB145 задайте однакові IP-адресу, TCP-порт і транспорт, але різні Modbus Unit ID. Адреси 01/02 — лише приклад до звірки з LCD Modbus SN.",
    "Режим Modbus TCP шлюзу: Unit ID у заголовку MBAP, а на TRB145 перевірити «Server ID obtained from TCP». Для прозорого RTU-over-TCP потрібен цілий RTU-кадр із CRC.",
    "Реальний порт, прошивку, полярність A/B, термінування шини та обидві відповіді FC03 потрібно перевірити перед запуском.",
    "Колектор Rakurs дозволяє тільки FC03/FC04. Ніяких записів FC06/FC16, перемикань Master/Slave або зміни налаштувань батареї.",
    "Карта Developer089 охоплює інші SG05LP3 до 12 кВт, тому для SUN-20K-SG05LP3-EU-SM2 її ще треба перевірити. Не подвоювати спільні SOC, CT і мережеві значення."
  ]) rules.appendChild(element("li","",rule));
  const instructions=element("details","settings-instructions");
  instructions.appendChild(element("summary","","Інструкція підключення та перевірки RS485"));
  instructions.appendChild(rules);
  const manual=element("a","parallel-open-link","Офіційний посібник Deye 14–20 кВт");
  manual.href="https://www.deyeinverter.com/deyeinverter/2024/10/08/%E5%82%A8%E8%83%BD%E4%B8%89%E7%9B%B8-sun-14-20k-sg05lp3-eu-sm2.pdf";
  manual.target="_blank"; manual.rel="noopener noreferrer";
  instructions.appendChild(manual);root.appendChild(instructions);
  return root;
}

// A scheduler heartbeat, the last hardware outcome and an enabled switch
// are independent observations. Never label normal waiting as an error.
function pollingState(cfg){
  if(!cfg||cfg.available===false)return "Невідомо";
  if(cfg.enabled===false)return "Вимкнено";
  if(cfg.enabled!==true)return "Невідомо";
  if(!cfg.worker_online)return "Агент офлайн";
  const runtime=cfg.runtime||{};
  if(runtime.state==="error")return "Помилка опитування";
  if(runtime.state==="blocked")return "Опитування заблоковано";
  if(runtime.state==="manual")return "Разове опитування";
  if(runtime.state==="probing")return "Зчитування / перевірка";
  if(runtime.last_error)return "Останнє читання з помилкою";
  if(runtime.state==="active")return "Увімкнено · очікування циклу";
  return "Увімкнено · стан циклу не підтверджено";
}


const JOB_STEP={site:"Баланс об’єкта",energy:"Енергетика",mppt:"MPPT",calendar:"Календар інверторів",site_calendar:"Календар об’єкта"};
function renderImportJobs(cycle){
  const pane=panel("Відновлення історії","Підтверджені архівні JSONL-пакети. Звичайні CSV/XLSX залишаються окремими імпортованими даними.");
  const summary=element("p","subtle","Завантаження завдань…"),selector=element("select","");
  selector.setAttribute("aria-label","Вибрати завдання імпорту");
  const reload=element("button","settings-save","Оновити стан");reload.type="button";
  const detail=element("div",""),feedback=element("p","subtle","");
  feedback.setAttribute("aria-live","polite");
  const controls=element("div","settings-fields"),field=element("label","settings-field");
  add(field,element("span","","Завдання"),selector);add(controls,field,reload);
  add(pane,summary,controls,feedback,detail);main.appendChild(pane);
  let selected="",busy=false,mutating=false,serial=0,timer=null,eventCursor=null,eventRows=[];
  const active=()=>current(cycle)&&pane.isConnected;
  const hash=v=>typeof v==="string"&&/^[0-9a-f]{64}$/.test(v);
  function schedule(){
    if(timer!==null)window.clearTimeout(timer);
    if(active())timer=window.setTimeout(()=>{timer=null;if(active())refresh();},5000);
  }
  function table(headings,rows){
    const wrap=element("div","table-wrap"),t=element("table","data-table"),head=element("thead",""),hr=element("tr","");
    headings.forEach(x=>hr.appendChild(element("th","",x)));head.appendChild(hr);
    const body=element("tbody","");
    for(const cells of rows){const tr=element("tr","");cells.forEach(x=>tr.appendChild(element("td","",String(x??"—"))));body.appendChild(tr);}
    add(t,head,body);wrap.appendChild(t);return wrap;
  }
  async function mutate(batch,action,body={}){
    if(!active()||mutating||!hash(batch)||!state.csrf)return false;
    mutating=true;serial++;feedback.textContent="Надсилання запиту…";
    try{
      await api("/import-jobs/"+batch+"/"+action,{body});
      if(!active())return false;
      selected=batch;eventRows=[];eventCursor=null;
      feedback.textContent="Запит прийнято. Фактичний стан визначає виконавець.";
      return true;
    }catch(e){if(active())feedback.textContent=e.message||"Не вдалося виконати операцію.";return false;}
    finally{mutating=false;if(active()){detail.replaceChildren();refresh();}}
  }
  function show(data){
    const j=data.job,steps=data.steps||[],events=data.events||[];
    if(!j||j.batch_sha256!==selected)throw Error("Некоректна відповідь черги.");
    eventRows=events;eventCursor=data.next_after;
    detail.replaceChildren();
    const p=importJobProgress(steps);
    add(detail,element("p","","Стан: "+importJobLabel(j)),
        element("p","subtle","Спроб: "+j.attempt+" · Оновлено: "+time(j.updated_utc)));
    if(j.error_code)detail.appendChild(element("p","parallel-warning","Код помилки: "+j.error_code));
    if(p.total){
      const progress=element("progress","");progress.max=p.total;progress.value=p.done;
      progress.setAttribute("aria-label","Виконані етапи перерахунку");
      add(detail,element("p","","Перераховано: "+p.done+" / "+p.total+" · Помилки: "+p.failed),progress);
    }
    if(j.phase==="approval"&&j.state==="waiting"&&hash(j.plan_sha256)){
      const confirm=element("button","settings-save","Погодити відновлення архіву");confirm.type="button";confirm.disabled=mutating;
      const proof=element("p","subtle","SHA-256 плану: "+j.plan_sha256);proof.style.overflowWrap="anywhere";
      const check=element("input","");check.type="checkbox";check.setAttribute("aria-label","Підтвердити запис перевірених даних");
      const label=element("label","");add(label,check,element("span",""," Підтверджую транзакційний запис перевірених даних у первинний архів."));
      confirm.disabled=true;check.onchange=()=>{confirm.disabled=!check.checked||mutating;};
      confirm.onclick=()=>{if(check.checked){confirm.disabled=true;mutate(j.batch_sha256,"approve",{plan_sha256:j.plan_sha256});}};
      add(detail,proof,label,confirm);
    }
    if(j.state==="failed"){
      const retry=element("button","settings-save","Повторити невдалі етапи");retry.type="button";retry.disabled=mutating;
      retry.onclick=()=>{retry.disabled=true;mutate(j.batch_sha256,"retry");};detail.appendChild(retry);
      if(j.phase==="verify")detail.appendChild(element("p","subtle","Повторна перевірка не виконує повторного архівного запису."));
    }
    if(steps.length){
      const d=element("details","settings-instructions");d.appendChild(element("summary","","Етапи за датами ("+steps.length+")"));
      d.appendChild(table(["Дата","Підсистема","Стан","Спроб","Помилка"],steps.map(s=>[s.local_day,JOB_STEP[s.subsystem]||s.subsystem,JOB_STATE[s.state]||s.state,s.attempt,s.error_code])));detail.appendChild(d);
    }
    const log=element("details","settings-instructions");log.appendChild(element("summary","","Журнал операцій"));detail.appendChild(log);
    function renderEvents(){
      while(log.childNodes.length>1)log.removeChild(log.lastChild);
      log.appendChild(table(["Час","Фаза / підсистема","Дата","Стан","Спроб","Помилка"],eventRows.map(e=>[time(e.created_utc),e.event_kind==="step"?(JOB_STEP[e.subsystem]||e.subsystem):(JOB_PHASE[e.phase]||e.phase),e.local_day,JOB_STATE[e.state]||e.state,e.attempt,e.error_code])));
      if(eventCursor!==null&&eventCursor!==undefined&&eventRows.length<1000){
        const more=element("button","settings-save","Наступні події");more.type="button";
        more.onclick=async()=>{const batch=selected,cursor=eventCursor;more.disabled=true;
          try{const next=await api("/import-jobs/"+batch+"?after="+encodeURIComponent(cursor));
            if(active()&&selected===batch&&log.isConnected){eventRows=eventRows.concat(next.events||[]);eventCursor=next.next_after;renderEvents();}}
          catch(e){if(active())feedback.textContent=e.message||"Журнал недоступний";}
          finally{if(more.isConnected)more.disabled=false;}
        };log.appendChild(more);
      }
    }
    renderEvents();
  }
  async function refresh(){
    if(!active()||busy||mutating){schedule();return;}
    // Preserve approval interaction and opened history while the user reads.
    if(detail.querySelector("input:checked")||detail.querySelector("details[open]")){schedule();return;}
    busy=true;const id=++serial;reload.disabled=true;
    try{
      const data=await api("/import-jobs");
      if(!active()||serial!==id)return;
      const jobs=(data.jobs||[]).filter(j=>hash(j.batch_sha256));
      if(!jobs.some(j=>j.batch_sha256===selected))selected=jobs[0]?.batch_sha256||"";
      selector.replaceChildren();
      for(const j of jobs){const option=element("option","",j.batch_sha256.slice(0,12)+" · "+importJobLabel(j));option.value=j.batch_sha256;selector.appendChild(option);}
      selector.value=selected;selector.disabled=!jobs.length;
      summary.textContent=jobs.length?"Завдань: "+jobs.length:"Завдань ще немає. Почніть із підтвердженого імпорту з приватного сховища.";
      if(!selected){detail.replaceChildren();return;}
      const batch=selected,view=await api("/import-jobs/"+batch);
      if(active()&&serial===id&&selected===batch)show(view);
    }catch(e){if(active()&&serial===id){detail.replaceChildren();summary.textContent="Стан черги недоступний: "+(e.message||"помилка API");}}
    finally{busy=false;if(active()){reload.disabled=false;schedule();}}
  }
  selector.onchange=()=>{selected=selector.value;serial++;detail.replaceChildren();refresh();};
  reload.onclick=()=>{detail.replaceChildren();refresh();};
  refresh();
  return {enqueue:batch=>mutate(batch,"enqueue")};
}

async function renderJsonlReview(cycle){
  section("Імпорт даних","JSONL RAKURS · CSV та XLSX Deye / Solarman");
  if(state.role!=="admin"){
    main.appendChild(createEmpty("Потрібні права адміністратора","Увійдіть з адміністративним обліковим записом."));return;
  }
  const box=panel("Завантаження файлу","Виберіть файл, перевірте та підтвердьте імпорт. Відновлення первинного архіву RAKURS потребує окремої перевірки й погодження запису. CSV/XLSX не змінюють первинний архів.");
  box.className+=" settings-panel";
  const controls=element("div","settings-fields"),label=element("label","settings-field"),picker=element("input","");
  picker.type="file";picker.accept=".jsonl,.csv,.xlsx";picker.setAttribute("aria-label","Вибрати файл");
  add(label,element("span","","CSV або JSONL до 20 МіБ · XLSX до 5 МіБ"),picker);controls.appendChild(label);box.appendChild(controls);
  const batchLog=panel("Останні імпорти в MySQL","Київський час · до 20 файлів");
  const batches=element("div","");batchLog.appendChild(batches);
  async function refreshImports(){
    try{
      const data=await api("/jsonl-intake/imports");
      if(!current(cycle))return;
      batches.replaceChildren();
      for(const b of data.batches)batches.appendChild(element("p","",b.filename+" · "+b.count+" вимірювань · "+time(b.at)));
      if(!data.batches.length)batches.textContent="Поки немає імпортів.";
    }catch(e){if(current(cycle))batches.textContent=e.message||"Історія недоступна";}
  }
  const options=element("div","settings-fields");
  const device=settingsField(options,"Інвертор","","select",[["","Виберіть"],["1","Deye #1"],["2","Deye #2"]]);
  const column=settingsField(options,"Номер стовпця часу","1","number");
  const zone=settingsField(options,"Час у файлі","Europe/Kyiv","select",[["Europe/Kyiv","Київ"],["UTC","UTC"]]);
  options.style.display="none";options.hidden=true;box.appendChild(options);
  const preview=element("button","settings-save","Перевірити перед імпортом");
  const apply=element("button","settings-save","Підтвердити імпорт");
  preview.type=apply.type="button";preview.disabled=true;apply.hidden=true;
  const report=element("div","");report.setAttribute("aria-live","polite");
  const archiveAction=element("button","settings-save","Перевірити для відновлення архіву");
  archiveAction.type="button";archiveAction.hidden=true;
  const archiveFeedback=element("p","subtle","");archiveFeedback.setAttribute("aria-live","polite");
  add(box,preview,report,apply,archiveAction,archiveFeedback);
  let plan="",revision=0,flowBusy=false;
  function setBusy(busy){
    flowBusy=busy;
    for(const f of [picker,device,column,zone,preview,apply,archiveAction])f.disabled=busy;
    if(!busy){
      const file=picker.files?.[0],table=!!file&&/\.(csv|xlsx)$/i.test(file.name);
      preview.disabled=!file||(!table&&!/\.jsonl$/i.test(file.name))||(table&&!device.value);
    }
  }
  async function ensureReceipt(file,hash,rowCount){
    const matches=r=>r?.sha256===hash&&r.bytes===file.size&&r.rows===rowCount&&r.state==="received_only";
    const existing=await api("/jsonl-intake");
    if((existing.receipts||[]).some(matches))return;
    const response=await fetch("/api/v1/jsonl-intake",{method:"POST",credentials:"same-origin",headers:{
      "Content-Type":"application/x-ndjson","X-CSRF-Token":state.csrf,
      "X-File-SHA256":hash,"X-File-Name":encodeURIComponent(file.name)},body:file});
    const payload=await response.json().catch(()=>({}));
    if(response.ok&&matches(payload.receipt))return;
    if(response.status===409){
      const readback=await api("/jsonl-intake");
      if((readback.receipts||[]).some(matches))return;
    }
    throw Error(payload.error||"Не підтверджено збереження JSONL.");
  }
  function offerArchive(file,hash,rowCount,id){
    archiveAction.hidden=false;
    archiveFeedback.textContent="Пакет можна передати на перевірку первинного архіву. Запис відсутніх вимірювань потребуватиме окремого погодження.";
    archiveAction.onclick=async()=>{
      if(flowBusy||!current(cycle)||id!==revision)return;
      setBusy(true);
      try{
        await ensureReceipt(file,hash,rowCount);
        if(!current(cycle)||id!==revision)return;
        const accepted=await jobs.enqueue(hash);
        if(!current(cycle)||id!==revision)return;
        if(accepted){
          archiveAction.hidden=true;
          archiveFeedback.textContent="Запит прийнято. Дивіться стан у розділі «Відновлення історії».";
        }else archiveFeedback.textContent="Не вдалося поставити пакет у чергу. Дивіться повідомлення в розділі «Відновлення історії».";
        await refreshHistory();
      }catch(e){if(current(cycle)&&id===revision)archiveFeedback.textContent=e.message;}
      finally{if(current(cycle)&&id===revision)setBusy(false);}
    };
  }
  function resetPlan(){
    revision++;plan="";apply.hidden=true;report.replaceChildren();archiveAction.hidden=true;archiveAction.onclick=null;archiveFeedback.textContent="";
    const file=picker.files?.[0];
    const table=!!file&&/\.(csv|xlsx)$/i.test(file.name);
    options.hidden=!table;options.style.display=table?"":"none";
    preview.disabled=!file||(!table&&!/\.jsonl$/i.test(file.name))||(table&&!device.value);
  }
  picker.addEventListener("change",resetPlan);
  for(const field of [device,column,zone])field.addEventListener("input",resetPlan);
  function showImport(response,r,name,report,apply){
      if(!response.ok||!r.total)throw Error(r.error||"Не вдалося отримати результат. Перевірте історію імпортів.");
      report.replaceChildren(element("p","",name+" · Deye #"+r.devices.join(", #")+" · "+r.first+" — "+r.last),
        element("p","","Вимірювань: "+r.total+" · Нових: "+r.new+" · Дублікатів: "+r.duplicates+" · Конфліктів: "+r.conflicts));
      if(r.written){
        report.appendChild(element("strong","","Записано в MySQL: "+r.written));refreshImports();return;
      }
      for(const [d,t,k,v] of r.examples)report.appendChild(element("p","subtle","#"+d+" · "+t+" · "+k+" = "+v));
      if(r.token){
        apply.textContent="Імпортувати в MySQL ("+r.new+")";apply.hidden=false;return r.token;
      }else report.appendChild(element("p","parallel-warning",r.conflicts?"Конфлікт значень. Запис заблоковано.":"Нових вимірювань немає."));
  }
  function storedImport(item,receipt){
    const check=element("button","settings-save","Перевірити перед імпортом");
    const confirm=element("button","settings-save","Підтвердити імпорт");
    const output=element("div","");
    output.setAttribute("aria-live","polite");
    check.type=confirm.type="button";confirm.hidden=true;
    const controls=element("div","");
    add(controls,check,output,confirm);item.appendChild(controls);
    let ticket="";
    async function submit(write){
      if(check.disabled||!current(cycle)||!item.isConnected||(write&&!ticket))return;
      const headers={"X-CSRF-Token":state.csrf};
      if(write)headers["X-Import-Confirm"]=ticket;
      ticket="";confirm.hidden=true;check.disabled=true;
      output.textContent=write?"Запис у MySQL…":"Перевірка збереженого файлу…";
      try{
        const response=await fetch("/api/v1/jsonl-intake/"+receipt.sha256+"/import",
          {method:"POST",credentials:"same-origin",headers});
        const r=await response.json().catch(()=>({}));
        if(!current(cycle))return;
        ticket=showImport(response,r,receipt.filename,output,confirm)||"";
        if(r.written){check.hidden=true;confirm.hidden=true;}
      }catch(e){
        if(current(cycle)){output.textContent=e.message;if(write)refreshImports();}
      }finally{check.disabled=false;}
    }
    check.onclick=()=>submit(false);
    confirm.onclick=()=>submit(true);
    if(receipt.rows<=1000){
      const queueButton=element("button","settings-save","Перевірити для відновлення архіву");queueButton.type="button";
      queueButton.onclick=()=>{if(current(cycle)&&item.isConnected)jobs.enqueue(receipt.sha256);};
      controls.appendChild(queueButton);
      controls.appendChild(element("p","subtle","Після проміжного імпорту. Запис у первинний архів потребує окремого погодження."));
    }
  }
  async function submitImport(confirm){
    const file=picker.files?.[0],id=revision,token=confirm?plan:"";
    if(flowBusy||!file||preview.disabled||(confirm&&!token))return;
    const table=/\.(csv|xlsx)$/i.test(file.name);
    if(!file.size||file.size>(/\.xlsx$/i.test(file.name)?5:20)*1024*1024){
      report.textContent="Перевірте розмір файлу.";return;
    }
    plan="";apply.hidden=true;archiveAction.hidden=true;archiveFeedback.textContent="";setBusy(true);
    report.textContent=confirm?"Запис у MySQL…":"Перевірка файлу та пошук дублікатів…";
    try{
      const bytes=await file.arrayBuffer();
      const hash=await window.crypto.subtle.digest("SHA-256",bytes);
      const digest=Array.from(new Uint8Array(hash),v=>v.toString(16).padStart(2,"0")).join("");
      const decoded=table?"":new TextDecoder("utf-8",{fatal:true}).decode(bytes);
      if(!table&&conditionalReceipt(digest)){
        if(current(cycle)&&id===revision)report.textContent="Умовні вимірювання V1066: лише приватне зберігання та перегляд. Імпорт і статистику заблоковано.";
        return;
      }
      const candidate=!table&&archiveReplayCandidate(decoded);
      const rowCount=candidate?reviewJsonl(decoded).valid:0;
      if(!current(cycle)||id!==revision)return;
      if(confirm&&candidate){
        await ensureReceipt(file,digest,rowCount);
        if(!current(cycle)||id!==revision)return;
      }
      const headers={"Content-Type":"application/octet-stream","X-CSRF-Token":state.csrf,
        "X-File-SHA256":digest,
        "X-Import-Name":encodeURIComponent(file.name)};
      if(table)Object.assign(headers,{"X-Import-Device":device.value,"X-Import-Column":column.value,"X-Import-Zone":zone.value});
      if(token)headers["X-Import-Confirm"]=token;
      const response=await fetch("/api/v1/jsonl-intake?action=import",{method:"POST",credentials:"same-origin",headers,body:file});
      const r=await response.json().catch(()=>({}));
      if(!current(cycle)||id!==revision)return;
      if(candidate&&response.status===422&&r.error==="Цей файл уже імпортовано"){
        report.textContent=r.error;
        offerArchive(file,digest,rowCount,id);
      }else{
        plan=showImport(response,r,file.name,report,apply)||"";
        if(candidate&&plan)apply.textContent="Зберегти та імпортувати в MySQL ("+r.new+")";
        if(candidate&&r.written){
          if(r.written===rowCount&&r.total===rowCount)offerArchive(file,digest,rowCount,id);
          else archiveFeedback.textContent="Частковий імпорт: пакет не можна передати на відновлення первинного архіву.";
          await refreshHistory();
        }
      }
    }catch(e){
      if(current(cycle)&&id===revision){report.textContent=e.message;if(confirm)refreshImports();}
    }finally{
      if(current(cycle)&&id===revision)setBusy(false);
    }
  }
  preview.onclick=()=>submitImport(false);apply.onclick=()=>submitImport(true);
  refreshImports();
  const result=element("div","");result.setAttribute("aria-live","polite");box.appendChild(result);
  box.appendChild(element("p","subtle","До 50 000 вимірювань. У таблиці перший рядок містить назви стовпців з одиницями. Один файл на інвертор. CSV у UTF-8, XLSX з одним аркушем без формул."));
  add(main,box,batchLog);
  const jobs=renderImportJobs(cycle);
  const history=panel("Приватне сховище JSONL","Перевірте збережений файл без повторного завантаження. Запис у MySQL потребує окремого підтвердження.");
  main.appendChild(history);
  async function refreshHistory(){
    try{
      const response=await api("/jsonl-intake");if(!current(cycle))return;
      const previous=history.querySelector(".jsonl-history");if(previous)previous.remove();
      const list=element("ul","jsonl-history");
      for(const receipt of response.receipts||[]){
        const item=element("li","",receipt.filename+" · Рядків: "+receipt.rows+" · "+time(receipt.received_at_utc)+" · SHA-256 "+receipt.sha256);
        item.style.overflowWrap="anywhere";
        // Synthetic QA uploads stay listed for audit, without restore actions,
        // so test rows cannot reach the archive by mistake.
        if(/synthetic|(^|[-_.])qa([-_.]|$)/i.test(String(receipt.filename||""))){
          item.classList.add("jsonl-test-file");
          item.appendChild(element("p","subtle","Тестовий файл перевірки · не для відновлення архіву."));
          list.appendChild(item);continue;
        }
        if(conditionalReceipt(receipt.sha256)){
          const check=element("button","settings-save","Переглянути умовні вимірювання V1066");
          const output=element("div","");
          output.setAttribute("aria-live","polite");check.type="button";
          add(item,element("p","subtle","Умовно декодовані дані · не включено до підтвердженої історії та статистики."),check,output);
          check.onclick=async()=>{
            if(check.disabled||!current(cycle)||!item.isConnected)return;
            check.disabled=true;output.textContent="Перевірка цілісності…";
            try{
              const r=await api("/jsonl-intake/"+receipt.sha256+"/reconcile");
              if(!current(cycle)||!item.isConnected)return;
              if(r.format!=="rakurs.conditional-candidate.v1"||r.rows!==68||r.frames!==4||r.signals!==64||
                 r.import_available!==false||r.aggregate_eligible!==false||r.firmware_compatibility_proven!==false||
                 r.database_writes!==0||r.candidates?.length!==68)throw Error("Не підтверджено умовний пакет");
              output.replaceChildren(element("p","","68 полів · 64 сигнали · 4 кадри · Deye №1"),
                element("p","subtle","Цілісність підтверджено. Сумісність перехідної ідентичності R12 не доведена. Час UTC; значення у вихідних одиницях декодування."));
              const frames=new Map();
              for(const row of r.candidates){
                if(!frames.has(row.frame_id)){
                  const detail=element("details","");
                  detail.appendChild(element("summary","","Кадр "+row.frame_id+" · "+row.observed_at_utc));
                  const list=element("ul","");
                  detail.appendChild(list);output.appendChild(detail);frames.set(row.frame_id,list);
                }
                const value=row.candidate_value_decimal??row.candidate_value_text??"—";
                frames.get(row.frame_id).appendChild(element("li","",row.field_key+
                  (row.signal_key?" · "+row.signal_key:"")+" = "+value+
                  " · raw: "+row.raw_words.join(", ")+" · умовне"));
              }
            }catch(e){if(current(cycle)&&item.isConnected)output.textContent=e.message||"Перегляд недоступний";}
            finally{check.disabled=false;}
          };
          list.appendChild(item);continue;
        }
        if(/^[0-9a-f]{64}$/.test(receipt.sha256)&&receipt.rows<=50000)storedImport(item,receipt);
        if(/^[0-9a-f]{64}$/.test(receipt.sha256)&&receipt.rows<=1000){
          const check=element("button","settings-save","Звірити сигнали");check.title="Формат звірки signal-audit.v1";
          check.type="button";const report=element("p","subtle","");report.setAttribute("aria-live","polite");
          add(item,check,report);
          check.addEventListener("click",async()=>{
            if(check.disabled||!current(cycle))return;check.disabled=true;report.textContent="Звірка…";
            try{
              const r=await api("/jsonl-intake/"+receipt.sha256+"/reconcile");
              if(current(cycle))report.textContent="Збіги: "+r.matched+" · Відсутні: "+r.missing+" · Конфлікти: "+r.conflicting+" · Походження не підтверджено. Записів у БД: 0.";
            }catch(error){if(current(cycle))report.textContent=error.message||"Звірка недоступна";}
            finally{if(current(cycle))check.disabled=false;}
          });
        }
        list.appendChild(item);
      }
      if(!list.childNodes.length)list.appendChild(element("li","","Файлів ще немає."));history.appendChild(list);
    }catch(_){if(current(cycle)&&!history.querySelector(".jsonl-history"))history.appendChild(element("p","jsonl-history parallel-warning","Сховище приймання недоступне."));}
  }
  refreshHistory();
  const schemaPane=panel("Сумісність структури MySQL","Тільки метадані таблиць. Не є підтвердженням готовності до імпорту.");
  const schemaResult=element("div","");
  schemaResult.setAttribute("aria-live","polite");
  const schemaButton=element("button","settings-save","Перевірити структуру архіву");
  schemaButton.type="button";add(schemaPane,schemaButton,schemaResult);main.appendChild(schemaPane);
  schemaButton.addEventListener("click",async()=>{
    if(schemaButton.disabled||!current(cycle))return;
    schemaButton.disabled=true;schemaResult.textContent="Перевірка…";
    try{
      const report=await api("/jsonl-intake/schema");if(!current(cycle))return;
      schemaResult.replaceChildren(element("p","subtle","Таблиць із видимими обов’язковими колонками: "+report.visible+" / "+report.expected));
      const list=element("ul","");
      const labels={visible:"Видима",not_visible:"Відсутня або недоступна",incompatible:"Несумісна структура"};
      for(const item of report.tables||[]){
        list.appendChild(element("li","",item.table+" · "+(labels[item.state]||"Невідомо")+
          (item.missing_columns?.length?" · відсутні/невидимі колонки: "+item.missing_columns.join(", "):"")));
      }
      schemaResult.appendChild(list);
      schemaResult.appendChild(element("p","subtle","Вміст вимірювань не зіставлявся; запис до MySQL відсутній."));
    }catch(_){if(current(cycle))schemaResult.textContent="Не вдалося прочитати метадані архіву.";}
    finally{if(current(cycle))schemaButton.disabled=false;}
  });
  let generation=0;
  picker.addEventListener("change",async()=>{
    const token=++generation,file=picker.files?.[0];result.replaceChildren();
    if(!file||/\.(csv|xlsx)$/i.test(file.name))return;
    if(!/\.jsonl$/i.test(file.name)||file.size>20*1024*1024||file.size===0){
      result.appendChild(element("p","parallel-warning","Потрібен непорожній файл .jsonl до 20 МіБ."));return;
    }
    result.appendChild(element("p","subtle","Перевірка файлу…"));
    try{
      const bytes=await file.arrayBuffer();
      const digest=await window.crypto.subtle.digest("SHA-256",bytes);
      const hash=Array.from(new Uint8Array(digest),v=>v.toString(16).padStart(2,"0")).join("");
      const r=reviewJsonl(new TextDecoder("utf-8",{fatal:true}).decode(bytes));
      if(!current(cycle)||generation!==token)return;
      result.replaceChildren();
      const info=element("div","kv");
      for(const [name,value] of [["Файл",file.name],["Байтів",file.size],["Рядків",r.lines],["Коректних об’єктів",r.valid],["Некоректних рядків",r.invalid]]){
        const item=element("div","");add(item,element("strong","",String(value)),element("small","",name));info.appendChild(item);
      }
      result.appendChild(info);
      const hashText=element("p","subtle","SHA-256: "+hash);hashText.style.overflowWrap="anywhere";result.appendChild(hashText);
      result.appendChild(element("p",r.invalid||!r.valid?"parallel-warning":"subtle",r.invalid||!r.valid?"Синтаксична перевірка не пройдена.":"Локальну перевірку JSONL пройдено."));
      if(r.valid&&!r.invalid&&state.csrf){
        const upload=element("button","settings-save","Зберегти JSONL без імпорту");upload.type="button";result.appendChild(upload);
        const feedback=element("p","subtle","");result.appendChild(feedback);
        upload.addEventListener("click",async()=>{
          if(flowBusy||upload.disabled||generation!==token||!current(cycle))return;upload.disabled=true;setBusy(true);
          try{
            const response=await fetch("/api/v1/jsonl-intake",{method:"POST",credentials:"same-origin",headers:{"Content-Type":"application/x-ndjson","X-CSRF-Token":state.csrf,"X-File-SHA256":hash,"X-File-Name":encodeURIComponent(file.name)},body:file});
            if(!current(cycle)||generation!==token)return;
            const payload=await response.json().catch(()=>({}));
            if(!response.ok)throw Error(payload.error||"Приймання не виконано ("+response.status+")");
            feedback.textContent="Копію збережено в приватному сховищі.";await refreshHistory();
          }catch(error){if(current(cycle)&&generation===token){feedback.textContent=error.message;upload.disabled=false;}}
          finally{if(current(cycle)&&generation===token)setBusy(false);}
        });
      }
      if(r.errors.length){const list=element("ul","");for(const e of r.errors)list.appendChild(element("li","","Рядок "+e.line+": "+e.reason));result.appendChild(list);}
      if(r.fields.length){const technical=element("details","settings-instructions");technical.appendChild(element("summary","","Поля (до 30 найчастіших)"));const list=element("ul","");for(const f of r.fields)list.appendChild(element("li","",f.key.slice(0,200)+": "+f.count));technical.appendChild(list);result.appendChild(technical);}
    }catch(_){
      if(current(cycle)&&generation===token)result.replaceChildren(element("p","parallel-warning","Не вдалося перевірити файл: UTF-8, ліміт рядків або SHA-256."));
    }
  });
}

async function renderSettings(cycle) {
  section("Керування інверторами та опитуванням",
    "Налаштування зберігаються в MySQL · лише читання FC03/FC04");
  if(state.role==="admin"){
    const intake=panel("Імпорт даних","Архів RAKURS і таблиці Deye / Solarman.");
    const link=element("a","parallel-open-link","Відкрити імпорт даних");link.href="#/jsonl-review";
    intake.appendChild(link);main.appendChild(intake);
  }
  let cfg;
  try { cfg=await api("/config"); }
  catch(error) {
    if(current(cycle)) message("Налаштування недоступні",error.message,true);
    return;
  }
  if(!current(cycle)) return;
  if(!cfg.available) {
    main.appendChild(createEmpty("Модуль ще не встановлено",
      cfg.reason || "Потрібна контрольована міграція MySQL."));
    return;
  }
  let admin=state.role==="admin" && Boolean(state.csrf);
  if(!admin) message("Перегляд без редагування",
    "Змінювати інвертори та параметри опитування може лише адміністратор.",false);
  const box=panel("Автоматичне опитування",
    "Зупинка діє до наступного запиту Modbus; уже надісланий кадр може завершитися.");
  box.className+=" settings-panel";
  const status=element("p","settings-state","");
  const summary=element("p","subtle","");
  const details=element("p","subtle","");
  add(box,status,summary,details);
  const pollFields=element("div","settings-fields");
  const interval=settingsField(pollFields,"Інтервал повного фонового циклу, секунд (15–3600)",cfg.interval_seconds,"number");
  const target=settingsField(pollFields,"Разове опитування","", "select",
    [["","Обидва інвертори"],...(cfg.devices||[]).filter(d=>d.member_kind==="physical").map(d=>[String(d.id),d.display_name||d.device_key])]);
  box.appendChild(pollFields);
  box.appendChild(element("p","subtle","Повний цикл читає всі групи регістрів. Основні потужності та SOC опитує окремий швидкий цикл частіше, тому записи в архіві йдуть щільніше за цей інтервал."));
  const actions=element("div","settings-fields");
  const button=label=>{const b=element("button","settings-save",label);b.type="button";actions.appendChild(b);return b;};
  const startButton=button("Увімкнути автоопитування");startButton.classList.add("settings-save-primary");
  const stopButton=button("Зупинити опитування");stopButton.classList.add("settings-save-danger");
  const onceButton=button("Опитати зараз");
  const saveButton=button("Зберегти інтервал");
  const refreshButton=button("Оновити стан");
  const outcome=element("p","subtle","");
  outcome.setAttribute("aria-live","polite");
  const manualState=element("p","subtle","");
  add(box,actions,manualState,outcome);
  const blockedReason=element("p","subtle","");
  blockedReason.setAttribute("role","status");
  box.appendChild(blockedReason);
  let manual={},busy=false,refreshGeneration=0,manualError="",readGeneration=0;
  const ready=d=>d.member_kind==="physical"&&d.enabled&&d.member_verified&&d.transport_verified&&d.verified_connection;
  function paint(){
    status.textContent=cfg.worker_online?"Агент: онлайн":"Агент: офлайн";
    const eligible=(cfg.devices||[]).filter(ready);
    const selected=target.value;
    const desired=[["","Обидва інвертори"],...eligible.map(d=>[String(d.id),d.display_name||d.device_key])];
    if(Array.from(target.options||[]).map(o=>o.value).join("|")!==desired.map(o=>o[0]).join("|")){
      target.replaceChildren(...desired.map(([value,label])=>{const o=element("option","",label);o.value=value;return o;}));
      target.value=desired.some(o=>o[0]===selected)?selected:"";
    }
    summary.textContent="Автоматичне опитування: "+pollingState(cfg);
    details.textContent="Останнє успішне читання: "+(cfg.runtime?.last_success_utc?time(cfg.runtime.last_success_utc):"ще немає")+(cfg.runtime?.last_error?" · "+cfg.runtime.last_error:"");
    const pending=["queued","running"].includes(manual.job?.state);
    const labels={idle:"не запускалося",queued:"у черзі",running:"виконується",complete:"завершено",failed:"помилка",cancelled:"скасовано"};
    manualState.textContent=manual.available?("Разовий цикл: "+(labels[manual.job?.state]||"—")+(manual.job?.last_error?" · "+manual.job.last_error:"")):"Разове опитування недоступне: перевірте службову таблицю та агент.";
    const noAdmin=!admin?"Потрібні права адміністратора та чинний сеанс.":"";
    const startReason=noAdmin||(cfg.enabled?"Автоопитування вже увімкнено.":!cfg.worker_online?"Агент не передав актуальний сигнал готовності.":!eligible.length?"Немає доступних інверторів для читання.":"");
    const manualReason=noAdmin||(pending?"Разовий цикл уже виконується.":manualError||(!manual.available?"Ручний режим недоступний.":!manual.worker_online?"Агент ручного опитування офлайн.":(target.value?!eligible.some(d=>String(d.id)===target.value):eligible.length!==2)?"Обрані інвертори недоступні.":""));
    const stopReason=noAdmin||(!cfg.enabled&&!pending?"Опитування вже зупинено.":"");
    for(const [button,reason] of [[startButton,startReason],[stopButton,stopReason],[onceButton,manualReason],[saveButton,noAdmin||(pending?"Разовий цикл виконується.":"")],[refreshButton,""]]){
      button.disabled=busy||Boolean(reason);
      button.title=busy?"Виконується команда…":reason;
      button.setAttribute("aria-busy",busy?"true":"false");
    }
    blockedReason.textContent=(!cfg.enabled&&startReason?"Запуск: "+startReason+" ":"")+(manualReason&&!pending?"Разове опитування: "+manualReason:"");
    interval.disabled=!admin||busy;target.disabled=!admin||busy;
  }
  async function refresh(){
    const generation=++readGeneration;
    const [result,job]=await Promise.allSettled([api("/config"),api("/config/manual-poll")]);
    if(!current(cycle)||generation!==readGeneration)return;
    if(result.status!=="fulfilled")throw result.reason;
    cfg=result.value;
    if(job.status==="fulfilled"){manual=job.value;manualError="";}
    else{manual={};manualError=job.reason?.message||"Немає стану ручного опитування";}
    paint();
  }
  async function action(fn,label){
    if(busy||!current(cycle))return;
    busy=true;readGeneration++;paint();
    try{await fn();if(!current(cycle))return;outcome.textContent=label;await refresh();}
    catch(error){if(current(cycle))outcome.textContent=error.message;}
    finally{busy=false;if(current(cycle)){paint();track();}}
  }
  function track(){
    const generation=++refreshGeneration;
    const tick=async()=>{
      if(!current(cycle)||generation!==refreshGeneration)return;
      if(busy){setTimeout(tick,2000);return;}
      try{await refresh();}
      catch(error){if(current(cycle))outcome.textContent=error.message;}
      if(current(cycle)&&generation===refreshGeneration)setTimeout(tick,5000);
    };
    setTimeout(tick,5000);
  }
  function seconds(){
    const n=Number(interval.value);
    if(!Number.isInteger(n)||n<15||n>3600)throw new Error("Інтервал: 15–3600 секунд");
    return n;
  }
  startButton.onclick=()=>action(()=>api("/config/polling",{body:{enabled:true,interval_seconds:seconds()}}),"Автоматичне опитування дозволено.");
  // Stopping is a two-step action: the first click arms the button for five seconds.
  let stopArmed=null;const stopLabel=stopButton.textContent;
  const disarmStop=()=>{clearTimeout(stopArmed);stopArmed=null;stopButton.textContent=stopLabel;};
  stopButton.onclick=()=>{
    if(!stopArmed){stopButton.textContent="Підтвердити зупинку";stopArmed=setTimeout(disarmStop,5000);return;}
    disarmStop();
    return action(()=>api("/config/polling",{body:{enabled:false,interval_seconds:cfg.interval_seconds}}),"Зупинку запитано; поточний кадр може завершитися.");
  };
  saveButton.onclick=()=>action(()=>api("/config/polling",{body:{enabled:cfg.enabled,interval_seconds:seconds()}}),"Інтервал збережено.");
  onceButton.onclick=()=>action(()=>api("/config/manual-poll",{body:{device_id:target.value?Number(target.value):null}}),"Разовий цикл поставлено в чергу. Оновіть стан для перевірки результату.");
  refreshButton.onclick=()=>action(async()=>{await refresh();if(current(cycle))interval.value=String(cfg.interval_seconds);},"Стан оновлено.");
  target.addEventListener("change",paint);
  // Show the controls to viewers, but keep all write actions disabled.
  main.appendChild(box);
  main.appendChild(renderSharedRs485Guide(cfg));
  paint();
  await refresh().catch(error=>{if(current(cycle))outcome.textContent=error.message;});
  if(!current(cycle))return;
  track();
  section("Реєстр і параметри з'єднання",
    "IP шлюза, порт, Modbus ID і діапазон регістрів кожного інвертора");
  const makeCard=(d,adding=false)=>{
    const root=element("details","settings-panel settings-inverter-card panel");
    const summary=element("summary","settings-inverter-heading");
    add(summary,element("strong","",adding?"Додати інвертор":(d.display_name||d.device_key)),element("span","subtle",adding?"Нова конфігурація":d.verified_connection?"Канал налаштовано":"Канал не введено в експлуатацію"));
    root.appendChild(summary);
    const body=element("div","settings-inverter-body");root.appendChild(body);
    if(!adding) body.appendChild(element("p","subtle",
      "Внутрішній ключ: "+d.device_key+" · "+(d.slot_no?"Deye №"+d.slot_no:"окремий пристрій")));
    body.appendChild(element("p","settings-state",
      d.verified_connection ? "Канал налаштовано для опитування" :
      "Опитування недоступне до введення каналу в експлуатацію"));
    const fields=element("div","settings-fields");
    const inputs={};
    if(adding) {
      inputs.device_key=settingsField(fields,"Унікальний ключ (латиниця)",
        "inverter_new","text");
      inputs.slot_no=settingsField(fields,"Слот паралельної системи","", "select",
        [["","Не входить у пару"],["1","Deye №1"],["2","Deye №2"]]);
    }
    inputs.display_name=settingsField(fields,"Назва",d.display_name||"Новий інвертор");
    inputs.model=settingsField(fields,"Модель",d.model||"SUN-20K-SG05LP3-EU-SM2");
    inputs.serial_number=settingsField(fields,"Серійний номер",d.serial_number||"");
    inputs.transport=settingsField(fields,"Протокол",d.transport||"unconfigured","select",[
      ["unconfigured","Не налаштовано"],["modbus_tcp","Modbus TCP"],["rtu_tcp","Modbus RTU через TCP-шлюз"]]);
    inputs.gateway_ip=settingsField(fields,"IPv4 шлюзу (локальна або публічна)",d.gateway_ip||"");
    inputs.gateway_port=settingsField(fields,"TCP порт",d.gateway_port||"", "number");
    inputs.slave_id=settingsField(fields,"Modbus Unit ID / Modbus SN (1–247)",d.slave_id||"", "number");
    inputs.function_code=settingsField(fields,"Функція читання",d.function_code||3,"select",
      [[3,"FC03 Holding Registers"],[4,"FC04 Input Registers"]]);
    inputs.register_address=settingsField(fields,"Початкова адреса регістрів",
      d.register_address??0,"number");
    inputs.register_count=settingsField(fields,"Регістрів базового читання (1–8)",
      d.register_count||1,"number");
    inputs.timeout_ms=settingsField(fields,"Таймаут, мс",
      d.timeout_ms||1500,"number");
    inputs.enabled=settingsField(fields,"Дозволити опитування цього інвертора",
      d.enabled||false,"checkbox");
    body.appendChild(fields);
    body.appendChild(element("p","subtle","Дозвіл на опитування цього інвертора. Стан агента та останній цикл — вище."));
    body.appendChild(element("p","subtle",
      "Спільний TRB145: однакові IP, TCP-порт і транспорт, різні Modbus Unit ID. "+
      "Зміна параметрів вимагає повторної фізичної перевірки."));
    if(admin) {
      const button=element("button","settings-save",
        adding?"Створити інвертор":"Зберегти інвертор");
      button.type="button";
      const outcome=element("p","subtle","");
      button.addEventListener("click",async()=>{
        const payload={};
        for(const [key,item] of Object.entries(inputs)) {
          if(key==="slot_no") payload.slot_no=item.value===""?null:Number(item.value);
          else if(key==="enabled") payload[key]=Boolean(item.checked);
          else if(["gateway_port","slave_id"].includes(key))
            payload[key]=item.value===""?null:Number(item.value);
          else if(["function_code","register_address","register_count","timeout_ms"].includes(key))
            payload[key]=Number(item.value);
          else payload[key]=item.value;
        }
        button.disabled=true;
        try {
          await api(adding?"/config/inverters":"/config/inverters/"+d.id,{body:payload});
          outcome.textContent="Збережено. Нове підключення потребує окремого підтвердження.";
        } catch(error) {outcome.textContent=error.message;}
        finally {button.disabled=false;}
      });
      body.appendChild(button);body.appendChild(outcome);
    }else {
      for(const input of Object.values(inputs)) input.disabled=true;
    }
    return root;
  };
  for(const device of cfg.devices||[]) main.appendChild(makeCard(device));
  if(admin) main.appendChild(makeCard({},true));
  main.appendChild(element("p","subtle",
    "Налаштування не змінюють інвертор. Фізичне опитування можливе лише після "+
    "підтвердження порту, Modbus ID, окремого агента та дозволеного шлюза."));
}

function renderCaptureReview(health,cycle) {
  const root=panel("Інженерне приймання Modbus",
    "Перевірка збережених групових кадрів першого приймання (41 параметр) · лише читання · чинний каталог нижче");
  root.className+=" settings-panel capture-review";
  const catalog=element("p","subtle modbus-catalog-summary","Чинний каталог Modbus: завантаження…");
  root.appendChild(catalog);
  api("/modbus-fields?summary=1").then(result=>{
    if(!current(cycle))return;
    const c=result.catalog;
    catalog.textContent=Number.isInteger(c?.field_count)&&Number.isInteger(c?.unique_field_addresses)?"Чинний каталог: параметри "+c.field_count+" · адреси "+c.unique_field_addresses+" (не кількість зчитаних адрес).":"Чинний каталог: кількість недоступна.";
  }).catch(()=>{if(current(cycle))catalog.textContent="Чинний каталог: кількість недоступна.";});
  root.appendChild(element("p","subtle","Перевірка декодування сирих кадрів Modbus; 41 параметр — історичний профіль V64."));
  const devices=(health?.devices||[]).filter(d=>d.member_verified&&d.transport_verified);
  if(!devices.length){
    root.appendChild(createEmpty("Немає доступних циклів",
      health?"Після першого групового читання тут з’являться кадри Modbus.":"API стану Modbus недоступний."));
    return root;
  }
  const controls=element("div","settings-fields");
  const select=settingsField(controls,"Інвертор для приймання",devices[0].device_key,"select",
    devices.map(d=>[d.device_key,deviceLabel(d)]));
  const currentDevice=()=>devices.find(d=>d.device_key===select.value);
  const uid=settingsField(controls,"Ідентифікатор циклу Modbus",
    currentDevice()?.raw_capture?.cycle_id||"","text");
  uid.maxLength=37;
  const read=element("button","settings-save","Перевірити архівний цикл");
  read.type="button";
  const outcome=element("div","capture-review-result");
  outcome.setAttribute("aria-live","polite");
  let generation=0;
  function reset(){
    generation++;
    read.disabled=false;
    outcome.replaceChildren();
  }
  select.addEventListener("change",()=>{
    uid.value=currentDevice()?.raw_capture?.cycle_id||"";
    reset();
  });
  uid.addEventListener("input",reset);
  add(root,controls,read,outcome);
  read.addEventListener("click",async()=>{
    const device=currentDevice(),id=uid.value.trim();
    if(!device||!/^v64g_[0-9a-f]{32}$/.test(id)){
      outcome.replaceChildren(element("p","parallel-warning","Вкажіть точний ідентифікатор збереженого циклу v64g_."));
      return;
    }
    const token=++generation;
    read.disabled=true;
    outcome.replaceChildren(element("p","subtle","Перевіряємо збережені кадри та SHA-256…"));
    try{
      const data=await api("/parallel/candidate-review?"+new URLSearchParams({device:device.device_key,cycle_id:id}));
      if(!current(cycle)||token!==generation)return;
      if(data.capture_state==="not_found"){
        outcome.replaceChildren(createEmpty("Цикл не знайдено","Для цього інвертора немає відповідного архівного циклу."));
        return;
      }
      if(data.device_key!==device.device_key||data.cycle_id!==id||
         data.profile_verified!==false||data.live_ingest_allowed!==false||
         data.database_writes!==0||!Array.isArray(data.fields)||data.fields.length!==41)
        throw new Error("Невідповідний пакет доказів");
      const labels={candidate:"Кандидат",missing:"Немає даних",conflicting:"Суперечність",incomplete_frame:"Неповний кадр",sentinel:"Службове значення",out_of_range:"Поза діапазоном"};
      outcome.replaceChildren();
      outcome.appendChild(element("p","settings-state","Групи: "+data.received_groups+" / "+data.expected_groups+
        " · Кандидати: "+data.candidate_count+" / "+data.fields.length));
      outcome.appendChild(element("p","parallel-warning","Інженерне декодування кадру · без запису вимірювань."));
      const filterBar=element("div","settings-fields");
      const filter=settingsField(filterBar,"Статус параметрів","all","select",[
        ["all","Усі параметри"],["candidate","Кандидати"],["other","Потребують перевірки"]]);
      outcome.appendChild(filterBar);
      const wrap=element("div","table-wrap"), table=element("table","data-table");
      const head=element("thead",""),tr=element("tr","");
      for(const label of ["Параметр","Регістри","Значення","Статус","Доказ"])tr.appendChild(element("th","",label));
      head.appendChild(tr);
      const body=element("tbody","");
      function fill(){
        body.replaceChildren();
        for(const row of data.fields){
          if(filter.value==="candidate"&&row.state!=="candidate"||filter.value==="other"&&row.state==="candidate")continue;
          const line=element("tr","");
          const evidence=element("details","capture-review-evidence");
          evidence.appendChild(element("summary","",row.source_payload_sha256?"SHA-256":"Немає кадру"));
          for(const [label,value] of [["Слова",row.raw_words?.join(", ")],["Масштаб",row.scale],
            ["Зміщення",row.offset],["Час",row.captured_at_utc?time(row.captured_at_utc):null],
            ["UID",row.source_poll_uid],["SHA-256",row.source_payload_sha256]])
            evidence.appendChild(element("p","subtle",label+": "+(value??"—")));
          add(line,element("td","",row.field_key),
            element("td","",(row.addresses||[]).join(", ")),
            element("td","",row.state==="candidate"&&row.value_decimal!=null?String(row.value_decimal)+" "+(row.unit||""):"—"),
            element("td","",labels[row.state]||"Невідомий статус"));
          const td=element("td","");td.appendChild(evidence);line.appendChild(td);body.appendChild(line);
        }
      }
      filter.addEventListener("change",fill);
      fill();add(table,head,body);wrap.appendChild(table);outcome.appendChild(wrap);
    }catch(error){
      if(current(cycle)&&token===generation)
        outcome.replaceChildren(createEmpty("Перевірка не виконана","Цикл відхилено або API недоступний. Значення не підставляються."));
    }finally{
      if(current(cycle)&&token===generation)read.disabled=false;
    }
  });
  return root;
}

async function renderSystem(cycle) {
  addStatusMessage();
  section("Конфігурація системи", "Показники та пристрої MySQL");
  const responses=await Promise.allSettled([api("/config"),fetchInitialStatus(),api("/parallel/health")]);
  if(!current(cycle))return;
  const polling=responses[0].status==="fulfilled"?responses[0].value:null;
  const status=responses[1].status==="fulfilled"?responses[1].value:null;
  const health=responses[2].status==="fulfilled"?responses[2].value:null;
  const diagnostic=element("section","product-analytics product-health");diagnostic.appendChild(element("h2","","Оперативний стан"));
  const healthGrid=element("div","product-comparison-grid system-service-grid");
  const collector=status?.collector;
  for(const [label,value,note] of [["MySQL",status?"Доступна":"Недоступна","Стан API"],["Modbus-агент",polling?.worker_online===true?"Працює":polling?.worker_online===false?"Офлайн":"Невідомо",collector?.worker_heartbeat_utc?time(collector.worker_heartbeat_utc):"Немає heartbeat"],["Опитування",pollingState(polling),collector?.last_success_utc?time(collector.last_success_utc):"Немає успішного читання"],["Декодування",status?.telemetry_observation?.decoder_ready===true?"Свіжі підтверджені записи обох Deye":status?.telemetry_observation?.devices?.some(d=>d.decoded_fresh)?"Частково":"Не підтверджено свіжими записами","Контрольний сигнал PV; не стан процесу"]]){const card=element("article","product-phase-card");add(card,element("small","",label),element("strong","",value),element("p","subtle",note));healthGrid.appendChild(card);}
  const telemetry=element("article","product-phase-card");
  add(telemetry,element("small","","Телеметрія в реальному часі"),element("strong","",status?.live_telemetry_ready===true?"Контроль PV обох Deye":status?.telemetry_observation?.state==="partial"?"Частково":status?.telemetry_observation?.state==="raw_only"?"Кадри є, декодування застаріло":status?.telemetry_observation?"Немає підтвердження свіжості":"Очікування вимірювань"),element("p","subtle","Контроль свіжості кадрів і PV; не підтверджує всіх параметрів."));
  healthGrid.appendChild(telemetry);
  diagnostic.appendChild(healthGrid);
  const observations=status?.telemetry_observation;
  for(const d of observations?.devices||[]){const card=element("article","product-phase-card");const labels={fresh:"Свіжий кадр і PV",raw_only:"Кадри є, свіжого PV немає",decoded_only:"Свіжий PV, кадр не підтверджено",stale:"Застарілі записи",invalid_time:"Некоректний час",no_data:"Немає підтверджених записів за 10 хв"};add(card,element("small","","Deye №"+d.slot_no+" · контроль телеметрії"),element("strong","",labels[d.state]||"Невідомо"),element("p","subtle","Кадр: "+(d.last_raw_utc?time(d.last_raw_utc):"—")+" · PV: "+(d.last_decoded_utc?time(d.last_decoded_utc):"—")+" · поріг 120 с"));healthGrid.appendChild(card);}
  diagnostic.appendChild(element("h3","system-device-heading","Фізичні джерела Modbus"));
  const deviceGrid=element("div","product-comparison-grid system-device-grid");
  for(const d of health?.devices||[]){
    const card=element("article","product-phase-card");
    const physical=d.physical_read;
    if(physical?.last_poll){
      const poll=physical.last_poll;
      const labels={archived_read_success:"Архівне читання успішне",archived_read_failed:"Архівне читання неуспішне",archive_unverified:"Немає fingerprint запису"};
      const freshness={recent:"Свіжий запис",delayed:"Запис із затримкою",stale:"Застарілий запис",invalid_time:"Некоректний час",no_data:"Час невідомий"};
      add(card,element("small","",deviceLabel(d)),
        element("strong","",labels[physical.state]||"Стан невідомий"),
        element("p","subtle","Час архівного запису: "+(poll.observed_at_utc?time(poll.observed_at_utc):"—")),
        element("p","subtle","Джерело: "+(poll.ingest_source||"—")+" · Poll ID: "+(poll.poll_id??"—")),
        element("p","subtle","Відповіді: "+(poll.response_count??"—")+" · Винятки Modbus: "+(poll.exception_count??"—")+" · Запити: "+(poll.request_count??"—")),
        element("p","subtle",(freshness[physical.freshness_state]||"Стан часу невідомий")+(physical.age_seconds!=null?" · "+physical.age_seconds+" с":"")+" · не доказ поточної доступності"));
      deviceGrid.appendChild(card);
      continue;
    }
    const raw=d.raw_capture;
    const labels={not_observed:"Очікування читання",probe_success:"Історична проба успішна",probe_unsuccessful:"Історична проба неуспішна",cycle_complete:"Груповий цикл завершено",cycle_partial:"Груповий цикл неповний",invalid_cycle:"Некоректний цикл"};
    const title=raw&&raw.state!=="not_observed"?labels[raw.state]||"Стан невідомий":labels.not_observed;
    add(card,element("small","",deviceLabel(d)),element("strong","",title),element("p","subtle",d.last_poll?.observed_at_utc?"Час архівного запису: "+time(d.last_poll.observed_at_utc):"Час відсутній"));
    if(d.last_poll?.ingest_source==="rakurs_poll_worker"&&raw&&raw.state!=="not_observed"){
      const poll=d.last_poll;
      card.appendChild(element("p","subtle","Відповіді: "+(poll.response_count??"—")+" · Винятки Modbus: "+(poll.exception_count??"—")+" · Запити: "+(poll.request_count??"—")));
      if(d.age_seconds!=null&&d.freshness_state!=="invalid_time")card.appendChild(element("p","subtle","Вік останнього запису: "+d.age_seconds+" с · не доказ поточної доступності"));
      if(poll.finished_at_utc)card.appendChild(element("p","subtle","Завершення циклу: "+time(poll.finished_at_utc)));
    }
    if(raw?.expected_groups!=null)card.appendChild(element("p","subtle","Успішні групи: "+raw.successful_groups+" / "+raw.expected_groups));
    if(raw&&raw.state!=="not_observed")card.appendChild(element("p","subtle","Сирі Modbus-кадри"));
    deviceGrid.appendChild(card);
  }
  if(!health?.devices?.length)deviceGrid.appendChild(createEmpty(health?"Немає відомостей про пристрої":"API стану обладнання недоступний","Немає доступних показників."));
  diagnostic.appendChild(deviceGrid);main.appendChild(diagnostic);
  main.appendChild(renderCaptureReview(health,cycle));
  const pane = panel("Єдина MySQL");
  const info = element("div", "kv");
  [
    ["Сервер", status ? "Підключено" : "Недоступний"],
    ["База", "rakurs"],
    ["Джерело", "MySQL"],
    ["Пристрої у базі", status ? status.registered_devices : "—"],
    ["Показники у базі (сигнали, не поля каталогу)", status ? (status.stored_signal_count ?? status.displayed_signals ?? "—") : "—"],
    ["Архів вимірювань", status?.has_stored_samples ? "Є записи" : status ? "Порожній" : "Недоступний"],
    ["Автоматичне опитування", pollingState(polling)]
  ].forEach(pair => {
    const item = element("div", "");
    add(item, element("strong", "", pair[1]), element("small", "", pair[0]));
    info.appendChild(item);
  });
  pane.appendChild(info);
  main.appendChild(pane);
  const spacer = element("div", "");
  main.appendChild(spacer);
  await renderTable("/devices", "Реєстр пристроїв", ["Ключ", "Тип", "Модель", "Зареєстровано"],
    ["device_key", "kind", "model", "commissioned_at_utc"], cycle);
}
    return Object.freeze({renderSystem,renderSettings,renderJsonlReview});
  }
  root.RakursSystemRoutes=Object.freeze({create,reviewJsonl,importJobProgress,archiveReplayCandidate,conditionalReceipt,importJobLabel});
})(window);

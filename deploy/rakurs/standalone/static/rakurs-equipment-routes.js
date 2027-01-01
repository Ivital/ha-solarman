"use strict";
/* Equipment analytics and metric catalogs, loaded only on their routes. */
(function(root){
  // Field-backed reports are not necessarily registered history signals.
  const projectedMetrics={
    battery_voltage:["battery","Напруга АКБ","В"],
    battery_temperature:["battery","Температура АКБ","°C"],
    bms_charge_voltage:["bms","Напруга заряджання BMS","В"],
    bms_charge_current:["bms","Ліміт струму заряджання BMS","А"],
    bms_discharge_current:["bms","Ліміт струму розряджання BMS","А"],
    bms_soc:["bms","SOC BMS","%"],
    bms_voltage:["bms","Напруга BMS","В"],
    bms_current:["bms","Струм BMS (останній прийнятий звіт)","А"],
    bms_max_charge_current:["bms","Ліміт BMS: максимальний струм заряджання","А"],
    bms_max_discharge_current:["bms","Ліміт BMS: максимальний струм розряджання","А"],
    bms_temperature:["bms","Температура BMS","°C"],
    grid_status:["grid","Стан Grid · біт звіту",""],
    grid_power_factor:["grid","Коефіцієнт потужності (cos φ) · локальний звіт","%"],
    generator_power:["generator","Потужність генератора","кВт"],
    ...Object.fromEntries([1,2,3].flatMap(n=>[["generator_l"+n+"_voltage",["generator","Напруга генератора L"+n,"В"]],["generator_l"+n+"_power",["generator","Потужність генератора L"+n,"кВт"]]])),
    generator_status:["generator","Біт стану генератора","біт"],
    generator_energy_today:["generator","Енергія генератора за добу","кВт·год"],
    generator_energy_total:["generator","Загальна енергія генератора","кВт·год"],
    generator_total_hours:["generator","Загальне напрацювання генератора","год"],
    generator_day_hours:["generator","Добове напрацювання генератора","год"]
  };
  // These are archival device reports, not control state or inferred telemetry.
  const INVERTER_DIAGNOSTICS=Object.freeze({
    inverter_type:["p3_0001","text",[0]],inverter_address:["p3_0002","address",[1]],
    inverter_protocol:["p3_0003","hex",[2]],inverter_serial:["p3_0004","serial",[3,4,5,6,7]],
    inverter_control_fw:["p3_0008","hex",[11,14,15]],inverter_comm_fw:["p3_0009","hex",[16,17,18]],
    inverter_power_rated:["p3_0010","power",[20,21]],inverter_mppts:["p3_0011","count",[22]],
    inverter_phases:["p3_0012","count",[22]],inverter_status:["p3_0146","state",[500]],
    inverter_relay:["p3_0148","mask",[552]],inverter_alarm:["p3_0151","mask",[553,554]],
    inverter_fault:["p3_0152","mask",[555,556,557,558]]
  });
  // Device Alarm spans registers 553-554, Device Fault 555-558. The register shown for a bit follows the commissioned
  // decoder rule (Alarm word order [1,0]: 553 = bits 0-15, 554 = bits 16-31; Fault word order [3,2,1,0]: 555 = bits 0-15
  // ... 558 = bits 48-63), so the explanation always agrees with how the mask was decoded. The bit labels follow the P3
  // community decoder and need model-specific verification before being treated as authoritative.
  // Mask bit n = decoder bit (R553 holds bits 0-15, R554 bits 16-31). Names come from the Deye three-phase
  // Modbus protocol: warning word 1 (R553) bit 1 fan, bit 2 grid phase; word 2 (R554) bit 14 lithium battery
  // lost, bit 15 parallel communication quality. Confirmed on the site: the only recorded alarm (2026-12-08)
  // had raw registers [0,0x8000], i.e. R554 bit 15, with device state 3 (alarm).
  const INVERTER_WARNING_BITS=Object.freeze({
    1:{label:"Попередження вентилятора"},
    2:{label:"Неправильне чергування фаз"},
    30:{label:"Втрачено зв’язок із літієвою АКБ (BMS)"},
    31:{label:"Якість зв’язку між паралельними інверторами"}
  });
  const alarmRegister=bit=>553+Math.floor(bit/16),faultRegister=bit=>555+Math.floor(bit/16);
  // F-code descriptions and operator actions supplied from the inverter manual.
  const INVERTER_FAULT_CODES=Object.freeze({
    F01:["Зворотна полярність входу DC","Перевірити полярність входу сонячних панелей; якщо помилка лишається — звернутися до сервісу."],
    F07:["Помилка запуску DC","Перевірити формування напруги шини від PV/АКБ; перезапустити інвертор, за потреби звернутися до сервісу."],
    F13:["Зміна режиму роботи","Може виникнути під час зміни типу/частоти мережі або режиму без АКБ; зазвичай зникає автоматично. Якщо лишається — вимкнути AC/DC на хвилину та повторно ввімкнути."],
    F15:["Програмне перевантаження струму AC","Перевірити, чи резервне та загальне навантаження в допустимих межах; перезапустити."],
    F16:["Струм витоку AC","Перевірити заземлення PV; перезапустити систему 2–3 рази."],
    F18:["Апаратне перевантаження струму AC","Перевірити потужність резервного та загального навантаження; перезапустити."],
    F20:["Апаратне перевантаження струму DC","Перевірити з’єднання PV та АКБ; в автономному режимі зменшити навантаження; вимкнути AC/DC на хвилину й увімкнути знову."],
    F21:["Надструм шини високої напруги","Перевірити струм PV і налаштування струму АКБ; перезапустити 2–3 рази."],
    F22:["Аварійна зупинка","Інвертор вимкнений дистанційною системою керування."],
    F23:["Короткочасний надструм витоку (GFCI)","Перевірити заземлення PV; перезапустити систему 2–3 рази."],
    F24:["Низький опір ізоляції DC","Перевірити підключення PV та з’єднання PE інвертора із шиною заземлення."],
    F26:["Розбалансування шини DC","Перевірити фазний дисбаланс навантаження та можливий витік DC; зачекати або перезапустити 2–3 рази."],
    F29:["Помилка паралельної шини CAN","Перевірити кабелі паралельного зв’язку й адреси інверторів; під час запуску помилка може зникнути після переходу всіх пристроїв у ON."],
    F34:["Перевантаження струму AC","Перевірити резервне навантаження та його допустиму потужність."],
    F41:["Зупинка паралельної системи","Перевірити стан усіх інверторів; вимкнений інвертор у ланцюзі може спричинити F41 на інших."],
    F42:["Низька напруга мережі AC","Перевірити напругу мережі та надійність підключення AC."],
    F46:["Помилка резервної АКБ","Перевірити напругу, SOC і параметри кожної АКБ; параметри батарей мають збігатися."],
    F47:["Завелика частота мережі AC","Перевірити частоту мережі та підключення AC."],
    F48:["Замала частота мережі AC","Перевірити частоту мережі та підключення AC."],
    F55:["Завелика напруга шини DC","Перевірити напругу АКБ і вхідну напругу PV."],
    F56:["Замала напруга шини DC","Перевірити напругу АКБ і вхідну напругу PV."],
    F58:["Помилка зв’язку з BMS","Перевірити зв’язок інвертора з BMS і параметр BMS_Err-Stop згідно з керівництвом."],
    F62:["Зупинка через DRM S0","Перевірити, чи активована функція DRM."],
    F63:["Дуговий пробій","Перевірити кабелі PV, усунути причину дуги та скинути помилку."],
    F64:["Перегрів радіатора","Перевірити температуру довкілля; за керівництвом вимкнути інвертор на 10 хвилин і перезапустити."]
  });
  function inverterDiagnosticMessages(key,record){
    if(!["inverter_alarm","inverter_fault"].includes(key)||!/^0x[0-9A-F]+$/.test(record?.raw_value||""))return null;
    let mask;try{mask=BigInt(record.raw_value);}catch{return null;}
    if(key==="inverter_alarm"){
      const bits=Array.from({length:32},(_,i)=>i).filter(i=>(mask&(1n<<BigInt(i)))!==0n);
      if(!bits.length)return [{title:"Активних попереджень немає."}];
      return bits.map(bit=>{const item=INVERTER_WARNING_BITS[bit],register=alarmRegister(bit),localBit=bit%16;
        return item?{title:item.label,detail:"Регістр "+register+" · біт "+localBit+" · за протоколом Deye для трифазних гібридів."}:
          {title:"Невідомий прапорець",detail:"Регістр "+register+" · біт "+localBit+" · назву не підтверджено."};});
    }
    const bits=Array.from({length:64},(_,i)=>i).filter(i=>(mask&(1n<<BigInt(i)))!==0n);
    if(!bits.length)return [{title:"Активних помилок немає."}];
    return bits.map(bit=>{const code="F"+String(bit+1).padStart(2,"0"),item=INVERTER_FAULT_CODES[code],
        register=faultRegister(bit),localBit=bit%16,where="Регістр "+register+" · біт "+localBit+" маски 555–558.";
      return item?{title:code+" · "+item[0],detail:item[1]+" "+where}:
        {title:code+" · код не описаний у довіднику",detail:where+" Опис і рішення ще не внесені."};});
  }
  const INVERTER_LOSSES=new Set(["power_losses","total_losses_today","total_losses"]);
  const DIAGNOSTIC_STATES={fresh:"Актуальний архівний запис",archived:"Застарілий архівний запис",missing:"Немає запису",
    unverified:"Непідтверджений запис",ambiguous:"Неоднозначний запис",binding_mismatch:"Невідповідна прив’язка",
    invalid_timestamp:"Некоректний час",invalid_value:"Некоректне значення",not_checked:"Архів не перевірено"};
  function diagnosticEnvelope(data,scope,slot){
    return data?.method==="device-diagnostics-archive-v1"&&data.data_source==="mysql"&&data.scope===scope&&
      data.slot===slot&&data.device_key==="deye_inverter_"+slot&&data.atomic_snapshot===false&&
      data.firmware_semantics_verified===false&&data.physical_state_verified===false&&data.control_commands===false;
  }
  function diagnosticField(r,key,scope){
    const age=r?.age_seconds,limit=r?.age_limit_seconds;
    let valid=r?.key===key&&r.fc===3&&Array.isArray(r.addresses)&&r.addresses.length>0&&r.addresses.every(a=>Number.isInteger(a)&&a>=0&&a<=65535)&&
      Number.isInteger(age)&&age>=0&&limit===(scope==="bms"?600:key<"p3_0100"?300:120)&&
      ((r.state==="fresh"&&age<=limit)||(r.state==="archived"&&age>limit))&&
      typeof r.value==="string"&&r.value.length>0&&r.value.length<=128&&Number.isInteger(r.frame_id)&&r.frame_id>0&&
      Number.isInteger(r.poll_id)&&r.poll_id>0&&/^[0-9a-f]{64}$/.test(r.mapping_revision)&&Number.isFinite(Date.parse(r.observed_at_utc));
    if(valid&&r.kind==="mask"){
      valid=/^0x[0-9A-F]+$/.test(r.value)&&r.value.length===2+4*r.addresses.length&&Array.isArray(r.active_bits);
      if(valid){const n=BigInt(r.value),bits=Array.from({length:16*r.addresses.length},(_,i)=>i).filter(i=>(n&(1n<<BigInt(i)))!==0n);
        valid=bits.length===r.active_bits.length&&bits.every((b,i)=>b===r.active_bits[i]);}
    }
    return !!valid;
  }
  function inverterDiagnosticCatalog(data,slot){
    const values={},states={};
    const ok=diagnosticEnvelope(data,"inverter",slot);
    for(const [signal,[key,kind,addresses]] of Object.entries(INVERTER_DIAGNOSTICS)){
      const r=ok?data.fields?.[key]:null;
      states[signal]=ok?(r&&Object.hasOwn(DIAGNOSTIC_STATES,r.state)?r.state:"missing"):"not_checked";
      if(!diagnosticField(r,key,"inverter")||r.kind!==kind||r.unit!==(kind==="power"?"W":null)||
         r.addresses.length!==addresses.length||!addresses.every((a,i)=>a===r.addresses[i])){
        if(states[signal]==="fresh"||states[signal]==="archived")states[signal]="unverified";
        continue;
      }
      let numeric=null,raw=r.value,unit="";
      if(kind==="power"||kind==="count"){
        const n=Number(raw);
        if(!/^[0-9]+(?:\.[0-9]+)?$/.test(raw)||!Number.isFinite(n)||
           (kind==="power"?(n<=0||n>40000):(!Number.isInteger(n)||n<0||n>99))){
          states[signal]="invalid_value";continue;
        }
        numeric=kind==="power"?n/1000:n;unit=kind==="power"?"кВт":"";raw=null;
      }else if(kind==="hex"&&!new RegExp("^0x[0-9A-F]{"+4*addresses.length+"}$").test(raw)){
        states[signal]="invalid_value";continue;
      }else if(kind==="state"||kind==="address"){
        const n=Number(raw);
        if(!/^[0-9]+$/.test(raw)||!Number.isInteger(n)||(kind==="state"?(n>65535):(n<1||n>247))){
          states[signal]="invalid_value";continue;
        }
        raw=kind==="state"?"Код "+raw:"Регістр 1: "+raw;
        if(kind==="address"&&Number.isInteger(data.transport_unit_id)&&data.transport_unit_id>=1&&data.transport_unit_id<=247)
          raw+=" · Unit ID "+data.transport_unit_id;
      }
      values[signal]={signal_key:signal,value_decimal:numeric,raw_value:raw,unit,quality:"good",
        observed_at_utc:r.observed_at_utc,metadata_report:true,report_only:true,diagnostic_report:true,
        diagnostic_state:r.state,diagnostic_age_limit:r.age_limit_seconds,source_slot:slot,source_field:key,
        frame_id:r.frame_id,poll_id:r.poll_id,mapping_revision:r.mapping_revision,
        physical_state_verified:false,firmware_semantics_verified:false};
    }
    return {values,states};
  }
  const CURRENT_GRID_REPORTS=new Set(["grid_status","grid_power_factor"]);
  const GEN_COUNTERS=new Set(["generator_energy_today","generator_energy_total","generator_total_hours","generator_day_hours"]);
  // Office load is the sum of both inverters' Load Consumption. Its energy counters are the sum of both
  // inverters' own counters, except the daily figure: Deye's own daily register is cleared by the inverter
  // during the day (slave Deye No.2, since 2026-12-23), so the day is the total now minus the total at Kyiv
  // midnight. A missing, stale or differently dated slot gives no value, never one slot alone.
  const LOAD_COUNTERS=new Set(["load_energy_today","load_energy_total"]);
  async function readLoadCounters(devices){
    const kyivDay=t=>new Intl.DateTimeFormat("en-CA",{timeZone:"Europe/Kyiv",year:"numeric",month:"2-digit",day:"2-digit"}).format(new Date(t));
    const bySlot=new Map((devices||[]).map(d=>[Number(d.slot_no),d]));
    const units=["кВт·год","кВт⋅год","kWh"];
    const readSlot=async slot=>{
      const d=bySlot.get(slot);
      if(!d?.device_key||d.telemetry_error)return null;
      try{return (await api("/latest?keys="+[...LOAD_COUNTERS].join(",")+"&device="+encodeURIComponent(d.device_key))).values||{};}catch(_error){return null;}
    };
    const [first,second]=await Promise.all([readSlot(1),readSlot(2)]);
    const get=(values,key)=>{
      const r=values?.[key],v=Number(r?.value_decimal);
      return r?.register_verified===true&&r.ingest_source==="rakurs_verified_decoder"&&r.quality==="good"&&r.value_decimal!=null&&
        r.value_decimal!==""&&typeof r.value_decimal!=="boolean"&&Number.isFinite(v)&&v>=0&&units.includes(r.unit)&&Number.isFinite(Date.parse(r.observed_at_utc))?r:null;
    };
    // Energy since Kyiv midnight of this slot's own sample, from its cumulative total.
    const dayOf=values=>{
      const t=get(values,"load_energy_total"),s=t?.day_start,base=Number(s?.value),now=Number(t?.value_decimal);
      if(!t||!s||s.value==null||s.value===""||!Number.isFinite(base)||base<0||s.kyiv_day!==kyivDay(t.observed_at_utc))return null;
      const day=now-base;
      return Number.isFinite(day)&&day>=0?{...t,signal_key:"load_energy_today",value_decimal:Math.round(day*1000)/1000,day_start:s}:null;
    };
    const out={};
    for(const key of LOAD_COUNTERS){
      const today=key==="load_energy_today";
      const a=today?dayOf(first):get(first,key),b=today?dayOf(second):get(second,key);
      if(!a||!b||Math.abs(Date.parse(a.observed_at_utc)-Date.parse(b.observed_at_utc))>120000)continue;
      if(today&&kyivDay(a.observed_at_utc)!==kyivDay(b.observed_at_utc))continue;
      out[key]={...a,value_decimal:Number(a.value_decimal)+Number(b.value_decimal),observed_at_utc:null,gen_counter_sum:true,
        ...(today?{day_delta_from_total:true,day_start_sample_times_utc:[a.day_start.after_at_utc,b.day_start.after_at_utc]}:{}),
        sample_times_utc:[a.observed_at_utc,b.observed_at_utc]};
    }
    return out;
  }
  function generatorCatalog(devices,now=Date.now()){
    const out={},bySlot=new Map((devices||[]).map(d=>[Number(d.slot_no),d]));
    const day=t=>new Intl.DateTimeFormat("en-CA",{timeZone:"Europe/Kyiv",year:"numeric",month:"2-digit",day:"2-digit"}).format(new Date(t));
    for(const [key,[group,,unit]] of Object.entries(projectedMetrics)){
      if(group!=="generator")continue;
      const get=slot=>{
        const d=bySlot.get(slot),r=d?.values?.[key],v=Number(r?.value_decimal),stamp=Date.parse(r?.observed_at_utc);
        const units=unit==="кВт"?["кВт","kW"]:unit==="В"?["В","V"]:unit==="год"?["год","h"]:unit==="кВт·год"?["кВт·год","кВт⋅год","kWh"]:[unit];
        return !d?.telemetry_error&&r?.register_verified===true&&r.ingest_source==="rakurs_verified_decoder"&&r.quality==="good"&&r.value_decimal!=null&&r.value_decimal!==""&&typeof r.value_decimal!=="boolean"&&Number.isFinite(v)&&units.includes(r.unit)&&stamp<=now+1000&&now-stamp<=120000&&(unit==="кВт"||v>=0)&&(key!=="generator_status"||v===0||v===1)?{...r,unit,value_decimal:v}:null;
      };
      const a=get(1);
      if(!a)continue;
      if(!GEN_COUNTERS.has(key)){out[key]=a;continue;}
      const b=get(2);
      if(!b||Math.abs(Date.parse(a.observed_at_utc)-Date.parse(b.observed_at_utc))>120000||(["generator_energy_today","generator_day_hours"].includes(key)&&day(a.observed_at_utc)!==day(b.observed_at_utc)))continue;
      out[key]={...a,value_decimal:a.value_decimal+b.value_decimal,observed_at_utc:null,gen_counter_sum:true,sample_times_utc:[a.observed_at_utc,b.observed_at_utc]};
    }
    return out;
  }
  function mergeProjectedReports(values,source,groups,slot){
    for(const [key,[group,,unit]] of Object.entries(projectedMetrics)){
      if(!groups.includes(group))continue;
      const row=source?.[key];
      if(key.startsWith("bms_")&&(slot!==1||row?.source_slot!==1||row?.source_scope!=="shared_bms"))continue;
      if(row?.register_verified===true&&row.ingest_source==="rakurs_verified_decoder"&&row.quality==="good"&&
         row.unit===unit&&row.value_decimal!=null&&row.value_decimal!==""&&typeof row.value_decimal!=="boolean"&&
         Number.isFinite(Number(row.value_decimal))&&Number.isFinite(Date.parse(row.observed_at_utc))){
        values[key]=row;
      }
    }
    return values;
  }
  function extendItems(items,groups){
    const result=[...items],seen=new Set(items.map(i=>i.key));
    for(const [key,[group,label,unit]] of Object.entries(projectedMetrics))
      if(groups.includes(group)&&!seen.has(key))result.push({key,label,unit});
    return result;
  }
  // Latest archive records are not necessarily current physical reports.
  // Keep legacy records in the archive; never use them for live estimates.
  function currentBatteryReport(values,now=Date.now()){
    const specs={battery_soc:["%",0,100],battery_soh:["%",0.000001,100],
      battery_temperature:["°C",-40,100],battery_power:["кВт",-1000,1000],battery_voltage:["В",0.000001,100],
      bms_soc:["%",0,100],bms_temperature:["°C",-40,100],bms_charge_voltage:["В",0.000001,100],
      bms_charge_current:["А",0,1000],bms_discharge_current:["А",0,1000],bms_current:["А",-1000,1000],
      bms_voltage:["В",40,80],bms_max_charge_current:["А",0,1000],
      bms_max_discharge_current:["А",0,1000]};
    const out={};
    for(const [key,[unit,min,max]] of Object.entries(specs)){
      const r=values?.[key],v=Number(r?.value_decimal),stamp=Date.parse(r?.observed_at_utc);
      if(r?.quality!=="good"||r.ingest_source!=="rakurs_verified_decoder"||
         r.value_decimal==null||r.value_decimal===""||typeof r.value_decimal==="boolean"||
         r.unit!==unit||!Number.isFinite(v)||v<min||v>max||
         !Number.isFinite(stamp)||!Number.isFinite(now)||stamp>now||now-stamp>120000)continue;
      out[key]=r;
    }
    // A zero current limit is valid only with evidence that the BMS is reporting.
    for(const key of ["bms_max_charge_current","bms_max_discharge_current"]){
      if(!out.bms_voltage||Math.abs(Date.parse(out[key]?.observed_at_utc)-Date.parse(out.bms_voltage.observed_at_utc))>120000)delete out[key];
    }
    for(const key of ["bms_soc","bms_temperature","bms_charge_voltage","bms_charge_current","bms_discharge_current","bms_current"]){
      const r=out[key];
      if(r&&(!out.bms_voltage||r.source_slot!==1||r.source_scope!=="shared_bms"||
        Math.abs(Date.parse(r.observed_at_utc)-Date.parse(out.bms_voltage.observed_at_utc))>120000))delete out[key];
    }
    // One inverter's power report cannot establish the shared bank runtime.
    if(out.battery_power)out.battery_power={...out.battery_power,report_only:true};
    return out;
  }
  // Shared live cards use the same complete paired evidence as the overview.
  // Archived local signals remain local, including technical phase readings.
  function sharedLiveReports(devices,collectorActive,now=Date.now(),model=root.RakursV7Model,context=null){
    if(context)context.snap=null;
    const out={};
    if(collectorActive!==true||!model?.pairedBalance||!Array.isArray(devices)||devices.length!==2)return out;
    const snap=model.snapshot({devices,status:{collector_active:true},now});
    const system=model.systemProjection(snap);
    if(system.state!=="live_pair")return out;
    if(context)context.snap=snap;
    for(const [key,r] of Object.entries(system.values)){
      out[key]={value_decimal:r.number,unit:r.unit,observed_at_utc:null,coordinate_at_utc:r.coordinate_at_utc,
        sample_times_utc:r.sample_times_utc,paired_estimate:r.estimated,master_pair_report:r.scope==="master_report",
        report_only:true,aggregation_verified:false};
    }
    return out;
  }
  // Do not infer wiring, CT polarity or export compliance from register names.
  // Compare only a single local report, using exact source timestamps.
  function phaseEvidence(values,keys,unit,now=Date.now()){
    const records=keys.map(k=>values?.[k]);
    const valid=r=>r?.register_verified===true&&r.ingest_source==="rakurs_verified_decoder"&&r.quality==="good"&&r.unit===unit&&r.value_decimal!=null&&r.value_decimal!==""&&typeof r.value_decimal!=="boolean"&&Number.isFinite(Number(r.value_decimal))&&Number.isFinite(Date.parse(r.observed_at_utc));
    const count=records.filter(valid).length;
    if(count!==keys.length)return {state:"incomplete",count,expected:keys.length};
    const stamp=records[0].observed_at_utc,t=Date.parse(stamp);
    if(records.some(r=>r.observed_at_utc!==stamp))return {state:"unaligned",count,expected:keys.length};
    if(t>now+1000||now-t>120000)return {state:"stale",count,expected:keys.length};
    return {state:"available",count,expected:keys.length,at:stamp,values:records.map(r=>Number(r.value_decimal))};
  }
  function phaseResidual(values,phaseKeys,totalKey,now=Date.now()){
    const proof=phaseEvidence(values,[...phaseKeys,totalKey],"кВт",now);
    if(proof.state!=="available")return proof;
    const phases=proof.values.slice(0,3),total=proof.values[3],sum=phases.reduce((a,b)=>a+b,0);
    return {...proof,sum,total,residual:sum-total};
  }
  // Site groups are separately decoded from one verified physical frame.
  // Never compare native Grid phases to an arbitrary generic grid_power total.
  function sitePhaseEvidence(site,slot,name,now=Date.now()){
    const fail={state:"incomplete",count:0,expected:4};
    if(site?.state!=="available"||site.contract_version!==1||!site.batch_id)return fail;
    const devices=(site.devices||[]).filter(d=>d.slot===slot);
    if(devices.length!==1)return fail;
    const g=devices[0].groups?.[name],records=[...(g?.phases||[]),g?.total];
    const valid=r=>r?.unit==="W"&&r.value!=null&&r.value!==""&&typeof r.value!=="boolean"&&Number.isFinite(Number(r.value))&&r.frame_id!=null&&Number.isFinite(Date.parse(r.observed_at_utc));
    const count=records.filter(valid).length;
    if(records.length!==4||count!==4)return {...fail,count};
    const at=records[0].observed_at_utc,t=Date.parse(at);
    if(g.same_frame!==true||records.some(r=>r.frame_id!==records[0].frame_id||r.observed_at_utc!==at))return {...fail,count,state:"unaligned"};
    if(t>now+1000||now-t>120000)return {...fail,count,state:"stale"};
    const values=records.slice(0,3).map(r=>Number(r.value)/1000),total=Number(records[3].value)/1000,sum=values.reduce((a,b)=>a+b,0);
    return {state:"available",count,expected:4,at,values,sum,total,residual:sum-total};
  }
  // Same-frame branch comparisons only. External CT and GEN are MASTER
  // reports; Output/UPS/Load are different boundaries, never additive.
  function sitePhaseMatrix(site,route,now=Date.now()){
    const groups=route==="load"?["load_consumption","output","ups"]:
      route==="grid"?["grid","internal_ct","external_ct"]:null;
    if(!groups)return [];
    return [1,2].flatMap(slot=>groups.filter(name=>name!=="external_ct"||slot===1)
      .map(name=>({slot,name,...sitePhaseEvidence(site,slot,name,now)})));
  }
  function siteCurrentEvidence(site,slot,name,now=Date.now()){
    const fail={state:"incomplete",count:0,expected:3};
    if(site?.state!=="available"||site.contract_version!==1||!site.batch_id||!["internal_ct_current","external_ct_current"].includes(name))return fail;
    const devices=(site.devices||[]).filter(d=>d.slot===slot);
    if(devices.length!==1)return fail;
    const records=devices[0][name];
    if(!Array.isArray(records)||records.length!==3)return fail;
    const valid=r=>r?.unit==="A"&&r.value!=null&&r.value!==""&&typeof r.value!=="boolean"&&Number.isFinite(Number(r.value))&&r.frame_id!=null&&Number.isFinite(Date.parse(r.observed_at_utc));
    const count=records.filter(valid).length;
    if(count!==3)return {...fail,count};
    const at=records[0].observed_at_utc,t=Date.parse(at);
    if(records.some(r=>r.frame_id!==records[0].frame_id||r.observed_at_utc!==at))return {...fail,count,state:"unaligned"};
    if(t>now+1000||now-t>120000)return {...fail,count,state:"stale"};
    return {state:"available",count,expected:3,at,values:records.map(r=>Number(r.value))};
  }
  function phaseMagnitudeDeviation(values){
    if(!Array.isArray(values)||values.length!==3||values.some(v=>!Number.isFinite(v)))return null;
    const magnitudes=values.map(Math.abs),mean=magnitudes.reduce((a,b)=>a+b,0)/3;
    return mean>0?100*Math.max(...magnitudes.map(v=>Math.abs(v-mean)))/mean:null;
  }
  const SHARED_LIVE_KEYS=new Set(["battery_power","battery_current","battery_soc","grid_power","load_power"]);
  function equipmentSourcePolicy(key,sharedRoute){
    if(key.startsWith("generator_"))return GEN_COUNTERS.has(key)?"sum_counters":"master_gen";
    if(sharedRoute&&LOAD_COUNTERS.has(key))return "sum_counters";
    if(sharedRoute&&SHARED_LIVE_KEYS.has(key))return "system_pair";
    if(sharedRoute&&key.startsWith("bms_"))return "master_bms";
    return sharedRoute?"reference_local":"selected_local";
  }
  // The registered slot is the reference, not a hard-coded installation key.
  function sharedReferenceDevice(devices){
    if(!Array.isArray(devices))return null;
    const refs=devices.filter(d=>Number(d?.slot_no)===1);
    if(refs.length!==1||typeof refs[0].device_key!=="string"||!refs[0].device_key.trim()||
      devices.filter(d=>d?.device_key===refs[0].device_key).length!==1)return null;
    return refs[0];
  }
  function masterArchive(data,key){
    return !!key&&data?.device_key===key&&data.source_slot===1&&data.module_identity_verified===false;
  }
  function moduleArchive(data,key){
    if(!masterArchive(data,key)||data.scope!=="modules-v1"||!data.values||!data.excluded||
       !Array.isArray(data.groups)||!Number.isInteger(data.observed))return null;
    const groups=new Set(),excluded=Object.values(data.excluded);
    if(!excluded.every(n=>Number.isInteger(n)&&n>=0)||
       data.observed!==Object.keys(data.values).length+excluded.reduce((a,b)=>a+b,0))return null;
    for(const [k,r] of Object.entries(data.values)){
      const match=/^bms_([1-9]|1[0-9]|20)_(?:voltage|current|temperature|capacity|cycles|soh|alarm|fault|min_cell_voltage|max_cell_voltage|cell_(?:[1-9]|[1-5][0-9]|6[0-4])_voltage)$/.exec(k);
      if(!match||r?.signal_key!==k||r.quality!=="good"||!Number.isFinite(Date.parse(r.observed_at_utc))||
         typeof r.value_decimal!=="string"||!r.value_decimal.trim()||!Number.isFinite(Number(r.value_decimal)))return null;
      groups.add(Number(match[1]));
    }
    if(data.inventory){
      const entries=Object.entries(data.inventory);
      if(!Number.isInteger(data.catalog_count)||entries.length!==data.catalog_count||
         entries.filter(([,r])=>r.state==="missing").length!==data.without_sample||
         entries.filter(([,r])=>r.state!=="missing").length!==data.observed||
         entries.some(([k,r])=>!/^bms_([1-9]|1[0-9]|20)_/.test(k)||!["missing","excluded","observed"].includes(r?.state)||
           (r.state==="observed")!==Object.hasOwn(data.values,k))||
         Object.keys(data.values).some(k=>data.inventory[k]?.state!=="observed"))return null;
    }
    return groups.size===data.groups.length&&data.groups.every(n=>groups.delete(n))?data:null;
  }
  // Catalog availability describes stored evidence, not physical module identity.
  function moduleCatalogState(archive,key,record,now=Date.now()){
    const entry=archive?.inventory?.[key];
    if(entry?.state==="missing")return "missing";
    if(entry?.state==="excluded")return "excluded";
    if(entry?.state==="observed"&&!record)return "excluded";
    return batteryCatalogState(record,false,now);
  }
  // A paired coordinate is not a measurement timestamp. Freshness uses
  // every underlying observation, including both counter source times.
  function equipmentFreshness(record,requested=true,now=Date.now()){
    if(!record)return requested?"missing":"not_checked";
    if(["generated","simulated","demo","synthetic"].includes(record.quality))return "excluded";
    const numeric=record.value_decimal!=null&&record.value_decimal!==""&&typeof record.value_decimal!=="boolean"&&Number.isFinite(Number(record.value_decimal));
    const text=record.metadata_report===true&&typeof record.raw_value==="string"&&record.raw_value.length>0;
    if(!numeric&&!text)return "excluded";
    const paired=record.paired_estimate===true||record.master_pair_report===true||record.gen_counter_sum===true;
    const stamps=paired?record.sample_times_utc:[record.observed_at_utc];
    const required=record.master_pair_report===true?1:2;
    if(!Array.isArray(stamps)||stamps.length!==(paired?required:1)||(!paired&&!["good","valid"].includes(record.quality)))return "excluded";
    const times=stamps.map(Date.parse);
    if(times.some(t=>!Number.isFinite(t)||t>now))return "excluded";
    if(times.some(t=>now-t>(record.diagnostic_report?record.diagnostic_age_limit*1000:120000))||record.diagnostic_state==="archived"||record.freshness_state&&record.freshness_state!=="online")return "stale";
    return "recorded";
  }
  function batteryCatalogState(record,requested,now=Date.now()){
    return equipmentFreshness(record,requested,now);
  }
  function bmsComparison(values,now=Date.now()){
    const live=currentBatteryReport(values,now);
    return [["soc","battery_soc","bms_soc","%"],["voltage","battery_voltage","bms_voltage","В"],["temperature","battery_temperature","bms_temperature","°C"]].map(([key,a,b,unit])=>{
      const x=live[a],y=live[b];
      // Inverter and BMS registers come from different Modbus frames of one
      // poll, 1–2 s apart; up to 5 s they describe the same moment.
      const dt=x&&y?Math.abs(Date.parse(x.observed_at_utc)-Date.parse(y.observed_at_utc))/1000:null;
      const aligned=dt!==null&&Number.isFinite(dt)&&dt<=5;
      return {key,unit,state:!x||!y?"missing":aligned?"aligned":"different_time",inverter:x?.value_decimal??null,bms:y?.value_decimal??null,
        inverter_at:x?.observed_at_utc??null,bms_at:y?.observed_at_utc??null,delta:aligned?Number(y.value_decimal)-Number(x.value_decimal):null,dt_seconds:dt};
    });
  }
  function cellMillivolts(record){
    const scale={"В":1000,"V":1000,"мВ":1,"mV":1}[record?.unit];
    return scale?Number(record.value_decimal)*scale:null;
  }
  // MySQL UTC stamps have either six fractional digits or none.
  function stampOrder(t){return t.replace(/(\.\d{6})?Z$/,(_,us)=>(us||".000000")+"Z");}
function equipmentHistorySummary(raw,resolution,range=null){
  const points=(Array.isArray(raw)?raw:[]).filter(p=>p&&Number.isFinite(Date.parse(p.observed_at_utc))).map(p=>{
    const n=typeof p.value_decimal==="number"||typeof p.value_decimal==="string"&&/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/.test(p.value_decimal.trim())?Number(p.value_decimal):NaN;
    const good=["good","valid"].includes(p.quality)||(resolution==="common_bucket_mean"&&p.quality==="estimated");
    return {...p,value_decimal:good&&Number.isFinite(n)?n:null};
  }).filter(p=>!range||Date.parse(p.observed_at_utc)>=range.start&&Date.parse(p.observed_at_utc)<=range.end);
  const numbers=points.filter(p=>p.value_decimal!==null).map(p=>p.value_decimal);
  let min=null,max=null,sum=0;
  for(const n of numbers){min=min===null?n:Math.min(min,n);max=max===null?n:Math.max(max,n);sum+=n;}
  return {points,count:numbers.length,min,max,mean:numbers.length&&resolution==="raw"?sum/numbers.length:null};
}
  function create({main,state,api,current,addStatusMessage,section,panel,element,add,clear,pretty,time,number,createEmpty,message,groupItems,verifiedKeys,reading,fetchParallelDevices,settingsField,localValue,parseKyiv,setRange,rangeQuery,sharedCursor,sharedDay,chooseDay,openArchivePoint,productCharts,makeProductChart,multiDeviceChart,svgChart,interactiveChart,ranges,readSystemHistory}){
const solarPalette=Object.freeze({deye1:"#bf841a",deye2:"#4788e6",nasa:"#9575ce",cams:"#199d8d",selected:"#ba821f",beam:"#cf8b24",diffuse:"#4788e6",reflected:"#9575ce",normal:"#9575ce",temperature:"#d56c60",humidity:"#199d8d",wind:"#8095ad",rain:"#4788e6"});
function solarColor(key){return solarPalette[key];}
function equipmentWorkspace(prefix,label,sections){
  const nav=element("nav","solar-tabs "+prefix+"-tabs"),workspace=element("div","solar-workspace "+prefix+"-workspace"),panes={},buttons={};
  nav.setAttribute("aria-label",label);
  for(const [key,label] of sections){
    const button=element("button","solar-tab",label),pane=element("section","solar-pane "+prefix+"-pane "+prefix+"-pane-"+key);
    button.type="button";button.setAttribute("aria-controls",prefix+"-pane-"+key);pane.id=prefix+"-pane-"+key;
    pane.setAttribute("aria-label",label);buttons[key]=button;panes[key]=pane;
    button.addEventListener("click",()=>activate(key));nav.appendChild(button);workspace.appendChild(pane);
  }
  function activate(key){
    if(prefix==="solar")state.solarPane=key;
    for(const [id,pane] of Object.entries(panes)){pane.hidden=id!==key;buttons[id].setAttribute("aria-pressed",String(id===key));}
    panes[key].refreshWeatherArchive?.();
  }
  add(main,nav,workspace);activate(prefix==="solar"&&Object.hasOwn(panes,state.solarPane)?state.solarPane:"overview");return panes;
}
function solarWorkspace(){return equipmentWorkspace("solar","Розділи сонячної генерації",[["overview","Огляд"],["weather","Погода"],["resource","Сонячний ресурс"],["optimize","Оптимізація"],["technical","MPPT і параметри"]]);}
function batteryWorkspace(){return equipmentWorkspace("battery","Розділи акумулятора",[["overview","Огляд і комірки"],["energy","Енергетика"],["bms","BMS"],["planning","Планування заряду"],["technical","Усі параметри"]]);}
function latestEnergyDay(devices){
  const stamps=(devices||[]).map(d=>Date.parse(d.values?.pv_energy_total?.observed_at_utc||d.values?.pv_power?.observed_at_utc)).filter(Number.isFinite);
  const t=stamps.length?Math.min(...stamps):Date.now();
  return sharedDay(t);
}
function formatEquipmentValue(value,unit){
  if(value==null)return "—";
  if(["кВт","кВт·год","kW","kWh"].includes(unit))return root.RakursV7Model.uiNumber(Number(value),3);
  if(["В","V"].includes(unit))return root.RakursV7Model.uiNumber(Number(value),1);
  if(["А","A"].includes(unit))return root.RakursV7Model.uiNumber(Number(value),2);
  return number(value);
}
function technicalBars(label,entries,phaseColors=null){
  const box=element("div","product-technical-bars");box.appendChild(element("h3","",label));
  const valid=entries.filter(x=>x.r&&x.r.unit===entries.find(v=>v.r)?.r.unit),max=Math.max(.001,...valid.map(x=>Math.abs(Number(x.r.value_decimal))));
  const signed=valid.some(x=>Number(x.r.value_decimal)<0),zero=signed?142.5:65,scale=(signed?77.5:155)/max;
  const ns="http://www.w3.org/2000/svg",svg=document.createElementNS(ns,"svg");svg.setAttribute("viewBox","0 0 320 "+(entries.length*29+8));svg.setAttribute("role","img");svg.setAttribute("aria-label",label);
  function node(tag,attrs,txt){const n=document.createElementNS(ns,tag);for(const [k,v] of Object.entries(attrs))n.setAttribute(k,String(v));if(txt!==undefined)n.textContent=txt;svg.appendChild(n);}
  entries.forEach((x,i)=>{const yy=i*29+3,ok=valid.includes(x);node("text",{x:0,y:yy+13,fill:"currentColor","font-size":11},x.name);node("rect",{x:65,y:yy,width:155,height:15,rx:4,fill:"currentColor",opacity:.10});if(ok)node("rect",{x:zero+Math.min(0,Number(x.r.value_decimal))*scale,y:yy,width:Math.abs(Number(x.r.value_decimal))*scale,height:15,rx:4,fill:phaseColors?.[i]||["#4788e6","#2e9b83","#c58b2d"][i%3]});node("text",{x:315,y:yy+13,"text-anchor":"end",fill:"currentColor","font-size":11},ok?(phaseColors?formatEquipmentValue(x.r.value_decimal,x.r.unit):number(x.r.value_decimal))+" "+x.r.unit:"—");});
  if(signed)node("line",{x1:zero,x2:zero,y1:0,y2:entries.length*29,stroke:"currentColor",opacity:.5});
  const unit=valid[0]?.r?.unit||"";
  const modern=productCharts()?.bars({label,unit,entries:entries.map((x,i)=>({name:x.name,value:valid.includes(x)&&x.r.value_decimal!=null?Number(x.r.value_decimal):null,...(phaseColors?{color:phaseColors[i]}:{})})),fixedPowerDigits:!!phaseColors,fallback:()=>svg});
  box.appendChild(modern||svg);return box;
}
function renderMpptYield(host,day,active){
  const box=element("details","product-analytics mppt-yield"),out=element("div",""),run=element("button","rv7-range","Розрахувати виробіток MPPT");
  run.type="button";
  add(box,element("summary","","Питомий виробіток MPPT · за архівом"),
    element("p","subtle","Інтеграл підтвердженої DC-потужності за повністю покриті завершені години; розрив до 120 с. Паспортна потужність за поточною конфігурацією. Це оцінка, не лічильник MPPT, не прогноз. Пропущений час не враховується."),run,out);
  host.appendChild(box);
  let revision=0;
  box.addEventListener("toggle",()=>{if(!box.open){revision++;run.disabled=false;out.replaceChildren();}});
  run.onclick=async()=>{
    if(!box.open||!active())return;
    const token=++revision;run.disabled=true;out.textContent="Читання архіву MPPT…";
    const fmt=v=>v==null?"—":pretty(Number(v),3);
    try{
      const d=await api("/parallel/mppt-yield?"+new URLSearchParams({date:day,period:"day"}));
      if(!active()||token!==revision||!box.open)return;
      if(d.method!=="mppt_strict_completed_hour_integral_v1"||d.data_source!=="mysql"||d.date!==day||
         d.estimated!==true||d.physical_energy_verified!==false||d.physical_topology_verified!==false||
         d.forecast_energy!==false||d.counter_energy!==false)throw Error("contract");
      out.replaceChildren();
      if(!d.trackers?.length){out.appendChild(createEmpty("Оцінка недоступна","Перевірте паспорт та архів."));return;}
      const tiles=element("div","weather-stats");
      for(const t of d.trackers){
        const tile=element("div","weather-stat");tile.dataset.mpptYield=t.id;tile.dataset.state=t.state;
        tile.dataset.covered=String(t.covered_hours);tile.dataset.expected=String(t.expected_hours);
        if(t.estimated_kwh!=null)tile.dataset.energy=String(t.estimated_kwh);
        if(t.specific_kwh_kwp!=null)tile.dataset.specific=String(t.specific_kwh_kwp);
        add(tile,element("small","","Deye №"+t.slot+" · MPPT "+t.mppt+" · "+fmt(t.kwp)+" кВтₚ"),
          element("strong","",fmt(t.specific_kwh_kwp)+" кВт·год/кВтₚ"),
          element("small","subtle",fmt(t.estimated_kwh)+" кВт·год · "+t.covered_hours+"/"+t.expected_hours+" завершених год"));
        tiles.appendChild(tile);
      }
      add(out,tiles,element("p","subtle","Спільне покриття активних MPPT: "+d.common_tracker_hours+"/"+d.completed_hours+
        " год · "+fmt(d.common_tracker_kwh)+" кВт·год · "+fmt(d.common_specific_kwh_kwp)+" кВт·год/кВтₚ"));
      for(const r of d.inverter_comparisons||[]){
        const row=element("p","","Deye №"+r.slot+" · спільні години "+r.common_hours+"/"+r.expected_hours+
          " · Σ MPPT "+fmt(r.mppt_kwh)+" кВт·год · PV "+fmt(r.pv_report_kwh)+
          " кВт·год · PV − MPPT "+fmt(r.pv_minus_mppt_kwh)+" кВт·год. Різниця не є виміряними втратами.");
        row.dataset.mpptYieldComparison=String(r.slot);
        out.appendChild(row);
      }
    }catch(_){if(active()&&token===revision&&box.open)out.replaceChildren(createEmpty("Оцінка недоступна","Не вдалося прочитати підтверджений архів."));}
    finally{if(token===revision)run.disabled=false;}
  };
}
function solarUiTime(stamp){return time(stamp).replace(/\.\d{6}$/,'');}
async function loadMpptHistory(host,start,end,active){
  const title=element("h3","","Історія підключених MPPT"),body=element("div","");
  add(host,title,element("p","subtle","Останній підтверджений комплект P/U/I в кожному інтервалі до 5 хв. Три показники одного MPPT мають однаковий первинний час. Координата графіка спільна; інвертори можуть мати різні моменти вимірювання. Це вибірка, не середнє та не повний архів."),body);
  if(end<=start){body.textContent="Немає завершеного періоду.";return;}
  body.textContent="Завантаження MPPT…";
  const data=await api("/parallel/mppt-history?start="+encodeURIComponent(new Date(start).toISOString())+"&end="+encodeURIComponent(new Date(end).toISOString()));
  if(!active())return;
  body.replaceChildren();
  if(!data.trackers?.length||!data.buckets?.length){body.textContent="Немає підтвердженої історії MPPT.";return;}
  const inspector=element("div","solar-trackers");inspector.dataset.mpptHistoryCursor="true";
  const labels={power:"Потужність",voltage:"Напруга",current:"Струм"},units={power:"кВт",voltage:"В",current:"А"};
  const color=["#bf841a","#199d8d","#4788e6"];
  const validBuckets=data.buckets.filter(b=>Object.values(b.trackers||{}).some(t=>t.state==="recorded"));
  const A=productCharts();
  const coords=new Map(data.buckets.map(b=>[A?.canonical(b.coordinate)||b.coordinate,b]));
  function inspect(stamp){
    const b=coords.get(A?.canonical(stamp)||stamp);
    inspector.replaceChildren(element("strong","solar-frame-time",b?"Інтервал · "+solarUiTime(b.start)+" — "+solarUiTime(b.end):"Виберіть інтервал на графіку"));
    if(!b)return;
    for(const tr of data.trackers){
      const t=b.trackers[tr.id],row=element("article","product-phase-card");row.dataset.mpptHistoryTracker=tr.id;
      add(row,element("h4","","Deye №"+tr.slot+" / MPPT "+tr.mppt),element("small","subtle",t?.sample_at_utc?"Вимірювання · "+solarUiTime(t.sample_at_utc):"Немає синхронного комплекту"));
      for(const key of Object.keys(labels))row.appendChild(element("div","",labels[key]+": "+(t?.values?.[key]!=null?pretty(Number(t.values[key]),3)+" "+units[key]:"—")));
      inspector.appendChild(row);
    }
  }
  const initial=validBuckets.at(-1)?.coordinate||null;
  inspect(initial);body.appendChild(inspector);
  for(const key of Object.keys(labels)){
    const lines=data.trackers.map((tr,i)=>({label:"Deye №"+tr.slot+" / MPPT "+tr.mppt,key:"pv"+tr.mppt+"_"+key,slot:tr.slot,device_key:tr.device_key,color:color[i%color.length],points:data.buckets.map(b=>{
      const t=b.trackers[tr.id];return {observed_at_utc:b.coordinate,interval_start_utc:b.start,interval_end_utc:b.end,sample_at_utc:t?.sample_at_utc||null,value_decimal:t?.values?.[key]??null,quality:t?.state==="recorded"?"good":"missing",source_kind:"mppt_interval_sample",unit:units[key]};
    })}));
    const box=element("section","");box.dataset.mpptHistoryMetric=key;
    const note=lines.map(l=>l.label+": "+l.points.filter(p=>p.value_decimal!=null).length+"/"+l.points.length).join(" · ");
    add(box,element("h4","",labels[key]+", "+units[key]),element("p","subtle",note));
    const graph=makeProductChart({lines,unit:units[key],start,end,initialStamp:initial,preserveEmptySelection:true,zoom:true,sync:true,hideTooltipTimestamps:true,onSelect:inspect,onLinkedSelect:inspect,maxGap:301000});
    box.appendChild(graph||createEmpty("Немає вимірювань","У цьому періоді немає повного комплекту P/U/I."));body.appendChild(box);
  }
}
async function renderSolarAnalysis(cycle,host,trackerHost,devices,profileRead){
  if(!current(cycle))return;
  if(!devices?.length){host.textContent="Інвертори недоступні";return;}
  const stamps=devices.map(d=>Date.parse(d.values?.pv_power?.observed_at_utc)).filter(Number.isFinite);
  let day=sharedDay(stamps.length?Math.max(...stamps):Date.now());
  let month=day.slice(0,7),monthRevision=0,dayRevision=0,frameRevision=0,timer,calendar={},capacities={},coverage={};
  const monthFormat=new Intl.DateTimeFormat("uk-UA",{month:"long",year:"numeric",timeZone:"UTC"});
  const calendarBox=element("details","solar-calendar"),monthTitle=element("summary","");
  calendarBox.open=window.innerWidth>760;
  calendarBox.appendChild(monthTitle);
  const navigation=element("div","solar-month-nav");
  for(const [offset,label] of [[-1,"Попередній місяць"],[1,"Наступний місяць"]]){
    const btn=element("button","rv7-range",offset<0?"‹":"›");btn.type="button";btn.setAttribute("aria-label",label);
    btn.onclick=()=>{const date=new Date(month+"-01T12:00:00Z");date.setUTCMonth(date.getUTCMonth()+offset);month=date.toISOString().slice(0,7);loadMonth();};
    navigation.appendChild(btn);
  }
  const cells=element("div","solar-days"),note=element("p","subtle");
  add(calendarBox,navigation,cells,note);
  const detail=element("div","solar-detail"),title=element("h3",""),chart=element("div",""),trackers=element("div","solar-trackers");
  const yieldLine=element("p","subtle");
  const normalize=element("button","rv7-range","На 1 кВтₚ");
  normalize.type="button";normalize.hidden=true;
  normalize.setAttribute("aria-pressed","false");
  normalize.onclick=()=>{normalize.setAttribute("aria-pressed",String(normalize.getAttribute("aria-pressed")!=="true"));showYield();};
  const mpptHistory=element("section","product-analytics solar-mppt-history");mpptHistory.dataset.mpptHistory="true";
  add(detail,title,normalize,yieldLine,chart);host.replaceChildren(calendarBox,detail,mpptHistory);
  add(trackerHost,element("h2","","MPPT обох інверторів"),element("p","subtle","Показники за точкою, вибраною на графіку вкладки «Огляд»."),trackers);
  function bounds(key){
    const next=new Date(key+"T12:00:00Z");next.setUTCDate(next.getUTCDate()+1);
    return [+parseKyiv(key+"T00:00",false),+parseKyiv(next.toISOString().slice(0,10)+"T00:00",false)];
  }
  function calendarValue(record){
    const raw=record?.kwh;
    if((typeof raw!=="number"&&typeof raw!=="string")||String(raw).trim()==="")return null;
    const value=Number(raw);
    return Number.isFinite(value)&&value>=0?value:null;
  }
  function showYield(){
    const row=calendar[day]||{};
    normalize.hidden=!(capacities[1]>0 && capacities[2]>0);
    const specific=!normalize.hidden && normalize.getAttribute("aria-pressed")==="true";
    yieldLine.textContent=[1,2].map(slot=>{
      const value=calendarValue(row[slot]),capacity=Number(capacities[slot]);
      return "Deye №"+slot+" · "+(value!==null?pretty(value/(specific?capacity:1))+(specific?" кВт·год/кВтₚ":" кВт·год"):"—");
    }).join("     ");
    const c=coverage[day];if(c)yieldLine.textContent+=" · завершено "+c.completed_hours+"/"+c.calendar_hours+" год · приріст загальних лічильників від 00:00, не підтверджений інтеграл";
  }
  function drawCalendar(){
    cells.replaceChildren();
    for(const weekDay of ["Пн","Вт","Ср","Чт","Пт","Сб","Нд"])cells.appendChild(element("small","",weekDay));
    const first=new Date(month+"-01T12:00:00Z");
    for(let i=0;i<(first.getUTCDay()+6)%7;i++)cells.appendChild(element("span",""));
    const totals=Object.values(calendar).map(row=>[calendarValue(row[1]),calendarValue(row[2])]).filter(values=>values.every(v=>v!==null)).map(values=>values[0]+values[1]);
    const peak=Math.max(1,...totals);
    for(const date=new Date(first);date.getUTCMonth()===first.getUTCMonth();date.setUTCDate(date.getUTCDate()+1)){
      const key=date.toISOString().slice(0,10),row=calendar[key]||{},values=[calendarValue(row[1]),calendarValue(row[2])];
      const value=values.every(v=>v!==null)?values[0]+values[1]:null;
      const [a,b]=bounds(key),hours=(b-a)/3600000;
      const complete=[1,2].every(slot=>row[slot]&&Number.isFinite(Number(row[slot].hours))&&Number(row[slot].hours)===hours);
      const c=coverage[key],future=c?.state==="future",ongoing=c?.state==="ongoing";
      const incomplete=c?!future&&(c.state==="missing"||c.state==="partial"||value===null&&!ongoing||Object.values(c.slots||{}).some(s=>s.missing_completed_hours>0)):Object.keys(row).length>0&&(value===null||!complete);
      const btn=element("button","solar-day"+(incomplete?" incomplete":""),String(date.getUTCDate()));
      btn.type="button";btn.setAttribute("aria-pressed",String(key===day));
      btn.dataset.coverageState=c?.state||"unknown";
      if(value!==null&&!future)btn.style.setProperty("--heat",Math.round(12+65*Math.min(1,Math.max(0,value/peak)))+"%");
      btn.title=key+" · "+(future?"майбутня доба":value===null?"—":pretty(value)+" кВт·год")+(ongoing?" · поточна доба":"")+(incomplete?" · неповне погодинне покриття":"")+(c&&!future?" · завершено "+c.completed_hours+"/"+c.calendar_hours+" год":"");
      if(future)btn.disabled=true;
      btn.setAttribute("aria-label",btn.title);
      btn.onclick=()=>{day=key;chooseDay(key);drawCalendar();if(window.innerWidth<=760)calendarBox.open=false;loadDay();};
      cells.appendChild(btn);
    }
  }
  async function loadMonth(){
    const rev=++monthRevision;
    monthTitle.textContent=monthFormat.format(new Date(month+"-01T12:00:00Z"));
    calendar={};capacities={};coverage={};cells.replaceChildren();note.textContent="Читання календаря…";
    if(day.startsWith(month))showYield();
    try{
      const result=await api("/solar/calendar?month="+month);
      if(!current(cycle)||rev!==monthRevision)return;
      calendar=result.days||{};capacities=result.kwp||{};coverage=result.coverage||{};
      note.textContent="Колір — сума приростів загальних лічильників PV обох Deye від 00:00. Штрихування — пропуски завершених годин. Поточна доба не прирівнюється до завершеної; майбутні дні не є пропусками. Це не перевірений інтеграл енергії.";
    }catch(error){if(!current(cycle)||rev!==monthRevision)return;note.textContent="Календар недоступний. Оберіть дату для перегляду потужності.";}
    drawCalendar();if(day.startsWith(month))showYield();
  }
  async function loadDay(){
    const rev=++dayRevision;frameRevision++;clearTimeout(timer);
    title.textContent="Потужність за добу · "+day.split("-").reverse().join(".");
    showYield();chart.textContent="Завантаження графіка…";trackers.replaceChildren();mpptHistory.replaceChildren();
    const [start,end]=bounds(day);
    const cutoff=Math.min(end,stamps.length?Math.max(...stamps):Date.now());
    renderMpptYield(mpptHistory,day,()=>current(cycle)&&rev===dayRevision);
    loadMpptHistory(mpptHistory,start,cutoff,()=>current(cycle)&&rev===dayRevision).catch(()=>{if(current(cycle)&&rev===dayRevision)mpptHistory.textContent="Історія MPPT недоступна.";});
    let aligned=null,failed=false;
    if(cutoff>start){
      try{aligned=await readSystemHistory({start,end:cutoff},()=>!current(cycle)||rev!==dayRevision);}
      catch(_error){failed=true;}
    }
    if(!current(cycle)||rev!==dayRevision)return;
    // PV branches use the same complete-coverage intervals as system power.
    // The separate MPPT inspector continues to read original archived frames.
    const lines=devices.map(d=>({label:"Deye №"+d.slot_no,key:"pv_power",slot:Number(d.slot_no),device_key:d.device_key,color:solarColor(Number(d.slot_no)===1?"deye1":"deye2"),dashed:Number(d.slot_no)===2,points:aligned?root.RakursV7Model.commonHistoryRows({pv:aligned["pv"+Number(d.slot_no)]},"pv_power").points:[],failed}));
    function select(stamp){
      const frame=++frameRevision;clearTimeout(timer);
      if(!stamp){trackers.textContent="MPPT · немає вибраної координати в цьому періоді.";return;}
      trackers.textContent="MPPT · "+solarUiTime(stamp)+" · завантаження…";
      timer=setTimeout(async()=>{
        if(!current(cycle)||frame!==frameRevision)return;
        try{
          const [data,profile]=await Promise.all([api("/parallel/frame?group=mppt&mode=prior&at="+encodeURIComponent(stamp)),profileRead]);
          const installed=root.RakursV7Model.installedMppt(profile?.topology);
          if(!current(cycle)||frame!==frameRevision)return;
          trackers.replaceChildren(element("strong","solar-frame-time","MPPT · "+solarUiTime(stamp)));
          if(!installed){trackers.appendChild(element("small","subtle","Паспорт підключень недоступний. Непідтверджені MPPT не відображаються."));return;}
          for(const d of devices){
            const card=element("article","product-phase-card");
            card.appendChild(element("h3","","Deye №"+d.slot_no));
            for(const n of [1,2]){
              const id=d.slot_no+"-"+n;
              if(installed&&!installed.has(id))continue;
              const sample=root.RakursV7Model.mpptAtCursor(data,d,n,stamp);
              const row=element("div","solar-tracker-row");row.dataset.tracker=id;row.dataset.cursor=stamp;
              row.dataset.state=sample?"recorded":"missing";
              if(!sample)row.title="Немає підтвердженого одночасного комплекту P/U/I за останні 90 с.";
              row.appendChild(element("strong","","MPPT "+n));
              for(const [key,unit] of [["power","кВт"],["voltage","В"],["current","А"]]){
                const r=sample?.[key],lag=r?.cursor_lag_us,valid=!!sample;
                const cell=element("span","",valid?pretty(Number(r.value_decimal),2)+" "+(r.unit||unit):"— "+unit);
                if(valid){cell.title="Вимірювання · "+solarUiTime(r.observed_at_utc)+" · Δt "+pretty(lag/1000000,3)+" с";cell.dataset.observedAt=r.observed_at_utc;cell.dataset.cursorLagUs=String(lag);if(lag>0)cell.appendChild(element("small","subtle"," · Δt "+pretty(lag/1000000,3)+" с"));}
                row.appendChild(cell);
              }
              card.appendChild(row);
            }
            trackers.appendChild(card);
          }
        }catch(error){if(current(cycle)&&frame===frameRevision)trackers.textContent="Покази MPPT за цей час недоступні.";}
      },140);
    }
    chart.replaceChildren(element("p","subtle","DC генерація Deye №1 та №2"),multiDeviceChart(lines,"кВт",start,end-1,select,{hideTooltipTimestamps:true}));
  }
  await Promise.all([loadMonth(),loadDay()]);
}

function renderIndependentPvForecast(cycle,host){
  const box=element("details","product-analytics solar-independent-forecast"),out=element("div",""),run=element("button","rv7-range","Оновити прогноз PV");
  run.type="button";add(box,element("summary","","Прогноз сонячного виробітку · 48 годин"),run,out);host.appendChild(box);
  let revision=0;
  async function refresh(){
    if(!box.open||!current(cycle))return;
    const token=++revision;run.disabled=true;out.replaceChildren(element("p","subtle","Отримання прогнозу опромінення…"));
    const fmt=v=>v==null?"—":pretty(v,3);
    try{
      const data=await api("/weather/pv-forecast");
      if(!current(cycle)||token!==revision||!box.open)return;
      clear(out);
      if(data.state!=="available"){
        const note=data.state==="not_configured"?"Потрібно окремо дозволити джерело прогнозу опромінення. MET Norway залишається джерелом погодних даних.":data.state==="configuration_error"?"Перевірте серверну конфігурацію PV.":"Немає зіставних майбутніх годин прогнозу опромінення.";
        out.appendChild(createEmpty("Прогноз PV недоступний",note));
        if(data.readiness){
          const readiness=data.readiness,states={configured:"Налаштовано",not_configured:"Не налаштовано",configuration_error:"Помилка конфігурації"};
          const fields={tilt:"нахил",azimuth:"азимут",kwp:"DC-потужність"};
          const table=element("table","data-table"),head=element("tr","");
          for(const label of ["Умова","Стан"])head.appendChild(element("th","",label));
          table.appendChild(head);
          const physical=readiness.physical_topology;
          const inventory=physical?.state==="configured"?[
            ["Фізична топологія",fmt(physical.total_kwp)+" кВтₚ · "+physical.active_mppt+" активних MPPT"],
            ...(physical.inverters||[]).map(a=>["Deye №"+a.slot,fmt(a.kwp)+" кВтₚ · "+a.panels+" панелей"]),
            ["Орієнтація",physical.requires_provisional_acceptance?"Попередня · потребує явного погодження":"Підтверджена"],
            ["Нахил","Локальний розрахунок 0–180°"]
          ]:(readiness.slots||[]).map(a=>["Deye №"+a.slot,(a.missing_fields.length?"Потрібно підтвердити: "+a.missing_fields.map(k=>fields[k]||k).join(", "):"Геометрію та DC підтверджено")+(a.provider_tilt_supported===false?" · Open-Meteo GTI: нахил понад 90° не підтримується":"")]);
          for(const [label,value] of [["Місце встановлення",states[readiness.site_state]],["Інженерний профіль",states[readiness.profile_state]],["Джерело прогнозу",states[readiness.forecast_state]],...inventory]){
            const row=element("tr","");add(row,element("th","",label),element("td","",value||"—"));table.appendChild(row);
          }
          const explanation=physical?.state==="configured"?(physical.ready_to_configure?"Фізична модель готова. Потрібні дозвіл провайдера та погодження попередньої геометрії, якщо вона не підтверджена.":"Перевірте місце встановлення та інженерний профіль."):readiness.ready_to_configure?"Параметри готові. Адміністратор має окремо дозволити провайдера.":readiness.slots?.some(a=>a.provider_tilt_supported===false)?"Не підміняємо фактичний кут: цей провайдер не підтримує понад 90°.":"Для налаштування абсолютного прогнозу підтвердьте параметри обох масивів.";
          add(out,table,element("p","subtle",explanation));
        }
        if(data.retry_at_utc)out.appendChild(element("p","subtle","Наступний запит: "+time(data.retry_at_utc)));
        return;
      }
      const physical=data.model_basis==="physical_topology";
      add(out,element("p","subtle",data.common_hours+" / 48 спільних годин · "+(data.complete?"повне покриття":"часткове покриття, лише доступні години")+" · "+time(data.updated_at_utc)),
        element("p","subtle",physical?"Потенційна DC-генерація · локальний розрахунок POA / NOCT · "+(data.orientation_state==="confirmed"?"орієнтацію підтверджено":"попередня орієнтація")+" · не гарантований виробіток. PR — припущення; затінення, сніг, AC-ліміти, BMS та обмеження генерації не враховано.":"Модельний прогноз Open-Meteo GTI, не вимірювання. Питомий виробіток до AC обмеження; PR задано в конфігурації. Затінення, сніг, BMS та мережеві обмеження окремо не враховано."));
      const stats=element("div","weather-stats");
      for(const a of data.arrays){
        const tile=element("div","weather-stat");
        add(tile,element("small","","Deye №"+a.slot+" · "+(physical?fmt(a.kwp)+" кВтₚ":a.tilt+"° / "+a.azimuth+"°")),element("strong","",fmt(a.specific_kwh_kwp)+" кВт·год/кВтₚ"),element("small","subtle",a.coverage_hours+" / 48 год · "+(a.estimated_kwh==null?"DC потужність не задана":fmt(a.estimated_kwh)+" кВт·год")));stats.appendChild(tile);
      }
      if(data.estimated_kwh!=null){const tile=element("div","weather-stat");add(tile,element("small","","Разом за спільні години"),element("strong","",fmt(data.estimated_kwh)+" кВт·год"));stats.appendChild(tile);}
      out.appendChild(stats);
      for(const [key,label,unit] of [["gti_w_m2",physical?"Зважене опромінення панелей інвертора":"Прогноз опромінення","Вт/м²"],["specific_kwh_kwp","Питомий виробіток за годину","кВт·год/кВтₚ"],["kw","Середня потужність за годину","кВт"]]){
        const lines=data.arrays.map(a=>({label:"Deye №"+a.slot,key:"pv_power",slot:a.slot,forecast:true,points:a.hours.map(h=>({observed_at_utc:h.start_utc,value_decimal:h[key]}))}));
        if(lines.some(l=>l.points.some(p=>p.value_decimal!=null)))add(out,element("h3","",label),multiDeviceChart(lines,unit,Date.parse(data.arrays[0].hours[0].start_utc),Date.parse(data.arrays[0].hours.at(-1).end_utc)));
      }
      if(physical&&Array.isArray(data.tracker_summary)&&data.tracker_summary.length)renderTrackerYield(out,data.tracker_summary,fmt);
      if(physical&&Array.isArray(data.hours)&&data.hours.length){
        const first=Date.parse(data.hours[0].start_utc),last=Date.parse(data.hours.at(-1).end_utc);
        const members=data.hours[0].trackers||[],planes=data.hours[0].planes||[];
        const mppt=members.map((t,i)=>({label:"Deye №"+t.slot+" · MPPT "+t.mppt+" · "+fmt(t.kwp)+" кВтₚ",
          key:"pv"+t.mppt+"_power",slot:t.slot,color:["#4788e6","#bf841a","#199d8d","#a16ee0"][i],forecast:true,
          points:data.hours.map(h=>({observed_at_utc:h.start_utc,value_decimal:h.trackers?.find(a=>a.slot===t.slot&&a.mppt===t.mppt)?.estimated_kwh??null}))}));
        const poa=planes.map((p,i)=>({label:"Площина №"+p.plane,key:"pv_power",slot:p.plane,color:["#4788e6","#bf841a"][i],forecast:true,
          points:data.hours.map(h=>({observed_at_utc:h.start_utc,value_decimal:h.planes?.find(a=>a.plane===p.plane)?.poa_wh_m2??null}))}));
        if(mppt.some(l=>l.points.some(p=>p.value_decimal!=null)))add(out,element("h3","","Прогноз кожного активного MPPT · середня DC-потужність"),multiDeviceChart(mppt,"кВт",first,last));
        if(poa.some(l=>l.points.some(p=>p.value_decimal!=null)))add(out,element("h3","","Опромінення за геометричними площинами"),multiDeviceChart(poa,"Вт/м²",first,last));
      }
      const noaa=data.provider==="NOAA GFS";
      const credit=element("a","",noaa?"NOAA GFS · джерело прогнозу":"Open-Meteo · джерело прогнозу");credit.href=noaa?"https://nomads.ncep.noaa.gov/":"https://open-meteo.com/";credit.target="_blank";credit.rel="noopener noreferrer";
      if(noaa)add(out,element("p","subtle","Цикл GFS: "+(data.model_cycle_utc?time(data.model_cycle_utc):"—")+" · DNI оцінено з горизонтальної прямої радіації та геометрії Сонця. "+(data.refresh_error?"Остання спроба оновлення неуспішна; показано придатний попередній випуск.":"Автономне оновлення, локальний кеш.")));
      add(out,credit,element("p","subtle",noaa?"NOAA/NCEP · RAKURS: регіональний GRIB2, погодинний перерахунок та модельна DC-генерація.":"CC BY 4.0 · RAKURS: перерахунок прогнозу опромінення у сценарний виробіток."),solarExportButton(data,"pv-forecast"));
    }catch(_){if(current(cycle)&&token===revision&&box.open)out.replaceChildren(createEmpty("Прогноз PV недоступний","Повторіть запит."));}
    finally{if(token===revision)run.disabled=false;}
  }
  box.addEventListener("toggle",()=>{if(box.open)refresh();else{revision++;run.disabled=false;}});run.onclick=refresh;
}
function renderSolarForecast(cycle,host=main){
  const box=element("details","product-analytics product-forecast");
  box.appendChild(element("summary","","Погода та прогноз генерації · 48 годин"));
  const body=element("div",""),retry=element("button","rv7-range","Оновити прогноз");retry.type="button";add(box,retry,body);host.appendChild(box);
  let loaded=false,token=0;
  async function refresh(){
    if(!box.open||loaded)return;loaded=true;const revision=++token;
    body.replaceChildren(element("p","subtle","Завантаження метеопрогнозу…"));
    try{
      const data=await api("/solar-forecast");
      if(!current(cycle)||revision!==token)return;clear(body);
      if(data.state!=="available"&&data.state!=="weather_only"){
        const reasons={refresh_interrupted:"Попереднє оновлення перервано.",provider_throttle:"Метеосервіс обмежив частоту запитів.",provider_denied:"Метеосервіс відхилив запит.",provider_http_error:"Помилка відповіді метеосервісу.",provider_connection:"Не вдалося встановити з’єднання з метеосервісом.",provider_payload:"Некоректна відповідь метеосервісу.",cached_failure:"Попередній запит завершився помилкою.",no_future_hours:"У кеші немає майбутніх годин.",local_cache_io:"Сервер не може прочитати або записати кеш прогнозу.",invalid_cache_or_payload:"Кеш або відповідь метеосервісу некоректні."};
        const text=data.state==="not_configured"?"Потрібна серверна конфігурація метеосервісу. Для прогнозу виробітку додатково потрібні параметри PV.":data.state==="configuration_error"?"Перевірте конфігурацію прогнозу на сервері.":"Метеодані тимчасово недоступні.";
        body.appendChild(element("p","subtle",data.state==="not_configured"?"Прогноз очікує на налаштування. "+text:text));
        if(reasons[data.reason_code])body.appendChild(element("p","subtle",reasons[data.reason_code]));
        if(data.retry_at_utc)body.appendChild(element("p","subtle","Наступний дозволений запит: "+time(data.retry_at_utc)));
        loaded=false;return;
      }
      const lines=data.arrays.map(a=>({label:"Deye №"+a.slot,key:"pv_power",slot:Number(a.slot),forecast:true,points:a.hours.map(r=>({observed_at_utc:r.start_utc,value_decimal:r.kw,unit:"кВт"}))}));
      const times=lines.flatMap(l=>l.points.map(p=>Date.parse(p.observed_at_utc))).filter(Number.isFinite);
      if(times.length)add(body,element("strong","",number(data.estimated_kwh)+" кВт·год · "+data.common_hours+" спільних годин"),
        element("p","subtle","Оцінка потенціалу, не фактична генерація. Не враховує обмеження BMS, затінення, мережу та сніг поза заданим коефіцієнтом."),
        multiDeviceChart(lines,"кВт",Math.min(...times),Math.max(...times)),
        element("p","subtle","Метеодані: Open-Meteo · "+time(data.updated_at_utc)));
      else if(data.state==="weather_only")body.appendChild(element("p","subtle","Доступний прогноз погоди. Виробіток PV не оцінюється без даних опромінення та параметрів масивів."));
      const weather=data.weather,summary=weather?.summary;
      if(weather?.hours?.length&&summary){
        const panel=element("section","weather-analysis");
        add(panel,element("h3","","Аналіз погоди · наступні 48 годин"),
          element("p","subtle","Модельний прогноз, не вимірювання метеостанції. Температура, хмарність і вітер — на кінець години; опади та GTI — за попередню годину."));
        const stats=element("div","weather-stats"),coverage=summary.coverage||{};
        const shown=(n,unit)=>n==null?"—":pretty(Number(n),2)+" "+unit;
        for(const [label,value,unit,key] of [
          ["Мін. температура",summary.temperature_min_c,"°C","temperature_2m"],
          ["Макс. температура",summary.temperature_max_c,"°C","temperature_2m"],
          ["Середня хмарність",summary.cloud_mean_pct,"%","cloud_cover"],
          ["Макс. пориви",summary.gust_max_kmh,"км/год","wind_gusts_10m"],
          ["Опади",summary.precipitation_mm,"мм","precipitation"],
          ["Сніг",summary.snowfall_cm,"см","snowfall"],
          ["Опромінення PV 1",summary.gti_slot1_kwh_m2,"кВт·год/м²","global_tilted_irradiance"]]){
          const tile=element("div","weather-stat");add(tile,element("small","",label),element("strong","",shown(value,unit)),element("small","subtle",(coverage[key]??0)+" / 48 год"));stats.appendChild(tile);
        }
        panel.appendChild(stats);
        for(const [key,label,unit] of [["cloud_cover","Хмарність","%"],["temperature_2m","Температура повітря","°C"],["global_tilted_irradiance","Опромінення площини PV 1","Вт/м²"]]){
          const points=weather.hours.filter(h=>h[key]!=null).map(h=>({observed_at_utc:h.end_utc,value_decimal:h[key]}));
          if(points.length){panel.appendChild(element("h4","",label));panel.appendChild(multiDeviceChart([{label,key,slot:1,forecast:true,points}],unit,Date.parse(weather.hours[0].start_utc),Date.parse(weather.hours.at(-1).end_utc)));}
        }
        const details=element("details","weather-hourly"),table=element("table",""),head=element("tr","");
        details.appendChild(element("summary","","Погодинні метеодані"));
        const columns=[["temperature_2m","°C"],["cloud_cover","Хмари, %"],["precipitation","Опади, мм"],["snowfall","Сніг, см"],["wind_speed_10m","Вітер, км/год"],["wind_gusts_10m","Пориви, км/год"],["global_tilted_irradiance","GTI PV 1, Вт/м²"]];
        head.appendChild(element("th","","Кінець години · Київ"));
        for(const [,label] of columns)head.appendChild(element("th","",label));
        const thead=element("thead","");thead.appendChild(head);table.appendChild(thead);
        const tbody=element("tbody","");
        for(const h of weather.hours){const row=element("tr","");row.appendChild(element("td","",time(h.end_utc)));for(const [key] of columns)row.appendChild(element("td","",h[key]==null?"—":pretty(Number(h[key]),2)));tbody.appendChild(row);}
        table.appendChild(tbody);const scroll=element("div","weather-table-scroll");scroll.appendChild(table);details.appendChild(scroll);panel.appendChild(details);
        panel.appendChild(element("p","subtle","Сніг та опади можуть знизити виробіток; модель не визначає фактичне покриття панелей снігом. Архів MySQL не змінюється."));
        body.appendChild(panel);
      }
      const met=data.provider==="MET Norway";
      const credit=element("a","",met?"Метеодані: MET Norway · "+time(data.updated_at_utc):"Джерело Open-Meteo");credit.href=met?"https://api.met.no/":"https://open-meteo.com/";credit.target="_blank";credit.rel="noopener noreferrer";body.appendChild(credit);
      if(met){const license=element("a",""," · CC BY 4.0");license.href="https://creativecommons.org/licenses/by/4.0/";license.target="_blank";license.rel="noopener noreferrer";body.appendChild(license);body.appendChild(element("p","subtle","RAKURS: перерахунок одиниць та агрегування прогнозних даних; не продукт MET Norway."));}
    }catch(_error){if(current(cycle)&&revision===token)body.replaceChildren(createEmpty("Прогноз недоступний","Перевірте підключення метеосервісу."));loaded=false;}
  }
  box.addEventListener("toggle",refresh);retry.onclick=()=>{loaded=false;refresh();};
}
function renderWeatherStatus(cycle,host){
  const box=element("details","product-analytics weather-source-status"),body=element("div","");
  add(box,element("summary","","Стан джерел · повнота та актуальність"),body);host.appendChild(box);
  const labels={temperature_c:"Температура",humidity_pct:"Вологість",wind_ms:"Вітер",precipitation_mm:"Опади",ghi_wh_m2:"GHI",clear_wh_m2:"Clear-sky GHI",toa_wh_m2:"TOA",bhi_wh_m2:"BHI",dhi_wh_m2:"DHI",bni_wh_m2:"BNI",clear_bhi_wh_m2:"Clear-sky BHI",clear_dhi_wh_m2:"Clear-sky DHI",clear_bni_wh_m2:"Clear-sky BNI",reliability:"Надійність"};
  let rev=0;
  const date=v=>v?new Date(v).toLocaleString("uk-UA",{timeZone:"Europe/Kyiv"}):"—";
  async function refresh(){
    const token=++rev;if(!box.open||!current(cycle))return;
    body.replaceChildren(element("p","subtle","Перевірка локальних архівів…"));
    try{
      const data=await api("/weather/status");
      if(!current(cycle)||token!==rev||!box.open)return;
      clear(body);
      const states={complete:"Повний архів",partial:"Часткове покриття",available:"Доступний",expired:"Кеш застарів",error:"Помилка оновлення",not_imported:"Не імпортовано",no_data:"Немає даних",not_configured:"Не налаштовано",unavailable:"Недоступно"};
      const stats=element("div","weather-stats");
      for(const [key,name] of [["nasa","NASA POWER"],["cams","CAMS ADS"],["met","MET Norway"]]){
        const s=data[key]||{},tile=element("div","weather-stat");
        add(tile,element("small","",name),element("strong","",states[s.state]||"Недоступно"),element("small","subtle",key==="met"?(s.future_hours||0)+" год прогнозу · "+date(s.updated_at_utc):date(s.last_utc)+" · "+(s.rows??"—")+" год"));stats.appendChild(tile);
      }
      const pv=data.pv_forecast;
      if(pv){const tile=element("div","weather-stat"),providers={open_meteo_customer:"Open-Meteo",open_meteo_noncommercial:"Open-Meteo",noaa_gfs:"NOAA GFS"};
        add(tile,element("small","","Незалежний PV · "+(pv.provider||providers[pv.configured_provider]||pv.configured_provider||"провайдер не налаштований")),element("strong","",states[pv.state]||(pv.state==="stale_or_unavailable"?"Кеш застарів або недоступний":"Недоступно")),element("small","subtle",(pv.common_hours??0)+" спільних год · "+date(pv.updated_at_utc)+(pv.refresh_error?" · помилка останнього оновлення":"")));tile.dataset.pvCacheState=pv.state||"unavailable";stats.appendChild(tile);}
      add(body,stats,element("p","subtle","Час Europe/Kyiv. Статус зчитується з локальних архівів і кешу без зовнішнього запиту. Ціль NASA: метеодані UTC −3 доби, випромінювання UTC −8 діб; CAMS: UTC −1 доба. Це налаштування імпортерів, не гарантія публікації."));
      const jobs=data.jobs||{},runStates={running:"Виконується",complete:"Завершено",partial:"Частковий імпорт",failed:"Помилка",interrupted:"Ймовірно перервано",not_recorded:"Ще не зареєстровано",unavailable:"Недоступно"};
      const runs=element("div","weather-stats");
      for(const [key,label] of [["nasa_daily","NASA · 35 діб"],["nasa_weekly","NASA · 180 діб"],["cams_daily","CAMS · щоденне"]]){
        const r=jobs[key]||{},tile=element("div","weather-stat");
        const state=runStates[r.state]||"Немає квитанції";
        add(tile,element("small","",label),element("strong","",state+(r.overdue?" · прострочено":"")),element("small","subtle",date(r.finished_at_utc||r.started_at_utc)));
        runs.appendChild(tile);
      }
      add(body,element("h3","","Останні запуски імпорту"),runs,element("p","subtle","Квитанції створюються новою версією імпортерів. Відсутність квитанції не доводить відсутність таймера. Помилка або тривалий незавершений запуск потребують перевірки адміністратором."));
      for(const [key,name] of [["nasa","NASA POWER"],["cams","CAMS ADS"]]){
        const s=data[key];if(!s?.fields?.length)continue;
        add(body,element("h3","",name+" · мітки часу: "+s.rows+" / "+s.expected_hours),element("p","subtle","Ціль: "+date(s.target_utc)+" · відсутні часові мітки: "+s.missing_hours+" · повнота рахується окремо для кожного параметра нижче"));
        const lacking=s.fields.filter(f=>Number(f.missing)>0);
        if(lacking.length)add(body,element("p","weather-source-warning","Увага: "+lacking.map(f=>(labels[f.field]||f.field)+" — немає "+f.missing+" год, останній запис "+date(f.latest_utc)).join("; ")+". Це не збій відображення: дані не надійшли від джерела."));
        if(s.reliability)add(body,element("p","subtle","Придатні години (reliability > 0): "+s.reliability.usable_hours+" · нижче 1: "+s.reliability.below_one_hours));
        const table=element("table",""),head=element("thead",""),row=element("tr",""),rows=element("tbody","");
        for(const v of ["Параметр","Повнота","Пропуски","Останній запис","Ціль поля","Відставання, год"])row.appendChild(element("th","",v));head.appendChild(row);
        for(const f of s.fields){const tr=element("tr","");for(const v of [labels[f.field]||f.field,pretty(f.coverage_pct,2)+"%",String(f.missing),date(f.latest_utc),date(f.target_utc||s.target_utc),String(f.hours_behind_target??"—")])tr.appendChild(element("td","",v));rows.appendChild(tr);}
        add(table,head,rows);const wrap=element("div","weather-table-scroll");wrap.appendChild(table);body.appendChild(wrap);
        const detail=element("details","");detail.appendChild(element("summary","","Пропуски за останні 90 діб UTC"));
        const incomplete=s.days.filter(d=>d.rows!==24||Object.values(d.fields).some(v=>v!==24));
        if(!incomplete.length)detail.appendChild(element("p","subtle","Усі години наявні."));
        else for(const d of incomplete)detail.appendChild(element("p","subtle",d.date+" · "+Object.entries(d.fields).filter(([,v])=>v!==24).map(([k,v])=>(labels[k]||k)+": "+v+"/24").join(" · ")));
        body.appendChild(detail);
        if(Array.isArray(s.recent_meteorology_days)&&s.recent_meteorology_days.length){
          const recent=element("details","");
          recent.appendChild(element("summary","","Новіші метеодані NASA · окрема ціль"));
          for(const d of s.recent_meteorology_days)recent.appendChild(element("p","subtle",d.date+" · "+(d.expected_fields||[]).map(k=>(labels[k]||k)+": "+(d.fields?.[k]??0)+"/24").join(" · ")));
          body.appendChild(recent);
        }
      }
    }catch(_){if(current(cycle)&&token===rev)body.replaceChildren(createEmpty("Діагностика недоступна","Повторіть відкриття розділу."));}
  }
  box.addEventListener("toggle",()=>{if(box.open)refresh();else rev++;});
}
// Exact local archive export, with native units and distinct full/partial values.
function weatherArchiveCsvButton(data,kind,period,date){
  const button=element("button","rv7-range","Експорт CSV");button.type="button";
  button.onclick=()=>{
    const rows=[["period","selected_date","source","start_utc","end_utc","local_label","expected_hours","field","unit","covered_hours","complete_value","available_value"]];
    const row=(b,source,field,unit,expected,covered,full,available)=>rows.push([period,date,source,b.start,b.end,b.label,expected,field,unit,covered,full,available]);
    const fields=[["temperature_c","degC"],["humidity_pct","%"],["wind_ms","m/s"],["precipitation_mm","mm"],["ghi_wh_m2","Wh/m2"],["clear_wh_m2","Wh/m2"]];
    for(const b of data.buckets||[]){
      if(kind==="nasa"){
        for(const [field,unit] of fields)row(b,"NASA POWER",field,unit,b.expected_hours,b.coverage?.[field],b[field],b.available_values?.[field]??b[field]);
      }else{
        for(const [key,source] of [["nasa","NASA POWER"],["cams","CAMS"],["selected","NASA+CAMS (NASA priority)"]]){
          const r=b[key];if(!r)continue;
          for(const field of ["ghi_wh_m2","clear_wh_m2"])row(b,source,field,"Wh/m2",r.expected_hours,r.hours,r[field],r.available_values?.[field]??r[field]);
          if(key==="cams"){
            const full=r.hours===r.expected_hours&&r.hours>0;
            // GHI and clear-sky GHI are already exported from the top-level solar summary.
            for(const [field,value] of Object.entries(r.components||{})){
              if(field==="ghi_wh_m2"||field==="clear_wh_m2")continue;
              row(b,source,field,"Wh/m2",r.expected_hours,r.hours,full?value:null,value);
            }
            for(const [field,unit,value] of [["reliability_mean","fraction",r.reliability_mean],["reliability_below_one","hours",r.reliability_below_one]])row(b,source,field,unit,r.expected_hours,r.hours,full?value:null,r.hours>0?value:null);
          }
          if(key==="selected")for(const [provider,count] of Object.entries(r.source_hours||{}))row(b,source,"source_hours_"+provider,"hours",r.expected_hours,r.hours,null,count);
        }
      }
    }
    const csv=rows.map(r=>r.map(v=>'"'+String(v??"").replace(/"/g,'""')+'"').join(",")).join("\r\n")+"\r\n";
    const url=URL.createObjectURL(new Blob(["\uFEFF",csv],{type:"text/csv;charset=utf-8"})),link=element("a","","");
    link.href=url;link.download="rakurs-weather-"+kind+"-"+period+"-"+date+".csv";
    document.body.appendChild(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);
  };
  return button;
}
// UTC calendar progress is independent of provider publication/coverage.
function weatherCalendarCell(b,now){
  const start=Date.parse(b.start),end=Date.parse(b.end),expected=(end-start)/3600000;
  if(!Number.isFinite(expected)||expected<=0)return element("td","","—");
  const completed=Math.max(0,Math.min(expected,Math.floor((now-start)/3600000)));
  const state=now<start?"future":now<end?"ongoing":"elapsed";
  const cell=element("td","",state==="future"?"Майбутній":state==="ongoing"?"Триває · "+completed+" / "+expected+" год":"Завершений · "+expected+" год");
  cell.dataset.calendarState=state;cell.dataset.completedHours=String(completed);cell.dataset.expectedHours=String(expected);
  return cell;
}
function weatherCalendarNote(buckets,now){
  let expected=0,completed=0;
  for(const b of buckets){
    const start=Date.parse(b.start),hours=(Date.parse(b.end)-start)/3600000;
    if(!Number.isFinite(hours)||hours<=0)continue;
    expected+=hours;completed+=Math.max(0,Math.min(hours,Math.floor((now-start)/3600000)));
  }
  const note=element("p","subtle","Календар: завершено "+completed+" / "+expected+" год; ще не завершено "+(expected-completed)+" год. Це час за годинником браузера, не гарантія публікації джерел.");
  note.dataset.weatherCalendar="";note.dataset.completedHours=String(completed);note.dataset.expectedHours=String(expected);return note;
}
// Every weather chart uses the same half-open calendar grid, including null
// buckets. Automatic Y scale is independent of the shared UTC cursor/zoom.
function weatherIntervalChart(key,title,lines,unit,buckets,zero=false){
  const first=Date.parse(buckets[0]?.start),fullEnd=Date.parse(buckets.at(-1)?.end);
  // A running month would leave a quarter of the axis empty: stop at the later of the last data bucket and "now".
  let dataEnd=first;for(const b of buckets)if(lines.some(l=>l.points.some(p=>p.observed_at_utc===b.start&&p.value_decimal!=null)))dataEnd=Math.max(dataEnd,Date.parse(b.end));
  const last=Number.isFinite(fullEnd)?Math.min(fullEnd,Math.max(dataEnd,Date.now())):fullEnd;
  const byStart=new Map(buckets.map(b=>[b.start,b]));
  const normalized=lines.map(l=>({...l,points:l.points.map(p=>{
    const b=byStart.get(p.observed_at_utc);
    return {...p,interval_start_utc:b?.start,interval_end_utc:b?.end,source_kind:"weather_archive_interval"};
  })}));
  const A=productCharts(),selected=A?.getCursor(),at=normalized[0]?.points.find(p=>A?.canonical(p.observed_at_utc)===selected);
  const graph=makeProductChart({label:title+" · календарні інтервали",lines:normalized,unit,start:first,end:last,calendarIntervals:true,zero,zoom:true,sync:true,
    initialStamp:at?selected:buckets.findLast(b=>Date.parse(b.end)<=Date.now())?.start||buckets[0]?.start,
    preserveEmptySelection:true});
  const host=element("div","product-chart-interactive product-overlay-chart");
  host.dataset.weatherChart=key;
  if(graph)host.appendChild(graph);else host.appendChild(createEmpty("Графік недоступний","Значення доступні в таблиці погодного архіву."));
  if(!lines.some(l=>l.points.some(p=>p.value_decimal!=null)))host.appendChild(element("p","subtle","Немає повних значень за вибраний період; пропуски не замінено нулями."));
  return host;
}
// Shared archive selection; hidden panes only read when activated.
function weatherArchiveContext(day){
  let selected={day:day(),period:"month"};
  const controls=[];
  return {
    bind(date,period){date.value=selected.day;period.value=selected.period;controls.push({date,period});},
    select(date,period){
      if(!/^\d{4}-\d{2}-\d{2}$/.test(date.value)||!["day","month","year"].includes(period.value))return;
      selected={day:date.value,period:period.value};
      for(const c of controls){c.date.value=selected.day;c.period.value=selected.period;}
    }
  };
}
// Screening only: no precipitation phase, panel temperature or snow depth.
function weatherRiskPanel(data,mode){
  const box=element("section","weather-comparison");box.dataset.weatherRisk=mode;
  box.appendChild(element("h3","","Метеорологічні умови обмерзання та снігу"));
  if(mode!=="day"){
    box.appendChild(element("p","subtle","Оберіть добу: місячні та річні агрегати не дозволяють оцінити одночасність погодинних умов."));
    return box;
  }
  const valid=v=>typeof v==="number"&&Number.isFinite(v);
  const records=(data.buckets||[]).map(b=>{
    const one=b.expected_hours===1&&Date.parse(b.end)-Date.parse(b.start)===3600000;
    const t=b.temperature_c,rh=b.humidity_pct,p=b.precipitation_mm;
    const cold=one&&valid(t)&&valid(p)?t<=1&&p>0:null;
    const ice=one&&valid(t)&&valid(rh)&&valid(p)?t<=0&&(rh>=90||p>0):null;
    return {b,cold,ice};
  });
  const stats=element("div","weather-stats");
  for(const [key,label] of [["ice","Можливі умови обмерзання"],["cold","Холодні опади · можливий сніг"]]){
    const known=records.filter(r=>r[key]!==null),flagged=known.filter(r=>r[key]).length;
    const tile=element("div","weather-risk-stat");tile.dataset.riskKind=key;
    tile.dataset.riskKnown=String(known.length);tile.dataset.riskFlagged=String(flagged);
    add(tile,element("small","",label),element("strong","",known.length?flagged+" год":"—"),
      element("small","subtle","Оцінено "+known.length+" / "+records.length+" год; невідомо "+(records.length-known.length)+" год"));
    stats.appendChild(tile);
  }
  const details=element("details","weather-risk-table"),table=element("table",""),thead=element("thead",""),head=element("tr",""),tbody=element("tbody",""),scroll=element("div","weather-table-scroll");
  details.appendChild(element("summary","","Погодинні індикатори ризику"));
  for(const label of ["Інтервал · Київ","Обмерзання","Холодні опади"])head.appendChild(element("th","",label));
  thead.appendChild(head);table.appendChild(thead);
  const label=v=>v===null?"Невідомо":v?"Можливі умови":"Критерій не спрацював";
  for(const r of records){const row=element("tr","");row.dataset.riskStart=r.b.start;row.dataset.riskIce=r.ice===null?"unknown":r.ice?"possible":"not_triggered";row.dataset.riskCold=r.cold===null?"unknown":r.cold?"possible":"not_triggered";add(row,element("td","",r.b.label),element("td","",label(r.ice)),element("td","",label(r.cold)));tbody.appendChild(row);}
  table.appendChild(tbody);scroll.appendChild(table);details.appendChild(scroll);
  add(box,stats,element("p","subtle","Евристичний скринінг NASA POWER: обмерзання — T ≤ 0 °C і (RH ≥ 90 % або опади > 0); холодні опади — T ≤ 1 °C та опади > 0. Відсутність спрацювання не гарантує відсутності льоду. Фаза опадів, температура поверхні панелей і товщина снігу невідомі; це не вимірювання та не команда керування."),details);
  return box;
}
function renderWeatherHistory(cycle,host=main,archiveDay=()=>sharedDay(Date.now()),context=weatherArchiveContext(archiveDay)){
  const box=element("details","product-analytics product-weather-history");
  const tools=element("div","product-analytics-controls"),body=element("div","");
  box.appendChild(element("summary","","Історична погода та сонячне опромінення · NASA POWER"));
  const period=settingsField(tools,"Період погодного архіву","month","select",[["day","Доба"],["month","Місяць"],["year","Рік"]]);
  const date=settingsField(tools,"Дата погодного архіву",archiveDay(),"date");date.min="2025-01-01";
  const button=element("button","rv7-range","Показати");button.type="button";
  const sync=element("button","rv7-range","Дата енергетичного архіву");sync.type="button";
  add(tools,button,sync);add(box,tools,body);host.appendChild(box);
  let revision=0;
  let loaded=null;
  context.bind(date,period);
  async function refresh(force=true){
    if(!box.open||host.hidden||!current(cycle)||!/^\d{4}-\d{2}-\d{2}$/.test(date.value))return;
    context.select(date,period);
    const mode=period.value||"month",day=date.value;
    const key=mode+"|"+day;if(!force&&loaded===key)return;
    const token=++revision;loaded=null;
    body.replaceChildren(element("p","subtle","Читання локального архіву…"));
    try{
      const query=new URLSearchParams({period:mode,date:day});
      const data=await api("/weather/history?"+query);
      if(!current(cycle)||token!==revision||!box.open||host.hidden||date.value!==day||period.value!==mode)return;
      loaded=key;clear(body);
      if(data.state!=="available"){
        body.appendChild(createEmpty(data.state==="not_imported"?"Архів ще не завантажено":"Метеодані відсутні",data.state==="not_imported"?"Потрібен імпорт NASA POWER адміністратором.":"Виберіть інший період; сонячні дані публікуються із затримкою."));
        return;
      }
      add(body,element("p","subtle","NASA POWER · супутникові та модельні дані; опромінення горизонтальної поверхні, не площини панелей. Календар Europe/Kyiv."),
        element("small","subtle","Завантажено: "+time(data.imported_at_utc)));
      const fields=[["ghi_wh_m2","Опромінення","кВт·год/м²",.001],["clear_wh_m2","Безхмарне опромінення","кВт·год/м²",.001],["temperature_c","Середня температура","°C",1],["humidity_pct","Середня вологість","%",1],["wind_ms","Середня швидкість вітру","м/с",1],["precipitation_mm","Опади","мм",1]];
      const fmt=(val,f)=>val==null?"—":pretty(Number(val)*f,2);
      const stats=element("div","weather-stats");
      for(const [key,label,unit,factor] of fields){
        const item=element("div","weather-stat"),s=data.summary;
        const value=s[key],partial=value==null?s.available_values?.[key]:null,shown=value??partial;
        add(item,element("small","",label),element("strong","",fmt(shown,factor)+(shown==null?"":" "+unit)),
          element("small","subtle",(s.coverage?.[key]??0)+" / "+s.expected_hours+" год"+(partial!=null?" · лише наявні години":value==null?" · немає повного підсумку":" · повний період")));
        if(data.field_extent?.[key]?.last_utc)item.appendChild(element("small","subtle","Остання година в архіві: "+time(data.field_extent[key].last_utc)));
        stats.appendChild(item);
      }
      add(body,stats,weatherArchiveCsvButton(data,"nasa",mode,day),weatherRiskPanel(data,mode));
      const matched=data.summary?.matched_solar;
      if(matched?.hours>0){
        const comparison=element("section","weather-comparison");
        comparison.appendChild(element("h3","","Сонячний ресурс · спільні години"));
        const tiles=element("div","weather-stats");
        for(const [label,value] of [["Горизонтальне опромінення",fmt(matched.ghi_wh_m2,.001)+" кВт·год/м²"],["Безхмарне опромінення",fmt(matched.clear_wh_m2,.001)+" кВт·год/м²"],["Частка від безхмарного рівня",matched.ratio_pct==null?"—":fmt(matched.ratio_pct,1)+" %"]]){
          const item=element("div","weather-stat");add(item,element("small","",label),element("strong","",value));tiles.appendChild(item);
        }
        add(comparison,tiles,element("p","subtle",matched.hours+" / "+data.summary.expected_hours+" спільних годин. Це співвідношення горизонтального опромінення, не втрати PV і не частка хмарності."));
        body.appendChild(comparison);
      }
      const buckets=data.buckets||[],now=Date.now();
      body.appendChild(weatherCalendarNote(buckets,now));
      const charts=[["Сонячне опромінення",["ghi_wh_m2","clear_wh_m2"]],["Температура",["temperature_c"]],["Вологість",["humidity_pct"]],["Вітер",["wind_ms"]],["Опади",["precipitation_mm"]]];
      for(const [label,keys] of charts){
        const lines=keys.map(key=>{const [,name,,factor]=fields.find(f=>f[0]===key);return {label:name,key,slot:1,color:solarColor({ghi_wh_m2:"beam",clear_wh_m2:"reflected",temperature_c:"temperature",humidity_pct:"humidity",wind_ms:"wind",precipitation_mm:"rain"}[key]),dashed:key==="clear_wh_m2",forecast:false,points:buckets.map(b=>({observed_at_utc:b.start,value_decimal:b[key]==null?null:Number(b[key])*factor}))};});
        const unit=fields.find(f=>f[0]===keys[0])[2];
        add(body,element("h3","",label),weatherIntervalChart(keys[0],label,lines,unit,buckets,["ghi_wh_m2","wind_ms","precipitation_mm"].includes(keys[0])));
      }
      const details=element("details","weather-hourly"),table=element("table",""),head=element("tr","");
      details.appendChild(element("summary","","Таблиця погодного архіву"));
      add(head,element("th","","Інтервал · Київ"),element("th","","Календар"));
      for(const [,label,unit] of fields)head.appendChild(element("th","",label+", "+unit));
      const thead=element("thead","");thead.appendChild(head);table.appendChild(thead);
      const tbody=element("tbody","");
      for(const b of buckets){const row=element("tr","");add(row,element("td","",b.label),weatherCalendarCell(b,now));for(const [key,,,factor] of fields){const partial=b[key]==null&&b.available_values?.[key]!=null,cell=element("td","",fmt(b[key]??b.available_values?.[key],factor)+(partial?" *":""));cell.title=(b.coverage?.[key]??0)+" / "+b.expected_hours+" год"+(partial?" · лише наявні години":"");row.appendChild(cell);}tbody.appendChild(row);}
      table.appendChild(tbody);const scroll=element("div","weather-table-scroll");scroll.appendChild(table);details.appendChild(scroll);details.appendChild(element("p","subtle","* Підсумок тільки за наявними годинами. Графіки залишають пропуски для неповних інтервалів."));body.appendChild(details);
      const credit=element("a","","Дані NASA POWER");credit.href="https://power.larc.nasa.gov/";credit.target="_blank";credit.rel="noopener noreferrer";body.appendChild(credit);
      // Counter comparison is strictly interval-aligned; no PV efficiency inferred.
      try{
        const energy=await api("/energy/profile?"+query);
        if(!current(cycle)||token!==revision||date.value!==day||period.value!==mode)return;
        const map=new Map((energy.buckets||[]).map(b=>[Date.parse(b.start)+"|"+Date.parse(b.end),b]));
        const pairs=buckets.flatMap(b=>{const e=map.get(Date.parse(b.start)+"|"+Date.parse(b.end)),r=e&&productCharts()?.energyReading(e,"pv");return b.ghi_wh_m2!=null&&r?.status==="full"&&r.value!=null?[{b,pv:r.value}]:[];});
        const compare=element("section","weather-comparison");compare.appendChild(element("h3","","Опромінення та збережена генерація"));
        compare.appendChild(element("p","subtle","Спільні повні інтервали: "+pairs.length+" / "+buckets.length+". Порівняння генерації з сонячним ресурсом не є вимірюванням ККД."));
        if(pairs.length){
          const paired=element("div","weather-stats");
          for(const [label,value] of [["Опромінення",pretty(pairs.reduce((s,p)=>s+p.b.ghi_wh_m2,0)/1000,2)+" кВт·год/м²"],["Генерація двох Deye",pretty(pairs.reduce((s,p)=>s+p.pv,0),2)+" кВт·год"]]){const item=element("div","weather-stat");add(item,element("small","",label),element("strong","",value));paired.appendChild(item);}
          compare.appendChild(paired);
          const matchedByStart=new Map(pairs.map(p=>[p.b.start,p.pv]));
          compare.appendChild(weatherIntervalChart("pv_energy","Збережена генерація",[{label:"PV обидва Deye",key:"pv_power",slot:1,points:buckets.map(b=>({observed_at_utc:b.start,value_decimal:matchedByStart.get(b.start)??null}))}],"кВт·год",buckets,true));
        }
        body.appendChild(compare);
      }catch(_error){if(current(cycle)&&token===revision)body.appendChild(element("p","subtle","Порівняння з лічильниками недоступне."));}
    }catch(_error){if(current(cycle)&&token===revision)body.replaceChildren(createEmpty("Архів недоступний","Повторіть читання."));}
  }
  const change=()=>{context.select(date,period);refresh();};
  host.refreshWeatherArchive=()=>refresh(false);
  box.addEventListener("toggle",()=>{if(box.open)refresh();});button.onclick=change;period.onchange=change;date.onchange=change;sync.onclick=()=>{date.value=archiveDay();change();};
}
function renderCamsAnalysis(cycle,host=main,archiveDay=()=>sharedDay(Date.now()),context=weatherArchiveContext(archiveDay)){
  const box=element("details","product-analytics product-cams-history");
  const tools=element("div","product-analytics-controls"),body=element("div","");
  box.appendChild(element("summary","","Сонячний ресурс · CAMS та NASA POWER"));
  const period=settingsField(tools,"Період сонячного ресурсу","month","select",[["day","Доба"],["month","Місяць"],["year","Рік"]]);
  const date=settingsField(tools,"Дата сонячного ресурсу",archiveDay(),"date");date.min="2025-01-01";
  const sync=element("button","rv7-range","Дата енергетичного архіву");sync.type="button";
  tools.appendChild(sync);add(box,tools,body);host.appendChild(box);
  let rev=0;
  const fmt=(v,f=.001)=>v==null?"—":pretty(Number(v)*f,2);
  let loaded=null;
  context.bind(date,period);
  async function refresh(force=true){
    if(!box.open||host.hidden||!current(cycle)||!/^\d{4}-\d{2}-\d{2}$/.test(date.value))return;
    context.select(date,period);
    const mode=period.value,day=date.value;
    const key=mode+"|"+day;if(!force&&loaded===key)return;
    const token=++rev;loaded=null;
    body.replaceChildren(element("p","subtle","Читання сонячного архіву…"));
    try{
      const data=await api("/weather/solar?"+new URLSearchParams({period:mode,date:day}));
      if(!current(cycle)||token!==rev||!box.open||host.hidden||date.value!==day||period.value!==mode)return;
      loaded=key;clear(body);
      if(data.state!=="available"){body.appendChild(createEmpty("Сонячний архів",data.state==="not_imported"?"Потрібен імпорт CAMS CSV адміністратором.":"Немає доступних даних за цей період."));return;}
      const s=data.summary,stats=element("div","weather-stats");
      function tile(label,value,coverage){const node=element("div","weather-stat");add(node,element("small","",label),element("strong","",value),element("small","subtle",coverage));stats.appendChild(node);}
      for(const [key,label] of [["nasa","NASA POWER"],["cams","CAMS"],["selected","Доповнений ряд"]]){
        const x=s[key];tile(label+" · GHI",fmt(x.available_values.ghi_wh_m2)+" кВт·год/м²",x.hours+" / "+x.expected_hours+" год"+(x.hours!==x.expected_hours?" · частково":""));
      }
      tile("Середня надійність CAMS",fmt(s.cams.reliability_mean,100)+" %",s.cams.reliability_below_one+" год із коефіцієнтом < 1");
      tile("CAMS − NASA",fmt(s.overlap.cams_minus_nasa_pct,1)+(s.overlap.cams_minus_nasa_pct==null?"":" %"),s.overlap.hours+" спільних годин");
      add(body,element("p","subtle","Доповнений ряд: NASA "+s.selected.source_hours.nasa+" год, CAMS "+s.selected.source_hours.cams+" год. Пріоритет NASA; GHI і безхмарне GHI завжди з одного джерела. Це модельне горизонтальне опромінення."),stats);
      if(!s.selected.source_hours.nasa)add(body,element("p","weather-source-warning","NASA POWER не має випромінювання (GHI) за цей період: ряд складається лише з CAMS. Стан імпорту — «Погода → Стан джерел»."));
      body.appendChild(weatherArchiveCsvButton(data,"cams",mode,day));
      const b=data.buckets,now=Date.now();
      body.appendChild(weatherCalendarNote(b,now));
      for(const [key,title,series] of [["ghi","Порівняння горизонтального опромінення",[["nasa","NASA"],["cams","CAMS"],["selected","Доповнений ряд"]]],["clear","Безхмарне опромінення",[["nasa","NASA"],["cams","CAMS"]]]]){
        const allLines=series.map(([source,label],i)=>({label,key:"pv_power",slot:i+1,color:solarColor(source),dashed:source!=="cams",points:b.map(x=>({observed_at_utc:x.start,value_decimal:x[source][key+"_wh_m2"]==null?null:x[source][key+"_wh_m2"]/1000}))}));
        let lines=allLines.some(l=>l.points.some(p=>p.value_decimal!=null))?allLines.filter(l=>l.points.some(p=>p.value_decimal!=null)):allLines;
        // The supplemented series equals its only source when NASA has no data: draw it once.
        const merged=lines.find(l=>l.label==="Доповнений ряд"),others=lines.filter(l=>l!==merged);
        if(merged&&others.length===1&&merged.points.every((p,i)=>p.value_decimal===others[0].points[i]?.value_decimal))lines=others;
        add(body,element("h3","",title),weatherIntervalChart("cams_"+key,title,lines,"кВт·год/м²",b,true));
      }
      const componentLines=[["bhi_wh_m2","Пряме горизонтальне"],["dhi_wh_m2","Розсіяне"],["bni_wh_m2","Пряме нормальне"]].map(([k,label],i)=>({label,key:"pv_power",slot:i+1,color:solarColor(["beam","diffuse","normal"][i]),dashed:i===2,points:b.map(x=>({observed_at_utc:x.start,value_decimal:x.cams.hours===x.cams.expected_hours&&x.cams.components[k]!=null?x.cams.components[k]/1000:null}))}));
      add(body,element("h3","","Компоненти CAMS"),weatherIntervalChart("cams_components","Компоненти CAMS",componentLines,"кВт·год/м²",b,true));
      const table=element("table",""),head=element("tr",""),thead=element("thead",""),tbody=element("tbody",""),details=element("details","weather-hourly"),scroll=element("div","weather-table-scroll");
      details.appendChild(element("summary","","Таблиця джерел · кВт·год/м²"));
      for(const name of ["Інтервал","Календар","NASA GHI","CAMS GHI","Доповнений GHI","Покриття NASA, год","Покриття CAMS, год","Доповнений ряд · NASA, год","Доповнений ряд · CAMS, год","Надійність CAMS"])head.appendChild(element("th","",name));
      thead.appendChild(head);table.appendChild(thead);
      for(const x of b){
        const row=element("tr","");add(row,element("td","",x.label),weatherCalendarCell(x,now));
        for(const k of ["nasa","cams","selected"]){
          const r=x[k],cell=element("td","",fmt(r.available_values.ghi_wh_m2)+(r.hours>0&&r.hours<r.expected_hours?" *":""));
          cell.title=r.hours+" / "+r.expected_hours+" год";row.appendChild(cell);
        }
        for(const [key,value] of [["nasaArchive",x.nasa.hours],["camsArchive",x.cams.hours],["nasaSelected",x.selected.source_hours.nasa],["camsSelected",x.selected.source_hours.cams]]){
          const cell=element("td","",String(value));cell.dataset.weatherCoverage=key;row.appendChild(cell);
        }
        row.appendChild(element("td","",fmt(x.cams.reliability_mean,100)+(x.cams.reliability_mean==null?"":" %")));tbody.appendChild(row);
      }
      table.appendChild(tbody);scroll.appendChild(table);add(details,scroll,element("p","subtle","* Лише наявні години. Покриття архівів може перекриватися; внески джерел у доповнений ряд не перекриваються. Графіки використовують повні інтервали."));body.appendChild(details);
      const credit=element("a","","Copernicus CAMS · Radiation Service v4.6");credit.href="https://ads.atmosphere.copernicus.eu/datasets/cams-solar-radiation-timeseries";credit.target="_blank";credit.rel="noopener noreferrer";body.appendChild(credit);
      body.appendChild(element("p","subtle","Період CAMS (UTC): "+data.first_utc+" — "+data.end_utc+" · розрахунки та агрегування RAKURS."));
    }catch(_error){if(current(cycle)&&token===rev)body.replaceChildren(createEmpty("Сонячний архів недоступний","Повторіть читання."));}
  }
  const change=()=>{context.select(date,period);refresh();};
  host.refreshWeatherArchive=()=>refresh(false);
  box.addEventListener("toggle",()=>{if(box.open)refresh();});period.onchange=change;date.onchange=change;sync.onclick=()=>{date.value=archiveDay();change();};
}
function tiltYieldChart(arrays,geometry=false){
  const ns="http://www.w3.org/2000/svg",wrap=element("div","solar-tilt-chart"),svg=document.createElementNS(ns,"svg");
  svg.setAttribute("viewBox","0 0 640 210");svg.setAttribute("role","img");svg.setAttribute("aria-label","Питомий виробіток залежно від кута нахилу");
  function draw(tag,attrs,label){const node=document.createElementNS(ns,tag);for(const [key,value] of Object.entries(attrs))node.setAttribute(key,String(value));if(label!=null)node.textContent=label;svg.appendChild(node);return node;}
  const values=arrays.flatMap(a=>a.candidates.map(c=>c.specific_kwh_kwp)).filter(v=>v!=null&&Number.isFinite(v));
  const max=Math.max(1,...values),angleMax=Math.max(90,Math.ceil(Math.max(0,...arrays.flatMap(a=>a.candidates.map(c=>c.tilt)))/15)*15),x=t=>54+t*563/angleMax,y=v=>174-v/max*142;
  for(let i=0;i<=4;i++){const v=max*i/4;draw("line",{x1:54,x2:617,y1:y(v),y2:y(v),stroke:"currentColor",opacity:.16});draw("text",{x:48,y:y(v)+4,"text-anchor":"end",fill:"currentColor","font-size":11},pretty(v,1));}
  for(let t=0;t<=angleMax;t+=15)draw("text",{x:x(t),y:192,"text-anchor":"middle",fill:"currentColor","font-size":11},t+"°");
  draw("text",{x:54,y:17,fill:"currentColor","font-size":12},"кВт·год/кВтₚ");
  for(const a of arrays){
    const color=solarColor(a.slot===1?"deye1":"deye2"),cs=a.candidates.filter(c=>c.specific_kwh_kwp!=null);
    draw("polyline",{points:cs.map(c=>x(c.tilt)+","+y(c.specific_kwh_kwp)).join(" "),fill:"none",stroke:color,"stroke-width":2.8,"stroke-dasharray":a.slot===2?"6 4":"none"});
    for(const c of cs){const dot=draw("circle",{cx:x(c.tilt),cy:y(c.specific_kwh_kwp),r:a.best_tilts.includes(c.tilt)?4:2,fill:color});const tip=document.createElementNS(ns,"title");tip.textContent=(geometry?"Масив ":"Deye №")+a.slot+" · "+c.tilt+"° · "+pretty(c.specific_kwh_kwp,2)+" кВт·год/кВтₚ";dot.appendChild(tip);}
  }
  add(wrap,element("h3","","Виробіток залежно від нахилу"),svg,element("p","subtle",geometry?"Масив 1 — суцільна охриста; масив 2 — штрихова синя.":"Deye №1 — суцільна охриста; Deye №2 — штрихова синя. Точні значення в таблицях нижче."));return wrap;
}
// Present the exact server-selected recurring schedule; do not optimize in the browser.
function seasonalCalendar(slot,plans,months,scenario){
  const box=element("section","solar-season-calendar"),form=element("div","product-analytics-controls"),out=element("div",""),ns="http://www.w3.org/2000/svg";
  const label=p=>p.max_changes===0?"Фіксована":p.max_changes===12?"Щомісячна":"До "+p.max_changes+" змін";
  const preferred=plans.find(p=>p.max_changes===2)||plans[0];
  const choice=settingsField(form,"PV"+slot+" · стратегія",String(preferred.max_changes),"select",plans.map(p=>[String(p.max_changes),label(p)]));
  choice.setAttribute("aria-label","PV"+slot+" · стратегія");
  add(box,element("h4","","PV"+slot+" · календар нахилу"),form,out);
  const draw=()=>{
    const p=plans.find(p=>String(p.max_changes)===choice.value);
    if(!p||!Array.isArray(p.tilts)||p.tilts.length!==12||p.tilts.some(t=>!Number.isFinite(t)||t<0||t>180||(scenario?.tilt_bounds&&(t<scenario.tilt_bounds.min||t>scenario.tilt_bounds.max)))){out.replaceChildren(createEmpty("Календар недоступний","Некоректні дані стратегії."));return;}
    const color=solarColor(slot===1?"deye1":"deye2"),stats=element("div","weather-stats"),svg=document.createElementNS(ns,"svg"),monthText=element("p","subtle");
    const tile=(name,value)=>{const t=element("div","weather-stat");add(t,element("small","",name),element("strong","",value));stats.appendChild(t);};
    const fmt=v=>Number.isFinite(v)?pretty(v,2):"—";
    tile("Питомий виробіток",fmt(p.specific_kwh_kwp)+" кВт·год/кВтₚ");
    tile("Приріст до бази",p.gain_pct==null?"—":fmt(p.gain_pct)+"%");
    tile("Змін протягом циклу",String(p.changes));
    if(Number.isFinite(scenario?.kwp)&&scenario.kwp>0&&Number.isFinite(p.specific_kwh_kwp))tile("Сценарний виробіток",fmt(p.specific_kwh_kwp*scenario.kwp)+" кВт·год");
    svg.setAttribute("viewBox","0 0 600 225");svg.setAttribute("width","100%");svg.setAttribute("role","img");svg.setAttribute("aria-label","PV"+slot+" · календар нахилів за місяцями");
    const node=(tag,attrs,txt)=>{const n=document.createElementNS(ns,tag);for(const [k,v] of Object.entries(attrs))n.setAttribute(k,String(v));if(txt!=null)n.textContent=txt;svg.appendChild(n);return n;};
    const angleMax=Math.max(90,Math.ceil(Math.max(...p.tilts)/15)*15),y=t=>180-t*144/angleMax;
    for(let t=0;t<=angleMax;t+=15){node("line",{x1:36,x2:592,y1:y(t),y2:y(t),stroke:"currentColor",opacity:.14});node("text",{x:29,y:y(t)+4,"text-anchor":"end","font-size":11,fill:"currentColor"},t+"°");}
    for(const [i,t] of p.tilts.entries()){
      const x=43+i*46,change=t!==p.tilts[(i+11)%12],rect=node("rect",{x,y:y(t),width:36,height:Math.max(1,180-y(t)),rx:3,fill:color,opacity:.8});
      const tip=document.createElementNS(ns,"title");tip.textContent=months[i]+": "+t+"°"+(change?" · зміна нахилу":"");rect.appendChild(tip);
      node("text",{x:x+18,y:y(t)-7,"text-anchor":"middle","font-size":12,fill:"currentColor"},t+"°");
      node("text",{x:x+18,y:198,"text-anchor":"middle","font-size":10,fill:"currentColor"},months[i]);
      if(change)node("circle",{cx:x+18,cy:210,r:3,fill:color});
    }
    monthText.textContent=p.tilts.map((t,i)=>months[i]+" "+t+"°").join(" · ");
    out.replaceChildren(stats,svg,monthText,element("p","subtle","Крапки — місяці зміни нахилу, включно з переходом між груднем і січнем. Історичний сценарій, не монтажна рекомендація."));
  };
  choice.addEventListener("change",draw);draw();return box;
}
function annualTiltStrategies(data,geometry=false){
  const box=element("section","solar-strategies"),months=["Січ","Лют","Бер","Кві","Тра","Чер","Лип","Сер","Вер","Жов","Лис","Гру"];
  add(box,element("h3","","Річні стратегії регулювання"),element("p","subtle","Перемикання на межі місяців; зміна між груднем та січнем також врахована. Це історична оптимізація, а не прогноз чи підтвердження можливості механічного регулювання. "+(data.complete?"Повне покриття.":"Неповне покриття; лише доступні години.")));
  if(!data.strategies?.length)box.appendChild(element("p","subtle","Річні графіки регулювання доступні лише за повного покриття кожного з 12 місяців та позитивного виробітку."));
  for(const slot of [1,2]){
    box.appendChild(element("h4","",(geometry?"Масив ":"Deye №")+slot));
    const plans=data.strategies?.find(a=>a.slot===slot)?.plans||[];
    if(plans.length&&data.annual_eligible===true){
      box.appendChild(seasonalCalendar(slot,plans,months,data.scenario?.arrays?.find(a=>a.slot===slot)));
      const table=element("table",""),head=element("thead",""),row=element("tr",""),body=element("tbody","");
      for(const name of ["Стратегія","кВт·год/кВтₚ","Приріст до бази","Зміни",...months])row.appendChild(element("th","",name));head.appendChild(row);
      for(const plan of plans){const r=element("tr","");for(const v of [plan.max_changes===0?"Фіксована":plan.max_changes===12?"Щомісячна":"До "+plan.max_changes+" змін",pretty(plan.specific_kwh_kwp,2),plan.gain_pct==null?"—":pretty(plan.gain_pct,2)+"%",String(plan.changes),...plan.tilts.map(t=>t+"°")])r.appendChild(element("td","",v));body.appendChild(r);}
      add(table,head,body);const scroll=element("div","weather-table-scroll");scroll.appendChild(table);box.appendChild(scroll);
    }
    const details=element("details","solar-tilt-heatmap"),table=element("table",""),head=element("thead",""),body=element("tbody",""),row=element("tr","");
    details.appendChild(element("summary","","Теплова карта · місяць × нахил"));
    for(const name of ["Кут",...months])row.appendChild(element("th","",name));head.appendChild(row);
    const options=element("div","product-analytics-controls"),mode=settingsField(options,"PV"+slot+" · шкала карти","absolute","select",[["absolute","Виробіток, кВт·год/кВтₚ"],["relative","Відносно найкращого кута місяця, %"]]);
    mode.setAttribute("aria-label","PV"+slot+" · шкала карти");
    const note=element("p","subtle");
    const renderCells=()=>{body.replaceChildren();
    const all=data.monthly.flatMap(m=>m.arrays.find(a=>a.slot===slot).candidates.map(c=>c.specific_kwh_kwp)).filter(v=>v!=null);
    const max=Math.max(1,...all);
    const angles=[...new Set(data.monthly.flatMap(m=>m.arrays.find(a=>a.slot===slot).candidates.map(c=>c.tilt)))].sort((a,b)=>a-b);
    for(const t of angles){
      const r=element("tr","");r.appendChild(element("th","",t+"°"));
      for(const m of data.monthly){const value=m.arrays.find(a=>a.slot===slot).candidates.find(c=>c.tilt===t)?.specific_kwh_kwp;
        const partial=m.hours!==m.expected_hours,peak=Math.max(0,...m.arrays.find(a=>a.slot===slot).candidates.map(c=>c.specific_kwh_kwp).filter(Number.isFinite));
        const relative=mode.value==="relative",valid=Number.isFinite(value)&&(!relative||(!partial&&peak>0)),ratio=valid?(relative?value/peak:value/max):0;
        const cell=element("td","",valid?pretty(relative?ratio*100:value,1)+(relative?"%":partial?" *":""):"—");
        if(valid)cell.style.backgroundColor="rgba(217,155,50,"+(0.08+0.58*ratio)+")";
        cell.title=months[m.month-1]+" · "+t+"° · "+m.hours+"/"+m.expected_hours+" год"+(partial?" · неповний місяць":"");r.appendChild(cell);
      }body.appendChild(r);
    }
    note.textContent=mode.value==="relative"?"100% — найкращий з 19 кутів у цьому місяці. Неповні місяці та місяці без позитивного виробітку не оцінюються.":"Питомий виробіток, кВт·год/кВтₚ. Одна шкала в межах масиву; * неповний місяць, — немає даних.";
    };
    mode.addEventListener("change",renderCells);renderCells();
    add(table,head,body);const scroll=element("div","weather-table-scroll");scroll.appendChild(table);add(details,options,scroll,note);box.appendChild(details);
  }return box;
}
// Local export of the exact response already displayed, without API calls.
const solarReportNames={"battery-paired-day":"Парні виміри, часова статистика та SOC АКБ","energy-heatmap":"Погодинна теплова карта енергії","night-plan":"Сценарій нічного заряджання АКБ","battery-analytics":"Енергетичний оборот АКБ","pv-comparison":"Порівняння архівної та сценарної генерації","pv-forecast":"Прогноз сонячного виробітку","pv-topology-history":"Історичний DC-потенціал фізичної топології","pv-forecast-accuracy":"Точність попередніх прогнозів PV","multiyear-optimization":"Багаторічна оптимізація нахилу","year-comparison":"Міжрічне порівняння","tilt-optimization":"Оптимізація нахилу","poa-scenario":"Опромінення площини панелей"};
const solarReportLabels={state:"Стан",source:"Джерело",provider:"Постачальник",model:"Модель",method:"Метод",period:"Період",date:"Дата",start:"Початок UTC",end:"Кінець UTC",start_utc:"Початок UTC",end_utc:"Кінець UTC",updated_at_utc:"Оновлено UTC",hours:"Години",expected_hours:"Очікувані години",common_hours:"Спільні години",coverage_hours:"Години покриття",complete:"Повне покриття",annual_eligible:"Достатнє річне покриття",minimum_month_coverage_pct:"Мін. покриття місяця, %",slot:"Deye №",mppt:"MPPT",plane:"Площина",model_basis:"Основа моделі",power_scope:"Обсяг розрахунку",orientation_state:"Стан орієнтації",tilt:"Нахил, °",azimuth:"Азимут, °",kwp:"DC, кВтₚ",ac_kw:"AC, кВт",ac_limit_kw:"AC-ліміт, кВт",pr:"PR",performance_ratio:"PR",thermal:"Температурна корекція",noct_c:"NOCT, °C",gamma_per_c:"Температурний коефіцієнт, 1/°C",albedo:"Альбедо",month:"Місяць",year:"Рік",years:"Роки",label:"Інтервал",specific_kwh_kwp:"кВт·год/кВтₚ",scenario_kwh:"Сценарій, кВт·год",estimated_kwh:"Оцінка, кВт·год",poa_wh_m2:"POA, Вт·год/м²",ghi_wh_m2:"GHI, Вт·год/м²",gti_w_m2:"GTI, Вт/м²",kw:"Потужність, кВт",gain_pct:"Приріст, %",delta_pct:"Зміна, %",changes:"Кількість змін",max_changes:"Ліміт змін",tilts:"Нахили, °",change_months:"Місяці зміни",best_tilts:"Найкращі нахили, °",horizon_deg:"Горизонт 0–330°, крок 30°",beam_transmission:"Пропускання прямого (0–1)",diffuse_transmission:"Пропускання розсіяного (0–1)",beam_wh_m2:"Пряме, Вт·год/м²",diffuse_wh_m2:"Розсіяне, Вт·год/м²",reflected_wh_m2:"Відбите, Вт·год/м²"};
const solarSectionLabels={scenario:"Параметри сценарію",summary:"Підсумок",arrays:"Масиви / інвертори",trackers:"MPPT",planes:"Площини",inverters:"Інвертори",baseline:"Базовий нахил",best_available:"Найкращий доступний",candidates:"Варіанти нахилу",monthly:"Місячні результати",strategies:"Стратегії",plans:"Плани",year_values:"Результати за роками",values:"Значення",buckets:"Інтервали",hours:"Погодинні результати",available_values:"Наявні значення"};
function solarLabel(key){return key.split(".").map(k=>solarReportLabels[k]||solarSectionLabels[k]||k).join(" · ");}
function solarReportTables(data,name,stamp){
  const groups=new Map(),metadata=[];
  const scalar=v=>v===null||typeof v!=="object";
  function rowFields(obj,prefix="",out={}){
    for(const [k,v] of Object.entries(obj)){
      const key=prefix?prefix+"."+k:k;
      if(scalar(v))out[key]=v;
      else if(Array.isArray(v)){if(v.every(scalar))out[key]=JSON.stringify(v);}
      else rowFields(v,key,out);
    }
    return out;
  }
  function walk(obj,path="",context=""){
    for(const [key,value] of Object.entries(obj)){
      const p=path?path+"."+key:key;
      if(Array.isArray(value)&&value.some(v=>!scalar(v))){
        if(!groups.has(p))groups.set(p,[]);
        value.forEach((item,i)=>{
          if(item===null||typeof item!=="object"||Array.isArray(item))return;
          const id=["slot","mppt","plane","year","month","tilt","start_utc","start","max_changes"].filter(k=>item[k]!=null&&scalar(item[k])).map(k=>solarLabel(k)+"="+item[k]).join("; ");
          const next=[context,id||("#"+(i+1))].filter(Boolean).join(" / ");
          groups.get(p).push({"@context":next,...rowFields(item)});
          walk(item,p,next);
        });
      }else if(value!==null&&typeof value==="object"&&!Array.isArray(value))walk(value,p,context);
    }
  }
  if(name==="battery-analytics")metadata.push(["Обсяг обліку",data.counter_scope==="branch_gross_sum"?"Валова сума приростів обох гілок за спільні години; статистика записів Deye №1":"Звіт Deye №1; не підсумок спільної АКБ"],["Цикли","Умовний валовий оборот / (2 × задана ємність); не фізично підтверджені цикли"]);
  if(name==="battery-analytics"&&data.common_energy_estimate)metadata.push(["Нетто-оцінка","Окрема чисельна оцінка за спільними покритими ділянками; не покази лічильника, не виміряні втрати або ККД"]);
  metadata.push(["Звіт",solarReportNames[name]||name],["Сформовано UTC",stamp],["Схема","rakurs-solar-report-v1"],["Примітка",["energy-heatmap","battery-analytics","pv-forecast-accuracy"].includes(name)?"Розрахунок за збереженими лічильниками. Пропуски не замінено нулями.":"Сценарна оцінка / прогноз, не виміряний виробіток. Пропуски не замінено нулями."]);
  for(const [k,v] of Object.entries(rowFields(data)))metadata.push([solarLabel(k),v]);
  walk(data);
  const tables=[{name:"Паспорт",title:"Паспорт звіту",headers:["Параметр","Значення"],rows:metadata}];
  let i=0;
  for(const [path,items] of groups){
    const keys=[...new Set(items.flatMap(Object.keys))];
    const title=path.split(".").map(k=>solarSectionLabels[k]||solarReportLabels[k]||k).join(" / ");
    tables.push({name:(++i)+" "+(solarSectionLabels[path.split(".").at(-1)]||"Дані").slice(0,25),title,headers:keys.map(k=>k==="@context"?"Контекст":solarLabel(k)),rows:items.map(row=>keys.map(k=>row[k]??null))});
  }
  return tables;
}
function solarXml(value){
  return String(value).replace(/_x[0-9a-fA-F]{4}_/g,s=>"_x005F_"+s.slice(1)).replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\ufffe\uffff]/g,"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&apos;"}[c]));
}
function solarXlsx(tables){
  const ns="http://schemas.openxmlformats.org/spreadsheetml/2006/main",rel="http://schemas.openxmlformats.org/officeDocument/2006/relationships",pkg="http://schemas.openxmlformats.org/package/2006/relationships";
  const decl='<?xml version="1.0" encoding="UTF-8" standalone="yes"?>';
  const files={};
  function col(i){let s="";for(i++;i;i=Math.floor((i-1)/26))s=String.fromCharCode(65+(i-1)%26)+s;return s;}
  const cell=(v,r,c,header)=>{const a=' r="'+col(c)+r+'"'+(header?' s="1"':'');if(v==null)return '<c'+a+'/>';if(typeof v==="number"&&Number.isFinite(v))return '<c'+a+'><v>'+v+'</v></c>';if(typeof v==="boolean")return '<c'+a+' t="b"><v>'+(v?1:0)+'</v></c>';return '<c'+a+' t="inlineStr"><is><t xml:space="preserve">'+solarXml(v)+'</t></is></c>';};
  files["[Content_Types].xml"]=decl+'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'+tables.map((_,i)=>'<Override PartName="/xl/worksheets/sheet'+(i+1)+'.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>').join("")+'</Types>';
  files["_rels/.rels"]=decl+'<Relationships xmlns="'+pkg+'"><Relationship Id="rId1" Type="'+rel+'/officeDocument" Target="xl/workbook.xml"/></Relationships>';
  files["xl/workbook.xml"]=decl+'<workbook xmlns="'+ns+'" xmlns:r="'+rel+'"><sheets>'+tables.map((t,i)=>'<sheet name="'+solarXml(t.name)+'" sheetId="'+(i+1)+'" r:id="rId'+(i+1)+'"/>').join("")+'</sheets></workbook>';
  files["xl/_rels/workbook.xml.rels"]=decl+'<Relationships xmlns="'+pkg+'">'+tables.map((_,i)=>'<Relationship Id="rId'+(i+1)+'" Type="'+rel+'/worksheet" Target="worksheets/sheet'+(i+1)+'.xml"/>').join("")+'<Relationship Id="rId'+(tables.length+1)+'" Type="'+rel+'/styles" Target="styles.xml"/></Relationships>';
  files["xl/styles.xml"]=decl+'<styleSheet xmlns="'+ns+'"><fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><color rgb="FFFFFFFF"/><sz val="11"/><name val="Calibri"/></font></fonts><fills count="3"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill><fill><patternFill patternType="solid"><fgColor rgb="FF245889"/><bgColor indexed="64"/></patternFill></fill></fills><borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders><cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs><cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/><xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1"/></cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>';
  tables.forEach((t,i)=>{
    const rows=[t.headers,...t.rows],last=col(t.headers.length-1)+(rows.length);
    const widths=t.headers.map((h,c)=>Math.min(65,Math.max(13,h.length+3,...t.rows.slice(0,100).map(r=>String(r[c]??"").length+2))));
    files["xl/worksheets/sheet"+(i+1)+".xml"]=decl+'<worksheet xmlns="'+ns+'"><dimension ref="A1:'+last+'"/><sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews><cols>'+widths.map((w,c)=>'<col min="'+(c+1)+'" max="'+(c+1)+'" width="'+w+'" customWidth="1"/>').join("")+'</cols><sheetData>'+rows.map((r,j)=>'<row r="'+(j+1)+'">'+r.map((v,c)=>cell(v,j+1,c,j===0)).join("")+'</row>').join("")+'</sheetData><autoFilter ref="A1:'+last+'"/></worksheet>';
  });
  // ZIP store: standard CRC-32, UTF-8 entries, no external JS or network.
  const enc=new TextEncoder(),local=[],central=[];let offset=0,centralSize=0;
  const crcTable=Uint32Array.from({length:256},(_,n)=>{for(let i=0;i<8;i++)n=(n>>>1)^((n&1)?0xedb88320:0);return n>>>0;});
  for(const [name,xml] of Object.entries(files)){
    const n=enc.encode(name),d=enc.encode(xml);let crc=0xffffffff;for(const b of d)crc=(crc>>>8)^crcTable[(crc^b)&255];crc=(crc^0xffffffff)>>>0;
    const l=new Uint8Array(30+n.length),v=new DataView(l.buffer);v.setUint32(0,0x04034b50,true);v.setUint16(4,20,true);v.setUint16(6,0x800,true);v.setUint16(12,33,true);v.setUint32(14,crc,true);v.setUint32(18,d.length,true);v.setUint32(22,d.length,true);v.setUint16(26,n.length,true);l.set(n,30);
    const c=new Uint8Array(46+n.length),w=new DataView(c.buffer);w.setUint32(0,0x02014b50,true);w.setUint16(4,20,true);w.setUint16(6,20,true);w.setUint16(8,0x800,true);w.setUint16(14,33,true);w.setUint32(16,crc,true);w.setUint32(20,d.length,true);w.setUint32(24,d.length,true);w.setUint16(28,n.length,true);w.setUint32(42,offset,true);c.set(n,46);
    local.push(l,d);central.push(c);offset+=l.length+d.length;centralSize+=c.length;
  }
  const e=new Uint8Array(22),v=new DataView(e.buffer);v.setUint32(0,0x06054b50,true);v.setUint16(8,central.length,true);v.setUint16(10,central.length,true);v.setUint32(12,centralSize,true);v.setUint32(16,offset,true);
  return new Blob([...local,...central,e],{type:"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"});
}
function solarPrintReport(tables,title){
  document.querySelector(".solar-print-report")?.remove();
  const report=element("article","solar-print-report");
  add(report,element("p","solar-print-brand","RAKURS · ЕНЕРГОМОНІТОРИНГ"),element("h1","",title));
  for(const t of tables){
    // Keep wide tables legible on A4 landscape; retain the context in every part.
    const parts=[];for(let i=1;i<t.headers.length;i+=6)parts.push([0,...Array.from({length:Math.min(6,t.headers.length-i)},(_,j)=>i+j)]);
    if(!parts.length)parts.push([0]);
    parts.forEach((cols,i)=>{
      report.appendChild(element("h2","",t.title+(parts.length>1?" · "+(i+1)+"/"+parts.length:"")));
      const table=element("table",""),head=element("thead",""),tr=element("tr",""),body=element("tbody","");
      for(const c of cols)tr.appendChild(element("th","",t.headers[c]));head.appendChild(tr);
      for(const r of t.rows){const row=element("tr","");for(const c of cols)row.appendChild(element("td","",r[c]==null?"—":typeof r[c]==="boolean"?(r[c]?"Так":"Ні"):String(r[c])));body.appendChild(row);}
      add(table,head,body);report.appendChild(table);
    });
  }
  document.body.appendChild(report);document.body.setAttribute("data-solar-print","true");
  const cleanup=()=>{report.remove();if(!document.querySelector(".solar-print-report"))document.body.removeAttribute("data-solar-print");};
  window.addEventListener("afterprint",cleanup,{once:true});
  try{window.print();}catch(error){cleanup();throw error;}
}
function solarExportButton(data,name){
  const group=element("div","solar-export-actions");
  const error=element("span","subtle","");
  error.setAttribute("role","status");
  function download(blob,ext,stamp){
    const url=URL.createObjectURL(blob),a=element("a","","");
    a.href=url;a.download="rakurs-"+name+"-"+stamp.slice(0,10)+"."+ext;
    document.body.appendChild(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);
  }
  for(const [ext,label] of [["json","Експорт JSON"],["xlsx","Експорт Excel"],["pdf","Друк / PDF"]]){
    const button=element("button","rv7-range",label);button.type="button";
    button.onclick=()=>{error.textContent="";try{
      const stamp=new Date().toISOString();
      if(ext==="json")download(new Blob([JSON.stringify({schema:"rakurs-solar-report-v1",kind:name,exported_at_utc:stamp,report:data},null,2)+"\n"],{type:"application/json;charset=utf-8"}),ext,stamp);
      else{
        const tables=solarReportTables(data,name,stamp);
        if(ext==="xlsx")download(solarXlsx(tables),ext,stamp);
        else solarPrintReport(tables,solarReportNames[name]||name);
      }
    }catch(_){error.textContent="Не вдалося сформувати звіт. Повторіть експорт.";}};group.appendChild(button);
  }
  group.appendChild(error);return group;
}
function renderMultiyearOptimization(cycle,host,controls,thermal,ac,geometry=false){
  const box=element("details","product-analytics solar-multiyear"),form=element("div","product-analytics-controls"),out=element("div","");
  const currentYear=Math.max(2026,Math.min(2100,Number(sharedDay(Date.now()).slice(0,4))||2026));
  const years=settingsField(form,"Роки (через кому)","2025,"+currentYear,"text");
  const run=element("button","rv7-range","Оптимізувати за роками");run.type="button";form.appendChild(run);
  add(box,element("summary","","Багаторічна оптимізація · 2–3 роки"),element("p","subtle","Середні питомі значення за однаковими годинами UTC кожного року, без 29 лютого. Річні рекомендації доступні лише за покриття щонайменше 95% кожного місяця; відсутні години не відновлюються розрахунково. Це історичний сценарій, не прогноз."),form,out);host.appendChild(box);
  let revision=0;
  const invalidate=()=>{revision++;run.disabled=false;out.replaceChildren(element("p","subtle","Параметри змінено. Повторіть розрахунок."));};
  for(const f of [years,thermal,...Object.values(controls),...Object.values(ac)])f.addEventListener("change",invalidate);
  box.addEventListener("toggle",()=>{if(!box.open){revision++;run.disabled=false;}});
  run.onclick=async()=>{
    if(!box.open||!current(cycle))return;
    const selected=years.value.split(",").map(v=>v.trim());
    if(selected.length<2||selected.length>3||selected.some(v=>!/^\d{4}$/.test(v)||Number(v)<2025||Number(v)>currentYear)||new Set(selected).size!==selected.length||Object.entries(controls).some(([k,v])=>(!k.startsWith("kwp")&&!v.value.trim())||v.validity?.valid===false)||Object.values(ac).some(v=>v.validity?.valid===false)){
      out.replaceChildren(createEmpty("Некоректні параметри","Введіть 2–3 різні роки та перевірте сценарій."));return;
    }
    const token=++revision,query=new URLSearchParams({years:selected.sort().join(","),thermal:thermal.value});
    if(geometry)query.set("basis","geometry_plane");
    for(const [k,v] of Object.entries({...controls,...ac}))query.set(k,v.value);
    run.disabled=true;out.replaceChildren(element("p","subtle","Розрахунок спільних годин кількох років…"));
    const fmt=v=>v==null?"—":pretty(v,2);
    try{
      const data=await api("/weather/poa/multiyear?"+query);
      if(!current(cycle)||token!==revision||!box.open)return;
      clear(out);
      if(data.state!=="available"){out.appendChild(createEmpty("Немає спільних годин","Перевірте архіви вибраних років."));return;}
      add(out,element("h3","",data.years.join(" / ")+" · "+data.hours+" / "+data.expected_hours+" спільних годин"),element("p","subtle",data.annual_eligible?"Річні стратегії за наявними спільними годинами; повнота не екстраполюється.":"Недостатнє покриття для річної стратегії. Доступні лише місячні результати з достатнім покриттям."),solarExportButton(data,"multiyear-optimization"));
      const table=element("table",""),head=element("thead",""),row=element("tr",""),body=element("tbody","");
      for(const label of ["Місяць","Години",...data.arrays.map(a=>(geometry?"Масив ":"Deye ")+a.slot+" · оптимум")])row.appendChild(element("th","",label));
      head.appendChild(row);
      for(const m of data.monthly){const tr=element("tr","");for(const v of [String(m.month),m.hours+" / "+m.expected_hours,...data.arrays.map(a=>{const t=a.monthly[m.month-1].best_tilts;return t.length?t.join("°, ")+"°":"—";})])tr.appendChild(element("td","",v));body.appendChild(tr);}
      add(table,head,body);const scroll=element("div","weather-table-scroll");scroll.appendChild(table);out.appendChild(scroll);
      if(data.annual_eligible)for(const a of data.arrays){
        add(out,element("h3","",(geometry?"Масив ":"Deye ")+a.slot+" · "+a.best_tilts.join("°, ")+"°"),element("p","subtle","Базовий нахил "+a.baseline.tilt+"° · "+fmt(a.baseline.specific_kwh_kwp)+" кВт·год/кВтₚ"));
        for(const p of a.plans){const line=element("div","weather-stat");add(line,element("strong","",p.changes+" змін · "+fmt(p.specific_kwh_kwp)+" кВт·год/кВтₚ"),element("small","",p.tilts.map(v=>v+"°").join(" / ")),element("small","subtle",p.year_values.map(v=>v.year+": "+fmt(v.specific_kwh_kwp)).join(" · ")+" · приріст "+fmt(p.gain_pct)+"%"));out.appendChild(line);}
      }
      if(data.site_strategy?.state==="available"){
        const tiles=element("div","weather-stats");
        for(const p of data.site_strategy.plans){const t=element("div","weather-stat");add(t,element("small","","До "+p.max_changes_per_plane+" змін на площину"),element("strong","",fmt(p.scenario_kwh)+" кВт·год"),element("small","subtle","Приріст "+fmt(p.gain_pct)+"% · змін "+p.mechanical_changes_total+" · додатково "+fmt(p.additional_kwh_vs_previous)+" кВт·год"+(p.additional_kwh_per_extra_change==null?"":" · "+fmt(p.additional_kwh_per_extra_change)+" кВт·год/дод. зміну")));tiles.appendChild(t);}
        add(out,element("h3","","Сумарна багаторічна стратегія двох площин"),tiles);
      }
    }catch(_){if(current(cycle)&&token===revision&&box.open)out.replaceChildren(createEmpty("Розрахунок недоступний","Перевірте параметри та повторіть запит."));}
    finally{if(token===revision)run.disabled=false;}
  };
}
function renderYearComparison(cycle,host,controls,thermal,ac,geometry=false){
  const box=element("details","product-analytics solar-year-comparison"),form=element("div","product-analytics-controls"),out=element("div","");
  box.appendChild(element("summary","","Міжрічне порівняння · однакові години UTC"));
  const yearNow=Number(sharedDay(Date.now()).slice(0,4)),last=Math.max(2026,Math.min(2100,yearNow||2026)),options=Array.from({length:last-2024},(_,i)=>[String(2025+i),String(2025+i)]);
  const first=settingsField(form,"Базовий рік","2025","select",options);
  const second=settingsField(form,"Рік порівняння",String(last),"select",options);
  const run=element("button","rv7-range","Порівняти роки");run.type="button";form.appendChild(run);
  add(box,element("p","subtle","Зіставлення за однаковими місяцем, днем та годиною UTC; 29 лютого виключено. Налаштування панелей, температури та AC беруться зі сценарію вище. Відсутні години не оцінюються."),form,out);host.appendChild(box);
  let revision=0;
  const invalidate=()=>{revision++;run.disabled=false;out.replaceChildren(element("p","subtle","Параметри змінено. Повторіть порівняння."));};
  for(const field of [first,second,thermal,...Object.values(controls),...Object.values(ac)])field.addEventListener("change",invalidate);
  box.addEventListener("toggle",()=>{if(!box.open){revision++;run.disabled=false;}});
  run.onclick=async()=>{
    if(!current(cycle)||!box.open)return;
    const token=++revision;
    if(first.value===second.value||Object.entries(controls).some(([k,v])=>(!k.startsWith("kwp")&&!v.value.trim())||v.validity?.valid===false)||Object.values(ac).some(v=>v.validity?.valid===false)){
      out.replaceChildren(createEmpty("Некоректні параметри","Виберіть різні роки та перевірте параметри панелей."));return;
    }
    const query=new URLSearchParams({year:first.value,compare_year:second.value,thermal:thermal.value});
    if(geometry)query.set("basis","geometry_plane");
    for(const [k,v] of Object.entries({...controls,...ac}))query.set(k,v.value);
    run.disabled=true;out.replaceChildren(element("p","subtle","Зіставлення погодинних даних…"));
    try{
      const data=await api("/weather/poa/compare?"+query);
      if(!current(cycle)||token!==revision||!box.open)return;
      clear(out);
      if(data.state!=="available"){out.appendChild(createEmpty("Немає спільних годин","Перевірте архів CAMS та температурні дані."));return;}
      const s=data.summary,fmt=v=>v==null?"—":pretty(v,2);
      add(out,element("h3","","Покриття: "+s.hours+" / "+s.expected_hours+" спільних годин"),solarExportButton(data,"year-comparison"));
      const stats=element("div","weather-stats");
      for(const a of s.arrays){const tile=element("div","weather-stat");add(tile,element("small","",(geometry?"Масив ":"Deye №")+a.slot+" · "+data.years.join(" / ")),element("strong","",a.values.map(v=>fmt(v.specific_kwh_kwp)).join(" / ")+" кВт·год/кВтₚ"),element("small","subtle","Зміна: "+(a.delta_pct==null?"—":fmt(a.delta_pct)+"%")));stats.appendChild(tile);}
      out.appendChild(stats);
      const table=element("table",""),head=element("thead",""),body=element("tbody",""),row=element("tr","");
      for(const title of ["Місяць","Спільні години",...s.arrays.flatMap(a=>data.years.map(y=>(geometry?"Масив ":"Deye ")+a.slot+" · "+y))])row.appendChild(element("th","",title));
      head.appendChild(row);const labels=["Січ","Лют","Бер","Кві","Тра","Чер","Лип","Сер","Вер","Жов","Лис","Гру"];
      for(const m of data.monthly){const r=element("tr","");for(const v of [labels[m.month-1],m.hours+" / "+m.expected_hours,...m.arrays.flatMap(a=>a.values.map(v=>fmt(v.specific_kwh_kwp)))])r.appendChild(element("td","",v));body.appendChild(r);}
      add(table,head,body);const scroll=element("div","weather-table-scroll");scroll.appendChild(table);add(out,element("p","subtle","Питомий сценарний виробіток, кВт·год/кВтₚ. Порівняння не є виміряною генерацією."),scroll);
    }catch(_error){if(current(cycle)&&token===revision&&box.open)out.replaceChildren(createEmpty("Порівняння недоступне","Перевірте параметри або повторіть запит."));}
    finally{if(token===revision)run.disabled=false;}
  };
}
function renderPvResourceComparison(cycle,host,controls,thermal,ac,date,period,geometry=false){
  const box=element("details","product-analytics solar-pv-comparison"),out=element("div",""),run=element("button","rv7-range","Порівняти виробіток");
  run.type="button";
  add(box,element("summary","","Архівний виробіток та сонячний потенціал"),element("p","subtle","Використовуються дата, період, геометрія, PR, температурна модель й AC-ліміт з інженерного сценарію вище. Доба — години, місяць — доби, рік — місяці. Враховуються лише повністю покриті інтервали."),run,out);host.appendChild(box);
  let rev=0;
  const fmt=(v,f=1)=>v==null?"—":pretty(Number(v)*f,3);
  const invalidate=()=>{rev++;run.disabled=false;out.replaceChildren(element("p","subtle","Параметри змінено. Повторіть порівняння."));};
  for(const f of [date,period,thermal,...Object.values(controls),...Object.values(ac)])f.addEventListener("change",invalidate);
  box.addEventListener("toggle",()=>{if(!box.open){rev++;run.disabled=false;}});
  run.onclick=async()=>{
    if(!box.open||!current(cycle))return;
    if(!date.value||Object.entries(controls).some(([k,v])=>(!k.startsWith("kwp")&&!v.value.trim())||v.validity?.valid===false)||Object.values(ac).some(v=>v.validity?.valid===false)){out.replaceChildren(createEmpty("Некоректні параметри","Перевірте сценарій."));return;}
    const token=++rev,query=new URLSearchParams({date:date.value,period:period.value,thermal:thermal.value});
    for(const [k,v] of Object.entries({...controls,...ac}))query.set(k,v.value);
    if(geometry){
      if([1,2].some(s=>ac["ac"+s].value.trim()!=="")){out.replaceChildren(createEmpty("Порівняння недоступне","Очистіть AC-ліміти геометричних масивів: це не ліміти фізичних інверторів."));return;}
      query.set("basis","geometry_plane");
    }
    run.disabled=true;out.replaceChildren(element("p","subtle","Зіставлення CAMS та архівних лічильників…"));
    try{
      query.set("coverage","completed-v1");
      const data=await api("/weather/pv-comparison?"+query);
      if(!current(cycle)||token!==rev||!box.open)return;
      if(!data.arrays){out.replaceChildren(createEmpty("Порівняння недоступне","Перевірте архів сонячного ресурсу."));return;}
      out.replaceChildren(element("p","subtle",geometry?"Модель площин агрегована за фізичними MPPT кожного Deye; POA — середнє, зважене за встановленою DC потужністю. Прив’язка геометрії може бути попередньою.":"Порівняння збереженого та очікуваного виробітку. Очікуваний виробіток залежить від DC, PR та погодних умов; різниця не дорівнює втратам."));
      const elapsed=data.coverage_contract==="completed_intervals_v1"?data.completed_hours:data.expected_hours;
      if(data.coverage_contract==="completed_intervals_v1")out.appendChild(element("p","subtle","Завершені інтервали: "+elapsed+" год із "+data.expected_hours+" · години у незавершених інтервалах: "+data.ongoing_interval_hours+" · майбутні: "+data.future_interval_hours+" (не пропуски)."));
      const stats=element("div","weather-stats");
      for(const a of data.arrays){
        const s=a.matched,tile=element("div","weather-stat");
        add(tile,element("small","","Deye №"+a.slot+" · "+s.hours+" / "+elapsed+" год"),element("strong","",fmt(s.archive_kwh)+" кВт·год · архів"),
          element("small","subtle","POA: "+fmt(s.poa_wh_m2,.001)+" кВт·год/м² · питомий потенціал: "+fmt(s.specific_kwh_kwp)+" кВт·год/кВтₚ"),
          element("small","subtle",s.scenario_kwh==null?"Абсолютний сценарій недоступний без DC або покриття":"Сценарій "+fmt(s.scenario_kwh)+" кВт·год · архів/сценарій "+fmt(s.archive_to_scenario_pct)+"%"),
          element("small","subtle","Питомий архів за заданою DC: "+fmt(s.archive_specific_kwh_kwp)+" кВт·год/кВтₚ"),
          element("small","subtle","Відхилення від сценарію: "+(s.scenario_deviation_pct==null?"—":fmt(s.scenario_deviation_pct)+"%")),
          element("small","subtle","Спільно з другим Deye: "+a.common.hours+" год · питомий архів "+fmt(a.common.archive_specific_kwh_kwp)+" кВт·год/кВтₚ"));
        if(a.counter_only)add(tile,element("small","subtle","Лише лічильник: "+fmt(a.counter_only.archive_kwh)+" кВт·год · "+fmt(a.counter_only.archive_specific_kwh_kwp)+" кВт·год/кВтₚ · "+a.counter_only.hours+" / "+elapsed+" год"),element("small","subtle","Спільне покриття лічильників: "+a.common_counter_only.hours+" год · "+fmt(a.common_counter_only.archive_specific_kwh_kwp)+" кВт·год/кВтₚ"));
        stats.appendChild(tile);
      }
      add(out,stats,solarExportButton(data,"pv-comparison"));
      const b=data.buckets,first=Date.parse(b[0]?.start),last=Date.parse(b.at(-1)?.end);
      for(const slot of [1,2]){
        const lines=[["archive_kwh","Архів","#4788e6"],["scenario_kwh","Сценарій","#bf841a"]].map(([key,label,color])=>({label,key:"pv_power",slot,color,dashed:key==="scenario_kwh",points:b.map(x=>({observed_at_utc:x.start,value_decimal:x.arrays.find(a=>a.slot===slot)?.[key]??null}))}));
        if(lines.some(l=>l.points.some(p=>p.value_decimal!=null)))add(out,element("h3","","Deye №"+slot+" · виробіток"),multiDeviceChart(lines,"кВт·год",first,last));
      }
      const detail=element("details",""),wrap=element("div","weather-table-scroll"),table=element("table",""),head=element("thead",""),tr=element("tr",""),rows=element("tbody","");
      detail.appendChild(element("summary","","Покриття та результати за інтервалами"));
      for(const label of ["Інтервал · Київ","Deye","Лічильник","Ресурс, год","Архів, кВт·год","Сценарій, кВт·год"])tr.appendChild(element("th","",label));head.appendChild(tr);
      const states={full:"Повний",partial:"Частковий",missing:"Відсутній",invalid:"Некоректний",reset:"Скидання"};
      for(const x of b)for(const a of x.arrays){const row=element("tr","");const status=x.calendar_state==="future"?"Майбутній інтервал":x.calendar_state==="ongoing"?"Незавершений інтервал":states[a.counter_status]||a.counter_status;for(const v of [x.local_key,String(a.slot),status,a.resource_hours+"/"+a.expected_hours,fmt(a.archive_kwh),fmt(a.scenario_kwh)])row.appendChild(element("td","",v));rows.appendChild(row);}
      add(table,head,rows);wrap.appendChild(table);detail.appendChild(wrap);out.appendChild(detail);
    }catch(_){if(current(cycle)&&token===rev&&box.open)out.replaceChildren(createEmpty("Порівняння недоступне","Повторіть запит."));}
    finally{if(token===rev)run.disabled=false;}
  };
  if(geometry)renderInstalledPvHistory(cycle,box,date,period);
}
function renderInstalledPvHistory(cycle,host,date,period){
  const run=element("button","rv7-range","Фізична модель за вибрану добу"),out=element("div","");
  run.type="button";add(host,run,out);
  let rev=0;
  const invalidate=()=>{rev++;run.disabled=false;out.replaceChildren();};
  date.addEventListener("change",invalidate);period.addEventListener("change",invalidate);
  host.addEventListener("toggle",()=>{if(!host.open)invalidate();});
  run.onclick=async()=>{
    if(!host.open||!current(cycle))return;
    if(period.value!=="day"||!date.value){out.replaceChildren(createEmpty("Виберіть добу","Фіксована модель працює за однією добою."));return;}
    const token=++rev;run.disabled=true;out.replaceChildren(element("p","subtle","Розрахунок фізичної моделі CAMS / NASA…"));
    const fmt=v=>v==null?"—":pretty(Number(v),3);
    try{
      const d=await api("/weather/pv-topology-history?"+new URLSearchParams({date:date.value,period:"day"}));
      if(!current(cycle)||token!==rev||!host.open)return;
      out.replaceChildren();
      if(d.model_basis!=="physical_topology"||d.actual_mppt_energy_verified!==false||d.physical_boundary_verified!==false)throw Error("contract");
      add(out,element("h3","","Фіксована фізична модель · CAMS / NASA"),element("p","subtle","Потенційна DC-генерація за історичним ресурсом. Те саме ядро POA / NOCT, що в прогнозі. Не виміряний виробіток MPPT, не AC-енергія, не реконструкція попереднього прогнозу. Геометрія може бути попередньою."));
      if(d.state!=="available"){out.appendChild(createEmpty("Немає повного ресурсу","Перевірте завершені години, архіви CAMS / NASA та конфігурацію."));return;}
      add(out,element("p","subtle",d.common_hours+" / "+d.completed_hours+" завершених годин · "+fmt(d.estimated_kwh)+" кВт·год · "+fmt(d.total_kwp)+" кВтₚ"));
      renderTrackerYield(out,d.tracker_summary,fmt);
      if(d.counter_comparison){
        for(const a of d.counter_comparison.arrays||[]){
          const s=a.common;add(out,element("p","subtle","Deye №"+a.slot+" · спільні години "+s.hours+" · архів "+fmt(s.archive_kwh)+" кВт·год · DC-потенціал "+fmt(s.scenario_kwh)+" кВт·год. Різниця не є виміряними втратами."));
        }
      }
      add(out,solarExportButton(d,"pv-topology-history"));
    }catch(_){if(current(cycle)&&token===rev&&host.open)out.replaceChildren(createEmpty("Фізична модель недоступна","Повторіть запит."));}
    finally{if(token===rev)run.disabled=false;}
  };
}
function renderTrackerYield(host,trackers,fmt){
  if(!Array.isArray(trackers)||!trackers.length)return;
  const stats=element("div","weather-stats");
  for(const t of trackers){
    const tile=element("div","weather-stat");
    add(tile,element("small","","Deye №"+t.slot+" · MPPT "+t.mppt+" · "+fmt(t.kwp)+" кВтₚ"),
      element("strong","",fmt(t.specific_kwh_kwp)+" кВт·год/кВтₚ"),
      element("small","subtle",fmt(t.estimated_kwh)+" кВт·год · "+t.coverage_hours+" / "+t.expected_hours+" год · модель DC"));stats.appendChild(tile);
  }
  add(host,element("h3","","Питомий модельний виробіток активних MPPT"),stats);
}
function renderForecastAccuracy(cycle,host,archiveDay){
  const box=element("details","product-analytics solar-forecast-accuracy"),form=element("div","product-analytics-controls"),out=element("div","");
  const date=settingsField(form,"Дата перевірки прогнозу",archiveDay(),"date");
  const lead=settingsField(form,"Горизонт прогнозу","all","select",[["all","3–48 год (усі)"],["3-6","3–6 год"],["6-12","6–12 год"],["12-24","12–24 год"],["24-48","24–48 год"]]);
  const days=settingsField(form,"Період оцінювання","1","select",[["1","1 доба"],["7","7 діб до вибраної дати включно"]]);
  days.setAttribute("aria-label","Період оцінювання");
  const run=element("button","rv7-range","Перевірити прогноз");run.type="button";form.appendChild(run);
  add(box,element("summary","","Точність попередніх прогнозів PV"),element("p","subtle","Збережені прогнози за останні 30 діб. Для кожної години використовується останній випуск у вибраному горизонті (не раніше ніж за 48 і не пізніше ніж за 3 години до початку інтервалу). Порівняння з повними годинними лічильниками окремо для двох Deye. Історія накопичується після оновлення; попередні прогнози не відновлюються."),form,out);host.appendChild(box);
  let rev=0;
  const invalidate=()=>{rev++;run.disabled=false;out.replaceChildren();};
  date.onchange=invalidate;lead.onchange=invalidate;days.onchange=invalidate;box.addEventListener("toggle",()=>{if(!box.open)invalidate();});
  run.onclick=async()=>{
    if(!box.open||!current(cycle)||!date.value)return;
    const token=++rev;run.disabled=true;out.replaceChildren(element("p","subtle","Зіставлення збережених прогнозів…"));
    const fmt=v=>v==null?"—":pretty(Number(v),3);
    try{
      const data=await api("/weather/pv-forecast/accuracy?"+new URLSearchParams({date:date.value,period:"day",lead_band:lead.value,days:days.value}));
      if(!current(cycle)||token!==rev||!box.open)return;
      out.replaceChildren();
      const diag=data.history_diagnostics;
      const reasons={not_configured:"Незалежний прогноз не налаштовано.",configuration_error:"Конфігурація прогнозу недоступна або некоректна.",configuration_changed:"Параметри прогнозу змінено. Потрібне наступне дозволене оновлення.",no_history:"Кеш прогнозу ще не створено.",no_completed_forecasts:"Немає завершених годин зі збереженим прогнозом.",unavailable:"Кеш прогнозу недоступний.",available:"Історія прогнозів наявна."};
      if(diag){
        const info=element("div","weather-stats");
        for(const [label,value] of [["Збережені випуски",diag.snapshot_count],["Останній випуск",diag.last_issued_at_utc?time(diag.last_issued_at_utc):"—"],["DC-потужність задано",(diag.absolute_capacity_slots||[]).length+" / 2"]]){
          const tile=element("div","weather-stat");add(tile,element("small","",label),element("strong","",String(value)));info.appendChild(tile);
        }
        const counts=(diag.slots||[]).map(a=>"Deye №"+a.slot+": "+a.completed_hours+" завершених / "+a.future_hours+" майбутніх годин у кеші").join(" · ");
        add(out,element("p","subtle",reasons[data.history_state]||"Стан історії невідомий."),info,element("p","subtle",counts));
        if(diag.refresh_error)add(out,element("p","subtle","Останнє оновлення прогнозу не завершилось успішно."));
        if((diag.absolute_capacity_slots||[]).length<2)add(out,element("p","subtle","Для абсолютного прогнозу потрібна задана DC-потужність відповідного масиву."));
      }
      if(data.state!=="available")out.appendChild(createEmpty("Немає зіставлених годин",reasons[data.history_state]||"Потрібні попередній прогноз і повний годинний лічильник."));
      for(const a of data.arrays){
        const tiles=element("div","weather-stats");
        for(const [label,value,unit] of [["Архів",a.archive_kwh,"кВт·год"],["Прогноз",a.forecast_kwh,"кВт·год"],["MAE",a.mae_kwh,"кВт·год"],["RMSE",a.rmse_kwh,"кВт·год"],["Систематичне відхилення",a.bias_kwh,"кВт·год"],["WAPE",a.wape_pct,"%"]]){
          const tile=element("div","weather-stat");add(tile,element("small","",label),element("strong","",fmt(value)+(value==null?"":" "+unit)));tiles.appendChild(tile);
        }
        add(out,element("h3","","Deye №"+a.slot),element("p","subtle",a.matched_hours+" зіставлених / "+a.forecast_hours+" прогнозованих / "+a.completed_hours+" завершених годин"),tiles);
        if(a.unmatched_reasons){
          const labels={device_unregistered:"пристрій не зареєстровано",missing:"немає записів",partial:"неповне вікно",invalid:"некоректний лічильник",reset:"скидання лічильника",invalid_window:"непридатне вікно"};
          const rejected=Object.entries(a.unmatched_reasons).map(([k,v])=>(labels[k]||"інші причини")+": "+v).join(" · ");
          add(out,element("p","subtle","Без прогнозу: "+a.no_forecast_hours+" год · прогноз без зіставлення: "+a.unmatched_forecast_hours+" год"+(rejected?" · "+rejected:"")));
        }
        const byTime=new Map(a.pairs.map(p=>[Date.parse(p.start),p]));
        if(a.pairs.length){
          const first=Date.parse(a.pairs[0].start),last=Date.parse(a.pairs.at(-1).end),stamps=[];
          for(let t=first;t<last;t+=3600000)stamps.push(t);
          const lines=[["archive_kwh","Архів","#4788e6"],["forecast_kwh","Прогноз","#bf841a"]].map(([key,label,color])=>({key:"pv_power",label,color,slot:a.slot,dashed:key==="forecast_kwh",points:stamps.map(t=>({observed_at_utc:new Date(t).toISOString(),value_decimal:byTime.get(t)?.[key]??null}))}));
          add(out,multiDeviceChart(lines,"кВт·год",first,last));
        }
      }
      const site=data.site;
      if(site){
        const tiles=element("div","weather-stats");
        for(const [label,value,unit] of [["Архів СЕС",site.archive_kwh,"кВт·год"],["Прогноз СЕС",site.forecast_kwh,"кВт·год"],["MAE",site.mae_kwh,"кВт·год"],["RMSE",site.rmse_kwh,"кВт·год"],["Зміщення",site.bias_kwh,"кВт·год"],["WAPE",site.wape_pct,"%"],["Питома архівна генерація",site.archive_specific_kwh_kwp,"кВт·год/кВтₚ"],["Питома прогнозна генерація",site.forecast_specific_kwh_kwp,"кВт·год/кВтₚ"]]){
          const tile=element("div","weather-stat");add(tile,element("small","",label),element("strong","",fmt(value)+(value==null?"":" "+unit)));tiles.appendChild(tile);
        }
        add(out,element("h3","","Сумарна точність СЕС"),element("p","subtle",site.matched_hours+" / "+site.completed_hours+" спільних завершених годин · однаковий випуск прогнозу · точні межі лічильників · без пропусків понад 300 с. Фізична межа обліку не підтверджена."),tiles);
        const reasons={missing_pair_forecast:"немає прогнозу пари",different_forecast_issue:"різні випуски",physical_pair_unverified:"непідтверджена пара",missing_exact_counter_pair:"немає повних годин обох лічильників",missing_counter_pair:"немає межових відліків обох лічильників",counter_gap_over_300s:"пропуск або невідомий інтервал лічильника"};
        const rejected=Object.entries(site.excluded||{}).map(([k,v])=>(reasons[k]||k)+": "+v).join(" · ");
        if(rejected)out.appendChild(element("p","subtle","Виключено: "+rejected));
        const daylight=site.daylight;
        if(daylight){const ds=element("div","weather-stats");for(const [label,v,u] of [["Архів",daylight.archive_kwh,"кВт·год"],["Прогноз",daylight.forecast_kwh,"кВт·год"],["MAE",daylight.mae_kwh,"кВт·год"],["RMSE",daylight.rmse_kwh,"кВт·год"],["WAPE",daylight.wape_pct,"%"]]){const t=element("div","weather-stat");add(t,element("small","",label),element("strong","",fmt(v)+(v==null?"":" "+u)));ds.appendChild(t);}
          add(out,element("h3","","Точність за світлий час доби"),element("p","subtle",daylight.state==="location_unavailable"?"Немає координат для геометричної оцінки.":daylight.matched_hours+" / "+daylight.completed_hours+" завершених годин із Сонцем над горизонтом (5-хвилинні геометричні проби). Нульові прогнози та вимірювання не виключаються."),ds);}
        const cal=site.calibration;
        if(cal) add(out,element("h3","","Готовність до калібрування"),element("p","subtle",(cal.state==="candidate_data_sufficient"?"Критерії обсягу кандидатних даних виконано.":"Недостатньо кандидатних даних.")+" Діб з додатними парами: "+cal.positive_matched_days+" / "+cal.minimum_positive_days+" · годин: "+cal.positive_matched_hours+" / "+cal.minimum_positive_hours+" · покриття додатного прогнозу: "+fmt(cal.predicted_positive_coverage_pct)+"% (мін. "+cal.minimum_predicted_positive_coverage_pct+"%). Автоматичне калібрування не виконується; фізичні межі та геометрія потребують перевірки."));
      }
      add(out,element("p","subtle","MAE — середня абсолютна похибка; RMSE — середньоквадратична; WAPE — сума абсолютних похибок відносно сумарної архівної енергії. Додатне зміщення означає завищений прогноз. Це зіставлення з архівом, не незалежна фізична верифікація."),solarExportButton(data,"pv-forecast-accuracy"));
    }catch(_){if(current(cycle)&&token===rev&&box.open)out.replaceChildren(createEmpty("Оцінка недоступна","Повторіть запит."));}
    finally{if(token===rev)run.disabled=false;}
  };
}
// Side elevation and azimuth are independent projections, not a site plan.
function arrayGeometryPreview(controls,profile){
  const wrap=element("section","solar-array-geometry"),grid=element("div","solar-array-geometry-grid"),ns="http://www.w3.org/2000/svg";
  grid.style.display="grid";grid.style.gridTemplateColumns="repeat(auto-fit,minmax(min(100%, 260px),1fr))";grid.style.gap="12px";
  add(wrap,element("h3","","Орієнтація масивів PV1 / PV2"),element("p","subtle","Нахил від горизонталі (0–180°; понад 90° — лицьова нормаль спрямована частково вниз); азимут нормалі від півночі за годинниковою стрілкою. Схеми показують поточні сценарні кути, не розміри або розташування панелей на будівлі."),grid);
  const read=(field,min,max)=>field.value.trim()!==""&&field.validity?.valid!==false&&Number.isFinite(Number(field.value))&&Number(field.value)>=min&&Number(field.value)<=max?Number(field.value):null;
  for(const slot of [1,2]){
    const card=element("section","solar-array-geometry-card"),svg=document.createElementNS(ns,"svg"),status=element("p","subtle"),source=element("p","subtle");
    const color=solarColor(slot===1?"deye1":"deye2");
    card.style.border="1px solid currentColor";card.style.borderRadius="12px";card.style.padding="12px";card.style.minWidth="0";
    status.setAttribute("aria-live","polite");svg.setAttribute("viewBox","0 0 320 168");svg.setAttribute("width","100%");svg.setAttribute("role","img");
    const saved=profile?.geometry_scenario?null:profile?.state==="configured"?profile.profile?.arrays?.find(a=>a.slot===slot):null;
    const estimate=profile?.scenario?.state==="estimated"?profile.scenario.arrays.find(a=>a.slot===slot):null;
    const node=(tag,attrs,txt)=>{const n=document.createElementNS(ns,tag);for(const [k,v] of Object.entries(attrs))n.setAttribute(k,String(v));if(txt!=null)n.textContent=txt;svg.appendChild(n);return n;};
    const render=()=>{
      const tilt=read(controls["tilt"+slot],0,180),az=read(controls["azimuth"+slot],0,360),kwp=read(controls["kwp"+slot],.01,1000),r=Math.PI/180;
      const valid=tilt!==null&&az!==null;
      svg.replaceChildren();
      svg.setAttribute("aria-label","PV"+slot+" · "+(valid?"нахил "+tilt+"°, азимут "+(az%360)+"°":"некоректна геометрія"));
      node("text",{x:78,y:15,fill:"currentColor","font-size":12,"text-anchor":"middle"},"Нахил");
      node("text",{x:238,y:15,fill:"currentColor","font-size":12,"text-anchor":"middle"},"Азимут");
      node("line",{x1:12,x2:145,y1:124,y2:124,stroke:"currentColor",opacity:.35});
      node("circle",{cx:238,cy:84,r:47,fill:"none",stroke:"currentColor",opacity:.25});
      for(const [x,y,label] of [[238,31,"Пн"],[296,88,"Сх"],[238,143,"Пд"],[180,88,"Зх"]])node("text",{x,y,fill:"currentColor","font-size":11,"text-anchor":"middle"},label);
      if(valid){
        const pivot=tilt<=90?31:78,length=tilt<=90?88:60,x=pivot+length*Math.cos(tilt*r),y=124-length*Math.sin(tilt*r),ax=238+40*Math.sin(az*r),ay=84-40*Math.cos(az*r);
        node("path",{d:"M"+pivot+" 124 L"+x+" "+y+" L"+x+" 124 Z",fill:color,opacity:.12});
        node("line",{x1:pivot,y1:124,x2:x,y2:y,stroke:color,"stroke-width":9,"stroke-linecap":"round"});
        node("line",{x1:238,y1:84,x2:ax,y2:ay,stroke:color,"stroke-width":3});
        const left=[ax-10*Math.sin((az+32)*r),ay+10*Math.cos((az+32)*r)],right=[ax-10*Math.sin((az-32)*r),ay+10*Math.cos((az-32)*r)];
        node("polygon",{points:ax+","+ay+" "+left.join(",")+" "+right.join(","),fill:color});
        node("circle",{cx:238,cy:84,r:3,fill:color});
        node("text",{x:78,y:151,fill:"currentColor","font-size":15,"text-anchor":"middle"},pretty(tilt,1)+"°");
        node("text",{x:238,y:159,fill:"currentColor","font-size":15,"text-anchor":"middle"},pretty(az%360,1)+"°");
      }
      status.textContent=valid?"Нахил "+pretty(tilt,1)+"° · азимут "+pretty(az%360,1)+"° · DC "+(kwp===null?"—":pretty(kwp,3)+" кВтₚ"):"Вкажіть допустимі кути.";
      const tags=[];
      for(const [key,value] of [["tilt",tilt],["azimuth",az],["kwp",kwp]]){
        const label={tilt:"Нахил",azimuth:"Азимут",kwp:"DC"}[key],v=key==="azimuth"&&value!==null?value%360:value;
        tags.push(label+": "+(v===null?"не задано":saved?.confirmed?.includes(key)&&saved[key]===v?"підтверджено":key==="kwp"&&estimate?.kwp===v?"оцінка":"сценарій"));
      }
      source.textContent=tags.join(" · ");
    };
    for(const key of ["tilt","azimuth","kwp"])controls[key+slot].addEventListener("input",render);
    add(card,element("h4","","PV"+slot),svg,status,source);grid.appendChild(card);render();
  }
  return wrap;
}
function renderPvTopology(host,profile){
  const t=profile?.topology;
  if(t?.state!=="configured"){
    const title=!profile||t?.state==="configuration_error"||profile.state==="configuration_error"?"Паспорт PV недоступний":"Паспорт PV не опубліковано";
    const note=title==="Паспорт PV не опубліковано"?"Адміністратор має опублікувати фізичну топологію. Генерація Deye не є вимірюванням окремих геометричних масивів.":"Перевірте конфігурацію топології або доступність API.";
    const notice=createEmpty(title,note);notice.classList.add("pv-topology-notice");host.prepend(notice);
    return;
  }
  const box=element("section","product-analytics pv-topology"),stats=element("div","weather-stats");
  add(box,element("h2","","Фізична конфігурація СЕС"),element("p","subtle",t.module.model+" · "+pretty(t.module.wp,0)+" Вт · паспорт, не поточна генерація"));
  for(const [label,value] of [["Встановлена DC потужність",pretty(t.total_kwp,2)+" кВтₚ"],["Фотомодулі",String(t.total_panels)],["Фізичні стрінги",String(t.total_strings)],["Активні за монтажем MPPT",t.trackers.filter(x=>x.strings>0).length+" / "+t.trackers.length]]){
    const tile=element("div","weather-stat");add(tile,element("small","",label),element("strong","",value));stats.appendChild(tile);
  }
  box.appendChild(stats);
  const grid=element("div","weather-stats");
  for(const inv of t.inverters){
    const card=element("article","product-phase-card");
    add(card,element("h3","","Deye №"+inv.slot+" · "+(inv.slot===1?"MASTER":"SLAVE")),element("p","subtle",inv.panels+" панелей · "+pretty(inv.kwp,2)+" кВтₚ · "+inv.strings+" стрінги"));
    for(const tr of t.trackers.filter(x=>x.slot===inv.slot)){
      const detail=element("section","pv-tracker-card"),heading=element("h4","","MPPT "+tr.mppt);detail.dataset.pvTracker=tr.slot+"-"+tr.mppt;detail.dataset.connected=String(tr.strings>0);
      add(detail,heading,element("p","subtle",tr.strings?tr.strings+" × "+tr.panels_per_string+" панелей · "+pretty(tr.kwp,2)+" кВтₚ":"Не підключено (штатний стан)"));
      if(tr.strings){
        for(const string of t.physical_strings.filter(s=>s.slot===tr.slot&&s.mppt===tr.mppt)){
          const row=element("div","product-phase-row");row.dataset.pvString=string.id;
          add(row,element("span","","Стрінг "+string.number+" · "+string.panels+" послідовно"),element("strong","",pretty(string.kwp,2)+" кВтₚ"));detail.appendChild(row);
          const modules=element("div","pv-string-modules");modules.dataset.plane=String(tr.plane);modules.dataset.panels=String(string.panels);
          for(let i=0;i<string.panels;i++)modules.appendChild(element("span","pv-module-icon"));
          detail.appendChild(modules);
        }
        detail.appendChild(element("p","subtle","STC · Vmpp "+pretty(tr.vmpp_v,1)+" В · Voc "+pretty(tr.voc_v,1)+" В · Impp "+pretty(tr.impp_a,2)+" А · Isc "+pretty(tr.isc_a,2)+" А"));
        detail.appendChild(element("p","subtle","Геометричний масив "+tr.plane+(t.orientation_state==="provisional"?" · гіпотеза":"")));
        if(tr.strings>1)detail.appendChild(element("p","subtle","Струм MPPT сумарний; окремі струми стрінгів не вимірюються."));
      }
      card.appendChild(detail);
    }
    grid.appendChild(card);
  }
  box.appendChild(grid);
  const planes=element("div","weather-stats");
  for(const p of t.planes){
    const tile=element("div","weather-stat");
    add(tile,element("small","","Геометричний масив "+p.plane),element("strong","",pretty(p.kwp,2)+" кВтₚ"),
      element("small","subtle",p.panels+" панелей · "+p.azimuth+"° / "+p.tilt+"°"),
      element("small","subtle",p.trackers.map(x=>"Deye №"+x.slot+" / MPPT "+x.mppt).join(" + ")));planes.appendChild(tile);
  }
  add(box,element("h3","","Геометричні масиви (не інвертори)"),planes,element("p","subtle",t.orientation_state==="provisional"?"Прив’язка орієнтації — попередня гіпотеза V151.1; фізичні стрінги підтверджені монтажниками.":"Прив’язка геометрії підтверджена в паспорті."));
  host.prepend(box);
}
function renderPoaScenario(cycle,host=main,profile=null,archiveDay=()=>sharedDay(Date.now())){
  const geometry=profile?.geometry_scenario?.basis==="geometry_plane";
  if(geometry){
    const g=profile.geometry_scenario;
    profile={...profile,parameters:g.parameters,scenario:{state:"estimated",arrays:g.planes.map(p=>({slot:p.plane,panel_count:p.panels,module_wp:profile.topology.module.wp,kwp:p.kwp}))}};
  }
  const modelLabel=slot=>geometry?"Масив "+slot:"Deye "+slot;
  const box=element("details","product-analytics product-poa-history"),tools=element("div","product-analytics-controls"),body=element("div","");
  box.appendChild(element("summary","","Опромінення площини панелей · сценарний розрахунок"));
  const period=settingsField(tools,"Період","month","select",[["day","Доба"],["month","Місяць"],["year","Рік"]]);
  const date=settingsField(tools,"Дата",archiveDay(),"date");date.min="2025-01-01";
  const controls={};
  for(const [key,label,value,min,max,step] of [["tilt1","Deye 1 · нахил, °","51",0,180,1],["azimuth1","Deye 1 · азимут, °","198",0,360,1],["kwp1","Deye 1 · DC кВтп","",.01,1000,.01],["pr1","Deye 1 · PR","0.8",.1,1,.01],["tilt2","Deye 2 · нахил, °","85",0,180,1],["azimuth2","Deye 2 · азимут, °","108",0,360,1],["kwp2","Deye 2 · DC кВтп","",.01,1000,.01],["pr2","Deye 2 · PR","0.8",.1,1,.01],["albedo","Альбедо","0.2",0,1,.01],["beam_transmission1","PV1 · пропускання прямого, 0–1","1",0,1,.01],["diffuse_transmission1","PV1 · пропускання розсіяного, 0–1","1",0,1,.01],["beam_transmission2","PV2 · пропускання прямого, 0–1","1",0,1,.01],["diffuse_transmission2","PV2 · пропускання розсіяного, 0–1","1",0,1,.01]]){
    const estimate=key.startsWith("kwp")&&profile?.scenario?.state==="estimated"?profile.scenario.arrays.find(a=>a.slot===Number(key.slice(3))):null;
    const preset=profile?.parameters?.[key]??estimate?.kwp;
    const field=settingsField(tools,geometry?label.replace(/Deye ([12])/g,"Масив $1"):label,profile?.parameters&&key in profile.parameters?String(preset??""):value,"number");field.min=String(min);field.max=String(max);field.step=String(step);controls[key]=field;
  }
  for(const slot of [1,2]){
    const field=settingsField(tools,"PV"+slot+" · горизонт, 12 кутів (°)","0,0,0,0,0,0,0,0,0,0,0,0","text");
    field.maxLength=120;field.pattern="[0-9]{1,2}(?:[.][0-9])?(?:,[0-9]{1,2}(?:[.][0-9])?){11}";
    field.title="Від півночі за годинниковою стрілкою: 0°, 30° … 330°; висота перешкоди 0–90°, десяткова крапка";
    controls["horizon"+slot]=field;
  }
  const button=element("button","rv7-range","Розрахувати");button.type="button";tools.appendChild(button);
  const methodNote=element("details","poa-method-note");methodNote.appendChild(element("summary","","Як читати параметри сценарію"));methodNote.appendChild(element("p","subtle","Редаговані параметри інженерного сценарію. Азимут від півночі за годинниковою стрілкою. Оцінені потужності з окремого сценарію використовуються лише тут, не як паспортні дані. Пропускання 1 = без додаткового затінення, 0 = повне блокування відповідної складової. Горизонт: 12 кутових висот перешкод через 30° азимуту (0°, 30° … 330°), через кому, десяткова крапка. Нулі — без додаткової перешкоди. Пряме сонце нижче інтерпольованого горизонту блокується. Сталі коефіцієнти та горизонт — сценарні, не виміряна тінь. Розсіяне коригується лише окремим коефіцієнтом, відбите не змінюється. Сніг, локальні тіні на окремих модулях та електричний mismatch не моделюються. Для фізичних площин історична оцінка використовує обраний температурний режим; Температурна модель, NOCT, Gamma та сценарний AC-ліміт спільні з оптимізатором."));
  add(box,methodNote,tools);host.appendChild(box);
  const profileNote=element("p","subtle",profile?.state==="configured"?"Завантажено збережений інженерний профіль. Зміни полів діють лише в поточному сценарії.":profile?.state==="configuration_error"?"Помилка профілю: використано лише явні сценарні значення.":"Профіль не збережено: використовуються сценарні припущення.");
  box.appendChild(profileNote);
  if(geometry)box.appendChild(element("p","subtle","Геометричні масиви 1/2 не є Deye №1/2. Потужності 660 Вт із паспорта; прив’язка орієнтації — "+(profile.topology.orientation_state==="provisional"?"гіпотеза":"підтверджена")+". AC-ліміти площин не є лімітами інверторів."));
  box.appendChild(element("p","subtle","Базовий стан об’єкта: PV1 не має затінення (за інформацією власника); горизонт 0° та оптичні коефіцієнти затінення 1. Для PV2 затінення не уточнено. Редагування цих параметрів є лише моделюванням альтернативного сценарію."));
  box.appendChild(arrayGeometryPreview(controls,profile));

  if(profile?.scenario?.state==="estimated"){
    for(const a of profile.scenario.arrays){
      box.appendChild(element("p","subtle","PV"+a.slot+" · сценарна оцінка: "+a.panel_count+" × "+a.module_wp+" Вт = "+pretty(a.kwp,3)+" кВтп. Не паспортна потужність; не активує прогноз."));
    }
  }else if(profile?.scenario?.state==="configuration_error")box.appendChild(element("p","subtle","Помилка окремого сценарію: оцінені потужності не підставлено."));
  if(!geometry&&profile?.state==="configured")for(const a of profile.profile.arrays)box.appendChild(element("p","subtle","Deye №"+a.slot+" · підтверджено: "+(a.confirmed.map(k=>({tilt:"нахил",azimuth:"азимут",kwp:"DC потужність",ac_limit_kw:"AC ліміт"}[k]||k)).join(", ")||"жодного фізичного параметра")+"; PR — модельний коефіцієнт."));
  let rev=0;
  const fmt=(x,f=1)=>x==null?"—":pretty(Number(x)*f,2);
  async function refresh(){
    const token=++rev;
    if(!box.open||!scenarioCharts.open||!current(cycle))return;
    if(!/^\d{4}-\d{2}-\d{2}$/.test(date.value)||Object.entries(controls).some(([k,v])=>(!k.startsWith("kwp")&&v.value.trim()==="")||v.validity?.valid===false)){
      body.replaceChildren(createEmpty("Перевірте параметри","Вкажіть допустимі кути, PR та альбедо."));return;
    }
    const query=new URLSearchParams({period:period.value,date:date.value});
    if(geometry){query.set("basis","geometry_plane");query.set("thermal",thermal.value);for(const [key,control] of Object.entries(ac))if(!key.startsWith("tilt_"))query.set(key,control.value);}
    for(const [key,control] of Object.entries(controls))query.set(key,control.value);
    body.replaceChildren(element("p","subtle","Розрахунок за погодинним CAMS…"));
    try{
      const data=await api("/weather/poa?"+query);
      if(!current(cycle)||token!==rev||!box.open||!scenarioCharts.open)return;
      clear(body);
      if(data.state!=="available"){body.appendChild(createEmpty("Немає розрахунку","Потрібні дані CAMS за вибраний період."));return;}
      const s=data.summary,stats=element("div","weather-stats");
      function tile(label,value,note){const item=element("div","weather-stat");add(item,element("small","",label),element("strong","",value),element("small","subtle",note));stats.appendChild(item);}
      for(const a of s.arrays){
        const v=a.available_values,p=data.scenario.arrays.find(x=>x.slot===a.slot),coverage=a.hours+" / "+a.expected_hours+" год"+(a.hours===a.expected_hours?"":" · частково");
        tile(modelLabel(a.slot)+" · POA",fmt(v.poa_wh_m2,.001)+" кВт·год/м²",coverage+" · "+p.tilt+"° / "+p.azimuth+"°");
        tile(modelLabel(a.slot)+" · питомий виробіток",fmt(v.specific_kwh_kwp)+" кВт·год/кВтп",coverage+" · сценарій");
        tile(modelLabel(a.slot)+" · виробіток",v.scenario_kwh==null?"—":fmt(v.scenario_kwh)+" кВт·год",p.kwp==null?"Потрібна DC потужність":coverage+" · без обмеження AC");
      }
      tile((geometry?"Два масиви · сценарний виробіток":"Два Deye · сценарний виробіток"),s.available_total_kwh==null?"—":fmt(s.available_total_kwh)+" кВт·год",s.common_hours+" / "+s.expected_hours+" спільних год");
      add(body,stats,solarExportButton(data,"poa-scenario"));
      const b=data.buckets,first=Date.parse(b[0]?.start),last=Date.parse(b.at(-1)?.end);
      const graphOptions=[];
      for(const [key,label,unit,factor] of [["poa_wh_m2","Опромінення площин","кВт·год/м²",.001],["specific_kwh_kwp","Питомий виробіток","кВт·год/кВтп",1],["scenario_kwh","Сценарний виробіток","кВт·год",1]]){
        const lines=[1,2].map(slot=>({label:modelLabel(slot),key:"pv_power",slot,color:solarColor(slot===1?"deye1":"deye2"),dashed:slot===2,points:b.map(x=>{const v=x.arrays.find(a=>a.slot===slot)[key];return {observed_at_utc:x.start,value_decimal:v==null?null:v*factor};})}));
        if(lines.some(l=>l.points.some(p=>p.value_decimal!=null)))graphOptions.push([label,unit,lines]);
      }
      for(const slot of [1,2]){
        const lines=[["beam_wh_m2","Пряме"],["diffuse_wh_m2","Розсіяне"],["reflected_wh_m2","Відбите"]].map(([key,label],i)=>({label,key:"pv_power",slot:i+1,color:solarColor(["beam","diffuse","reflected"][i]),dashed:i===2,points:b.map(x=>{const v=x.arrays.find(a=>a.slot===slot)[key];return {observed_at_utc:x.start,value_decimal:v==null?null:v/1000};})}));
        if(lines.some(l=>l.points.some(p=>p.value_decimal!=null)))graphOptions.push([modelLabel(slot)+" · компоненти POA","кВт·год/м²",lines]);
      }
      if(graphOptions.length){const picker=settingsField(body,"Графік сонячного сценарію","0","select",graphOptions.map(([label],i)=>[String(i),label]));const graph=element("div","solar-scenario-plot");body.appendChild(graph);function draw(){const selected=graphOptions[Number(picker.value)];if(!selected)return;const [label,unit,lines]=selected;graph.replaceChildren(element("h3","",label),multiDeviceChart(lines,unit,first,last));}picker.addEventListener("change",draw);draw();}
      body.appendChild(element("p","subtle","CAMS Radiation Service v4.6 · геометрія NOAA, ізотропна модель неба, погодинна енергія DNI розподілена рівномірно протягом сонячної частини години. Неповні інтервали на графіках залишено порожніми."));
    }catch(_error){if(current(cycle)&&token===rev)body.replaceChildren(createEmpty("Розрахунок недоступний","Перевірте параметри або повторіть запит."));}
  }
  box.addEventListener("toggle",()=>{if(box.open&&scenarioCharts.open)refresh();});

  const optTools=element("div","product-analytics-controls"),optBody=element("div","");
  const optPeriod=settingsField(optTools,"Оптимізація","season","select",[["month","Місяць"],["season","Сезон"],["year","Рік"]]);
  optPeriod.setAttribute("aria-label","Оптимізація");
  const thermal=settingsField(optTools,"Температурна модель",geometry?"1":"0","select",[["0","Без окремої корекції"],["1","NASA · температурна корекція"]]);
  const ac={};
  for(const slot of [1,2])for(const [key,label,value,min,max,step] of [["noct","NOCT, °C",45,25,75,.5],["gamma","Температурний коефіцієнт, 1/°C",-.0035,-.02,0,.0001]]){
    const field=settingsField(optTools,"PV"+slot+" · "+label,String(profile?.parameters?.[key]??value),"number");field.min=String(min);field.max=String(max);field.step=String(step);ac[key+slot]=field;
  }
  for(const slot of [1,2]){
    const field=settingsField(optTools,geometry?modelLabel(slot)+" · сценарний AC ліміт, кВт":"Deye "+slot+" · AC ліміт, кВт",String(profile?.parameters?.["ac"+slot]??""),"number");
    field.min=".01";field.max="1000";field.step=".01";ac["ac"+slot]=field;
  }
  if(geometry)for(const slot of [1,2]){
    for(const [key,label,value] of [["tilt_min","мін. нахил сценарію, °","0"],["tilt_max","макс. нахил сценарію, °","95"]]){
      const field=settingsField(optTools,modelLabel(slot)+" · "+label,value,"number");field.min="0";field.max="180";field.step="1";field.required=true;ac[key+slot]=field;
    }
  }
  const optimize=element("button","rv7-range",geometry?"Порівняти кути сценарію":"Порівняти 19 кутів");optimize.type="button";optTools.appendChild(optimize);
  add(box,element("h3","",geometry?"Оптимізація нахилу · межі окремих площин":"Оптимізація нахилу · 0–90°"),element("p","subtle","Однакові години CAMS для всіх кандидатів і фактичного базового кута. Межі є розрахунковими, а не дозволом змінювати механічний нахил. Зима — грудень–лютий. За температурної корекції PR означає решту втрат; NOCT і температурний коефіцієнт задаються окремо для PV1 та PV2; початкові значення однакові, не паспортні. Зміни кута — лише математичні сценарії, зокрема для фасадного масиву. AC ліміт необов’язковий і потребує DC потужності."),optTools,optBody);
  const scenarioCharts=element("details","solar-scenario-charts");add(scenarioCharts,element("summary","","Графіки опромінення та сценарного виробітку"),body);box.appendChild(scenarioCharts);
  scenarioCharts.addEventListener("toggle",()=>{if(scenarioCharts.open)refresh();});
  button.onclick=()=>{if(!scenarioCharts.open)scenarioCharts.open=true;else refresh();};
  for(const field of [date,period,...Object.values(controls),...(geometry?[thermal,...Object.entries(ac).filter(([k])=>!k.startsWith("tilt_")).map(([,v])=>v)]:[])])field.addEventListener("change",()=>{rev++;body.replaceChildren(element("p","subtle","Параметри змінено. Повторіть розрахунок."));});
  scenarioCharts.addEventListener("toggle",()=>{if(!scenarioCharts.open)rev++;});
  box.addEventListener("toggle",()=>{if(!box.open)rev++;});
  let optRev=0;
  optimize.onclick=async()=>{
    const token=++optRev;
    if(!current(cycle)||!box.open)return;
    if(!/^\d{4}-\d{2}-\d{2}$/.test(date.value)||Object.entries(controls).some(([k,v])=>(!k.startsWith("kwp")&&!v.value.trim())||v.validity?.valid===false)||Object.values(ac).some(v=>v.validity?.valid===false)){
      optBody.replaceChildren(createEmpty("Некоректні параметри","Перевірте дату, кути, PR та потужності."));return;
    }
    const query=new URLSearchParams({date:date.value,period:optPeriod.value,thermal:thermal.value});
    if(geometry)query.set("basis","geometry_plane");
    for(const [k,v] of Object.entries({...controls,...ac}))query.set(k,v.value);
    optBody.replaceChildren(element("p","subtle","Порівняння погодинної генерації…"));
    optimize.disabled=true;
    try{
      const data=await api("/weather/poa/optimize?"+query);
      if(!current(cycle)||token!==optRev||!box.open)return;
      if(data.state!=="available"){optBody.replaceChildren(createEmpty("Немає зіставних годин","Перевірте покриття CAMS та NASA (для температурного режиму)."));return;}
      clear(optBody);
      add(optBody,element("p","subtle",data.hours+" / "+data.expected_hours+" спільних годин · "+(data.complete?"повний період":"неповний період, лише наявні години")));
      optBody.appendChild(solarExportButton(data,"tilt-optimization"));
      const resultSummary=element("div","weather-stats");optBody.appendChild(resultSummary);
      for(const a of data.arrays){const tile=element("div","weather-stat");add(tile,element("small","",modelLabel(a.slot)+" · найкращий серед перевірених кутів"),element("strong","",a.best_tilts.length?a.best_tilts.join("°, ")+"°":"—"),element("small","subtle","Зміна питомого виробітку: "+(a.gain_pct==null?"—":fmt(a.gain_pct)+"%")));resultSummary.appendChild(tile);}
      optBody.appendChild(tiltYieldChart(data.arrays,geometry));
      for(const a of data.arrays){const bounds=data.scenario?.arrays?.find(x=>x.slot===a.slot)?.tilt_bounds,fine=a.fixed_refinement;
        if(bounds)optBody.appendChild(element("p","subtle",modelLabel(a.slot)+" · сценарний діапазон "+bounds.min+"–"+bounds.max+"°; механічні межі не підтверджені."));
        if(fine)optBody.appendChild(element("p","subtle",modelLabel(a.slot)+" · локальне уточнення з кроком 1°: "+fine.tilt+"° · "+fmt(fine.specific_kwh_kwp)+" кВт·год/кВтₚ; не глобальний пошук."));}
      if(data.monthly?.length===12)optBody.appendChild(annualTiltStrategies(data,geometry));
      if(data.site_strategy?.state==="available"){
        const stats=element("div","weather-stats");
        for(const p of data.site_strategy.plans){const tile=element("div","weather-stat");add(tile,element("small","","До "+p.max_changes_per_plane+" змін на площину"),element("strong","",fmt(p.scenario_kwh)+" кВт·год"),element("small","subtle","Приріст "+fmt(p.gain_pct)+"% · змін разом "+p.mechanical_changes_total+" · додатково "+fmt(p.additional_kwh_vs_previous)+" кВт·год"+(p.additional_kwh_per_extra_change==null?"":" · "+fmt(p.additional_kwh_per_extra_change)+" кВт·год/дод. зміну")));stats.appendChild(tile);}
        add(optBody,element("h3","","Сумарний сценарій двох площин"),stats);
      }
      for(const a of data.arrays){
        add(optBody,element("h3","",modelLabel(a.slot)+" · "+(a.best_tilts.length?"найкращий серед перевірених: "+a.best_tilts.join("°, ")+"°":"немає позитивного виробітку")),element("p","subtle","Базовий нахил "+a.baseline.tilt+"° · зміна питомого виробітку: "+(a.gain_pct==null?"—":fmt(a.gain_pct)+"%")));
        const wrap=element("div",""),table=element("table","");wrap.style.overflowX="auto";
        const head=element("thead",""),tr=element("tr","");
        for(const label of ["Нахил","POA, кВт·год/м²","кВт·год/кВтп","кВт·год"])tr.appendChild(element("th","",label));
        head.appendChild(tr);table.appendChild(head);
        const rows=element("tbody","");
        for(const c of a.candidates){
          const r=element("tr","");
          for(const val of [c.tilt+"°"+(a.best_tilts.includes(c.tilt)?" ★":""),fmt(c.poa_wh_m2,.001),fmt(c.specific_kwh_kwp),fmt(c.scenario_kwh)])r.appendChild(element("td","",val));
          rows.appendChild(r);
        }
        table.appendChild(rows);wrap.appendChild(table);const detail=element("details","solar-candidate-details");add(detail,element("summary","",modelLabel(a.slot)+" · таблиця перевірених кутів"),wrap);optBody.appendChild(detail);
      }
    }catch(_error){if(current(cycle)&&token===optRev&&box.open)optBody.replaceChildren(createEmpty("Оптимізація недоступна","Перевірте, зокрема, DC потужність при заданому AC ліміті."));}
    finally{if(token===optRev)optimize.disabled=false;}
  };
  for(const field of [date,optPeriod,thermal,...Object.values(controls),...Object.values(ac)])field.addEventListener("change",()=>{
    optRev++;optimize.disabled=false;optBody.replaceChildren(element("p","subtle","Параметри змінено. Повторіть розрахунок."));
  });
  box.addEventListener("toggle",()=>{if(!box.open){optRev++;optimize.disabled=false;}});
  renderYearComparison(cycle,host,controls,thermal,ac,geometry);
  renderMultiyearOptimization(cycle,host,controls,thermal,ac,geometry);
  renderPvResourceComparison(cycle,host,controls,thermal,ac,date,period,geometry);
  renderForecastAccuracy(cycle,host,archiveDay);
}
function renderEnergyHeatmap(cycle,host,initialMetric,preloadedDevices=null){
  const box=element("details","product-analytics energy-month-heatmap"),tools=element("div","product-analytics-controls"),out=element("div","");
  const month=settingsField(tools,"Місяць теплової карти",sharedDay(Date.now()).slice(0,7),"month");
  const labels={pv:"PV · обидва Deye",pv1:"PV · Deye №1",pv2:"PV · Deye №2",load:"Офіс",import:"Імпорт мережі",export:"Експорт мережі",charge:"Заряд АКБ",discharge:"Розряд АКБ"};
  const metric=settingsField(tools,"Показник теплової карти",initialMetric,"select",Object.entries(labels));
  const run=element("button","rv7-range","Побудувати карту");run.type="button";
  add(tools,run);add(box,element("summary","","Погодинна теплова карта · місяць"),tools,out);host.appendChild(box);
  const fmt=v=>v==null?"—":pretty(Number(v),3);
  const states={exact:"Точні межі",estimated:"Оцінені межі · повне покриття",partial:"Частковий інтервал",missing:"Недостатньо записів",invalid:"Некоректні дані",reset:"Зменшення лічильника",unaligned:"Несинхронні межі",future:"Майбутня година"};
  const exactHeatmapFallback=data=>{
    if(data?.method!=="exact_counter_windows_no_extrapolation"||data.metric!==metric.value||!Array.isArray(data.cells)||!data.summary)return data;
    const expectedSlots=metric.value==="pv1"?[1]:metric.value==="pv2"?[2]:[1,2];
    if(data.cells.some(c=>!Array.isArray(c.readings)||JSON.stringify(c.readings.map(r=>r.slot))!==JSON.stringify(expectedSlots)))return data;
    const stateMap={full:"exact",partial:"partial",missing:"missing",invalid:"invalid",reset:"reset",unaligned:"unaligned"};
    const cells=data.cells.map(c=>{
      const state=stateMap[c.state]||c.state;
      const duration=Date.parse(c.end)-Date.parse(c.start);
      const readings=c.readings.map(r=>{
        const first=Date.parse(r.first_at),last=Date.parse(r.last_at);
        const coverage=r.status==="full"?100:Number.isFinite(first)&&Number.isFinite(last)&&duration>0?Math.max(0,Math.min(100,(last-first)/duration*100)):null;
        return {...r,state:stateMap[r.status]||r.status,coverage_pct:coverage,covered_kwh:r.value??null,
          reasons:r.status==="missing"?["gap"]:r.status==="invalid"?["invalid"]:r.status==="reset"?["reset"]:[]};
      });
      return {...c,state,value:state==="exact"?c.value:null,readings};
    });
    const counts={};for(const cell of cells)counts[cell.state]=(counts[cell.state]||0)+1;
    return {...data,state:cells.some(c=>c.state==="exact"||c.state==="partial")?"available":"no_data",
      counter_scope:expectedSlots.length===2?"branch_gross_sum":"single_branch",physical_scope_verified:false,source_slots:expectedSlots,
      summary:{expected_hours:cells.length,counts,exact_total_kwh:data.summary.full_total_kwh,
        estimated_total_kwh:null,complete_total_kwh:data.summary.full_total_kwh,complete_max_kwh:data.summary.full_max_kwh},cells};
  };
  const complete=c=>["exact","estimated"].includes(c.state);
  let rev=0,initialMonth=true;
  function invalidate(){rev++;run.disabled=false;out.replaceChildren(element("p","subtle","Параметри змінено. Побудуйте карту."));}
  month.onchange=()=>{initialMonth=false;invalidate();};
  metric.onchange=invalidate;
  async function refresh(){
    if(!current(cycle)||!box.open||!/^\d{4}-\d{2}$/.test(month.value))return;
    const token=++rev;run.disabled=true;out.replaceChildren(element("p","subtle","Читання погодинних лічильників…"));
    try{
      const today=sharedDay(Date.now());
      if(month.value>today.slice(0,7)){
        out.replaceChildren(createEmpty("Майбутній місяць","Теплова карта доступна до поточної дати."));
        return;
      }
      if(initialMonth){
        const devices=preloadedDevices||await fetchParallelDevices(cycle).catch(()=>[]);
        if(!current(cycle)||token!==rev||!box.open)return;
        initialMonth=false;
        const key=({pv:"pv_energy_total",pv1:"pv_energy_total",pv2:"pv_energy_total",load:"load_energy_total",import:"grid_import_total",export:"grid_export_total",charge:"battery_charge_total",discharge:"battery_discharge_total"})[metric.value];
        const sources=(metric.value==="pv1"?[1]:metric.value==="pv2"?[2]:[1,2]).map(slot=>[slot,key]);
        const stamps=sources.map(([slot,key])=>Date.parse(devices?.find(d=>Number(d.slot_no)===slot)?.values?.[key]?.observed_at_utc)).filter(Number.isFinite);
        if(stamps.length)month.value=sharedDay(Math.min(...stamps)).slice(0,7);
      }
      if(month.value>sharedDay(Date.now()).slice(0,7)){
        out.replaceChildren(createEmpty("Майбутній місяць","Теплова карта доступна до поточної дати."));
        return;
      }
      let data=await api("/energy/heatmap?"+new URLSearchParams({month:month.value,metric:metric.value,method:"branch-bounded-v1"}));
      if(!current(cycle)||token!==rev||!box.open)return;
      const expectedSlots=metric.value==="pv1"?[1]:metric.value==="pv2"?[2]:[1,2];
      if(!["bounded_linear_counter_boundary_v1","exact_counter_windows_no_extrapolation"].includes(data.method)||data.state==="unavailable"||data.state==="sample_limit"||data.metric!==metric.value||data.counter_scope!==(expectedSlots.length===2?"branch_gross_sum":"single_branch")||data.physical_scope_verified!==false||JSON.stringify(data.source_slots)!==JSON.stringify(expectedSlots)){
        out.replaceChildren(createEmpty("Карта недоступна",["unavailable","sample_limit"].includes(data?.state)?"Читання місячного архіву лічильників перервано за обмеженням часу або обсягу. Натисніть «Побудувати карту», щоб повторити, або оберіть попередній місяць.":"Не вдалося отримати повну контрольовану вибірку лічильників."));return;
      }
      const rawSummary=data.summary,allCells=data.cells,currentMonth=today.slice(0,7);
      if(!rawSummary||!Array.isArray(allCells)||allCells.length!==rawSummary.expected_hours||allCells.some(c=>!Object.hasOwn(states,c.state)||!Array.isArray(c.readings)||JSON.stringify(c.readings.map(r=>r.slot))!==JSON.stringify(expectedSlots)||(complete(c)?c.value==null||!Number.isFinite(Number(c.value))||Number(c.value)<0:c.value!=null)))throw Error("Invalid bounded heatmap");
      const cells=allCells.filter(c=>month.value<currentMonth||c.day<=today),counts={};
      for(const c of cells)counts[c.state]=(counts[c.state]||0)+1;
      const exactCells=cells.filter(c=>c.state==="exact"),estimatedCells=cells.filter(c=>c.state==="estimated"),completeCells=cells.filter(complete);
      const sumCells=xs=>xs.reduce((total,c)=>total+Number(c.value||0),0),peak=Math.max(0,...completeCells.map(c=>Number(c.value||0)));
      const s={...rawSummary,expected_hours:cells.length,counts,exact_total_kwh:sumCells(exactCells),
        estimated_total_kwh:sumCells(estimatedCells),complete_total_kwh:sumCells(completeCells),complete_max_kwh:peak};
      out.replaceChildren(element("p","subtle",labels[data.metric]+" · "+(counts.exact||0)+" точних · "+(counts.estimated||0)+" оцінених · "+(counts.partial||0)+" часткових · "+(counts.missing||0)+" без даних · "+((counts.invalid||0)+(counts.reset||0)+(counts.unaligned||0))+" відхилених · "+(counts.future||0)+" майбутніх із "+s.expected_hours+" годин."));
      add(out,element("p","subtle","Підсумок точних: "+fmt(s.exact_total_kwh)+" · оцінених: "+fmt(s.estimated_total_kwh)+" · разом лише повністю покриті: "+fmt(s.complete_total_kwh)+" кВт·год."));
      const legend=element("div","energy-heat-legend");
      for(const [cls,label] of [["zero","0"],["low","Точні межі"],["high","≈ Оцінені межі"],["partial","Часткові"],["missing","Немає даних"],["invalid","Некоректні / зменшення"],["missing","– Майбутні"]]){const item=element("span","");add(item,element("i","energy-heat-swatch "+cls),element("span","",label));legend.appendChild(item);}
      add(out,legend,element("p","subtle",(data.method==="exact_counter_windows_no_extrapolation"?"Резервний розрахунок за точними межами лічильників; неповні години показано окремо, пропуски не екстраполюються. ":"Оцінка меж за сусідніми показами (до 120 с); пропуски не екстраполюються. ")+"У частково покритих клітинках число показує лише суму покритих частин години. Шкала до "+fmt(s.complete_max_kwh)+" кВт·год. Для спільних каналів — валова сума приростів обох гілок; для PV1/PV2 — відповідна гілка. Це не нетто-облік у спільній точці."));
      const lookup=new Map(cells.map(c=>[c.day+"/"+c.hour+"/"+c.fold,c])),days=[...new Set(cells.map(c=>c.day))],folds=new Set(cells.filter(c=>c.fold===1).map(c=>c.hour));
      const cols=Array.from({length:24},(_,h)=>folds.has(h)?[[h,0],[h,1]]:[[h,0]]).flat();
      const scroll=element("div","weather-table-scroll energy-heat-scroll"),table=element("table","energy-heat-table"),head=element("thead",""),tr=element("tr",""),body=element("tbody",""),detail=element("div","energy-heat-detail");
      tr.appendChild(element("th","","Дата"));
      for(const [h,fold] of cols){const header=element("th","",String(h).padStart(2,"0")+(fold?"²":""));header.title=fold?"Повторна година після переходу на зимовий час":"Година за Києвом";tr.appendChild(header);}head.appendChild(tr);
      const buttons=[],positions=new Map();
      function focusCell(button){
        for(const b of buttons)b.tabIndex=b===button?0:-1;
        button.focus({preventScroll:true});
        button.scrollIntoView({block:"nearest",inline:"nearest"});
      }
      function displayEnergy(c){
        if(complete(c))return Number(c.value);
        if(c.state==="partial"){
          const value=c.readings.reduce((sum,r)=>sum+(r.covered_kwh==null?0:Number(r.covered_kwh)),0);
          return Number.isFinite(value)?value:null;
        }
        return null;
      }
      function cellValue(c){
        const value=displayEnergy(c);
        if(value!==null)return pretty(value,1);
        return c.state==="reset"?"↺":c.state==="invalid"?"!":c.state==="future"?"–":"·";
      }
      function cellDescription(c){
        const value=displayEnergy(c);
        return states[c.state]+" · "+(value===null?"немає повного числового значення":fmt(value)+" кВт·год"+(c.state==="partial"?" у покритих частинах":""));
      }
      function select(c,button){
        for(const b of buttons){b.setAttribute("aria-pressed",String(b===button));b.tabIndex=b===button?0:-1;}
        detail.replaceChildren(element("h3","",c.day+" · "+String(c.hour).padStart(2,"0")+":00 · UTC"+c.offset),element("p","",cellDescription(c)));
        for(const r of c.readings){
          add(detail,element("p","subtle","Deye №"+r.slot+" · "+(states[r.state]||r.state)+" · "+fmt(r.value)+" кВт·год · покриття "+fmt(r.coverage_pct)+"% · енергія покритої частини "+fmt(r.covered_kwh)+" кВт·год"));
          if(r.reasons?.length)add(detail,element("small","subtle","Причини: "+r.reasons.map(k=>({gap:"пропуск понад 120 с",invalid:"непридатні записи",reset:"зменшення лічильника",mapping_change:"зміна ревізії",device_missing:"немає пристрою",sample_limit:"ліміт вибірки",implausible_rate:"приріст понад фізичну межу інвертора (дані збережено, у підсумок не включено)"})[k]||k).join(", ")));
          if(r.max_gap_seconds!=null)add(detail,element("small","subtle","Найбільший інтервал між записами: "+pretty(Number(r.max_gap_seconds)/60,1)+" хв"));
          if(r.device&&r.first_at&&r.last_at){const b=element("button","rv7-range","Архів · Deye №"+r.slot);b.type="button";b.onclick=()=>{setRange(Date.parse(c.start),Date.parse(c.end));openArchivePoint(r.key,r.last_at,r.device);};detail.appendChild(b);}
        }
      }
      for(const [di,d] of days.entries()){const row=element("tr","");row.appendChild(element("th","",d.slice(8)+"."+d.slice(5,7)));
        for(const [ci,[h,fold]] of cols.entries()){const td=element("td",""),c=lookup.get(d+"/"+h+"/"+fold);
          if(!c){td.appendChild(element("span","energy-heat-absent","·"));td.title="Немає такої календарної години";}
          else{const b=element("button","energy-heat-cell "+(complete(c)?"full":c.state==="future"?"missing":c.state==="unaligned"?"invalid":c.state)+(complete(c)&&Number(c.value)===0?" zero":"")+(!complete(c)&&c.state==="partial"&&displayEnergy(c)===0?" zero":""),cellValue(c));
            b.type="button";b.title=d+" "+String(h).padStart(2,"0")+":00 UTC"+c.offset+" · "+cellDescription(c);b.setAttribute("aria-label",b.title);b.setAttribute("aria-pressed","false");
            if(complete(c)&&Number(c.value)>0)b.style.setProperty("--heat",Math.round(20+75*(peak?Math.min(1,Number(c.value)/peak):0))+"%");
            b.tabIndex=-1;
            b.onclick=()=>select(c,b);buttons.push(b);positions.set(di+"/"+ci,{button:b,cell:c});
            b.onkeydown=e=>{
              let next=null;
              if(e.key==="Home"||e.key==="End"){
                const indices=Array.from({length:cols.length},(_,i)=>i);
                if(e.key==="End")indices.reverse();
                next=indices.map(i=>positions.get(di+"/"+i)).find(Boolean);
              }else if(["ArrowLeft","ArrowRight","ArrowUp","ArrowDown"].includes(e.key)){
                const vertical=e.key==="ArrowUp"||e.key==="ArrowDown",step=e.key==="ArrowLeft"||e.key==="ArrowUp"?-1:1;
                for(let i=(vertical?di:ci)+step;i>=0&&i<(vertical?days.length:cols.length);i+=step){
                  next=positions.get((vertical?i:di)+"/"+(vertical?ci:i));
                  if(next)break;
                }
              }else return;
              e.preventDefault();
              if(next){select(next.cell,next.button);focusCell(next.button);}
            };
            td.appendChild(b);}
          row.appendChild(td);
        }body.appendChild(row);
      }
      const initial=buttons.find(b=>b.classList.contains("full"))||buttons[0];
      if(initial)initial.tabIndex=0;
      table.setAttribute("aria-label","Погодинна теплова карта. Стрілки переміщують між годинами й днями, Home та End — до початку й кінця дня.");
      add(table,head,body);scroll.appendChild(table);
      add(out,scroll,detail,solarExportButton({...data,summary:s,cells},"energy-heatmap"));
      detail.appendChild(element("p","subtle","Оберіть годину для перегляду покриття та причин виключення. Стрілки — навігація клавіатурою."));
    }catch(_){if(current(cycle)&&token===rev&&box.open)out.replaceChildren(createEmpty("Карта недоступна","Повторіть запит."));}
    finally{if(token===rev)run.disabled=false;}
  }
  run.onclick=refresh;box.addEventListener("toggle",()=>{if(box.open)refresh();else{rev++;run.disabled=false;}});
}
async function renderLoadProfile(host,cycle,devices){
  const device=sharedReferenceDevice(devices);
  if(!device||devices.length!==2){host.textContent="Спільний профіль потребує двох зареєстрованих інверторів.";return;}
  const latest=device.values?.load_power?.observed_at_utc;
  const controls=element("div","grid-day-controls"), body=element("div","load-body"), heat=element("div","load-week");
  const day=settingsField(controls,"Доба за Києвом",sharedDay(latest||Date.now()),"date");
  const heading=element("div","grid-day-head");
  add(heading,element("h2","","Профіль навантаження"),controls);
  add(host,heading,body,heat);
  let revision=0;
  function drawWeek(data){
    heat.replaceChildren(element("h3","","Максимум 5-хвилинних середніх за годину"));
    if(data.references_state==="unavailable")heat.appendChild(element("p","subtle","Історичний коридор і тижнева карта тимчасово недоступні; профіль доби показано повністю."));
    const scroll=element("div","load-week-scroll"), grid=element("div","load-heat");
    const lookup=new Map(data.hours.filter(r=>r.peak!=null&&Number.isFinite(Number(r.peak))).map(r=>[r.day+"/"+r.hour,Number(r.peak)])),
          repeatedHours=new Set(data.hours.filter(r=>r.repeated===true).map(r=>r.day+"/"+r.hour));
    // Display scale taken from the week's own peak (at least 5 kW), not an electrical limit or rating.
    const max=Math.max(5,Math.ceil(Math.max(0,...lookup.values())));
    grid.appendChild(element("span",""));
    for(let h=0;h<24;h++)grid.appendChild(element("span","",String(h).padStart(2,"0")));
    for(const d of data.days){
      grid.appendChild(element("strong","",d.slice(8)+"."+d.slice(5,7)));
      for(let h=0;h<24;h++){
        const cell=element("button","load-hour"),v=lookup.get(d+"/"+h);
        cell.type="button";cell.disabled=v===undefined;
        cell.title=d+" · "+h+":00 · "+(cell.disabled?"Немає вимірювань":pretty(v,2)+" кВт")+(repeatedHours.has(d+"/"+h)?" · година повторюється при переході на зимовий час: максимум із двох":"");
        cell.setAttribute("aria-label",cell.title);
        if(!cell.disabled){
          cell.style.setProperty("--intensity",(16+78*Math.min(1,Math.max(0,v)/max))+"%");
          cell.onclick=()=>{day.value=d;chooseDay(d);refresh(d,h);};
        }
        grid.appendChild(cell);
      }
    }
    scroll.appendChild(grid);
    const coverage=data.week_coverage;
    if(Array.isArray(coverage)&&coverage.length===7&&coverage.every(r=>data.days.includes(r.day)&&Number.isInteger(r.complete_hours)&&Number.isInteger(r.calendar_hours)&&r.calendar_hours>=0&&r.calendar_hours<=25&&r.complete_hours>=0&&r.complete_hours<=r.calendar_hours)){
      const complete=coverage.reduce((n,r)=>n+r.complete_hours,0),expected=coverage.reduce((n,r)=>n+r.calendar_hours,0);
      add(heat,element("p","subtle","Повні години тижня: "+complete+" / "+expected+(expected>0?" ("+pretty(100*complete/expected,1)+"%)":"")+" · враховано лише години, що вже завершилися."));
      for(const row of coverage){
        const label=[...grid.querySelectorAll("strong")].find(e=>e.textContent===row.day.slice(8)+"."+row.day.slice(5,7));
        if(label)label.title="Повні години: "+row.complete_hours+" / "+row.calendar_hours;
      }
    }
    add(heat,scroll,element("small","subtle","Шкала 0–"+max+" кВт за піком тижня (значення не обрізаються) · штрихування — немає повної години."));
  }
  async function refresh(date,hour=null){
    const token=++revision;
    body.textContent="Читання архіву…";
    if(hour===null)heat.replaceChildren();
    if(!date){body.textContent="Оберіть добу.";return;}
    try{
      // Start both independent reads in the same route/revision. The grid
      // result is applied only after the primary profile validates and its
      // own panel exists. Rejection is handled immediately, even if the
      // user changes the date before the primary read completes.
      const profileRequest=api("/load/profile?net=1&day="+encodeURIComponent(date));
      const gridRequest=hour===null
        ? api("/load/profile?net=1&grid_state=only&day="+encodeURIComponent(date)).catch(()=>null)
        : null;
      const data=await profileRequest;
      if(!current(cycle)||revision!==token)return;
      body.replaceChildren();
      if(data.method!=="common_full_5min_means_complete_hour_v1"||data.scope!=="common_eight_stream_estimate"||data.estimated!==true||data.aggregation_verified!==false)throw Error("Common profile contract");
      if(hour===null)drawWeek(data);
      if(hour===null&&data.selected_day_statistics){
        const s=data.selected_day_statistics,fmt=v=>v!=null&&Number.isFinite(Number(v))?pretty(Number(v),2)+" кВт":"—";
        const stats=element("div","weather-stats load-day-stats");
        for(const [label,value,note] of [
          ["Максимум 5-хв середніх",fmt(s.peak_5min_kw),s.complete_5min+" / "+s.calendar_5min+" інтервалів"],
          ["Максимум годинних середніх",fmt(s.peak_hour_mean_kw),s.complete_hours+" / "+s.calendar_hours+" год"],
          ["Нічне базове навантаження (00:00–06:00)",fmt(s.night_median_hour_mean_kw),"медіана повних годинних середніх · "+s.night_complete_hours+" / "+s.night_calendar_hours+" год"]]){
          const card=element("div","weather-stat");add(card,element("small","",label),element("strong","",value),element("small","subtle",note));stats.appendChild(card);
        }
        add(body,stats,element("p","subtle","Миттєві піки не визначаються з усереднених даних."));
      }

      if(hour===null){
        const box=element("section","product-analytics load-grid-state");
        box.appendChild(element("h3","","Споживання Офісу за станом мережі"));
        const content=element("div","");content.appendChild(element("p","subtle","Читання архіву напруги…"));
        box.appendChild(content);body.appendChild(box);
        function paintGridState(g){
        if(!current(cycle)||revision!==token||!box.isConnected)return;
        content.replaceChildren();
        const labels={normal_window:"Напруга і частота в діагностичних межах",all_low:"Усі фази ≤30 В",partial_low:"Частина фаз ≤30 В",outside_window:"Інші відхилення напруги / частоти",unknown:"Невизначений стан / перехід"};
        const validNum=v=>v!==null&&v!==undefined&&v!==""&&typeof v!=="boolean"&&Number.isFinite(Number(v))&&Number(v)>=0;
        const duration=v=>validNum(v)?pretty(Number(v)/3600,3)+" год":"—";
        const energy=v=>validNum(v)?pretty(Number(v),3)+" кВт·год":"—";
        const valid=g?.method==="master_voltage_endpoint_full_utc5_v1"&&g.source_slot===1&&g.outage_verified===false&&g.aggregation_verified===false&&g.estimated===true&&validNum(g.elapsed_seconds)&&Object.keys(labels).every(k=>{
          const r=g.states?.[k];return r&&validNum(r.seconds)&&validNum(r.load_seconds)&&Number(r.load_seconds)<=Number(r.seconds)&&(r.energy_kwh===null||validNum(r.energy_kwh));
        });
        if(valid){
          // Reconciliation: shares use one common denominator, the energy of fully covered 5-minute intervals.
          const covered=Object.keys(labels).reduce((n,k)=>n+Number(g.states[k].load_seconds),0),
                coveredEnergy=Object.keys(labels).reduce((n,k)=>n+(g.states[k].energy_kwh===null?0:Number(g.states[k].energy_kwh)),0),
                uncovered=Math.max(0,Number(g.elapsed_seconds)-covered);
          add(content,element("p","",
            "Разом за повністю покритими інтервалами: "+energy(coveredEnergy)+" за "+duration(covered)+" з "+duration(g.elapsed_seconds)+
            " · без спільного покриття: "+duration(uncovered)));
          for(const [k,label] of Object.entries(labels)){
            const r=g.states[k],share=coveredEnergy>0&&r.energy_kwh!==null?" ("+pretty(100*Number(r.energy_kwh)/coveredEnergy,1)+"% від покритого)":"";
            content.appendChild(element("p","subtle",label+": "+duration(r.seconds)+" · споживання "+energy(r.energy_kwh)+share+" · спільне покриття "+duration(r.load_seconds)));
          }
          content.appendChild(element("p","subtle","Сума стосується лише покритих 5-хв інтервалів, тому її не слід прирівнювати до добового лічильника: різниця — це непокриті інтервали та усереднення. Стан мережі — діагностична ознака, не журнал відключень."));
          const details=element("details",""),summary=element("summary","","Інтервали низької напруги (5-хв роздільність)");
          details.appendChild(summary);
          const episodes=Array.isArray(g.episodes)?g.episodes.filter(e=>["all_low","partial_low"].includes(e.state)&&Number.isFinite(Date.parse(e.start))&&Number.isFinite(Date.parse(e.end))&&Date.parse(e.end)>Date.parse(e.start)):[];
          for(const e of episodes)details.appendChild(element("p","subtle",labels[e.state]+" · "+time(e.start)+" — "+time(e.end)+" · "+energy(e.energy_kwh)+" · покриття "+duration(e.load_seconds)));
          if(!episodes.length)details.appendChild(element("p","subtle","Немає повністю класифікованих інтервалів низької напруги."));
          add(content,details,element("p","subtle","Оцінка за архівом напруги Deye №1 і спільним навантаженням двох інверторів. Пороги: ≤30 В; 180–260 В, 45–55 Гц; розрив ≤45 с. Не є підтвердженим журналом відключень; перехідні та неповні інтервали не розподіляються за станами мережі."));
        }else content.appendChild(element("p","subtle","Аналітика стану мережі недоступна; профіль навантаження залишається окремим."));
        }
        gridRequest.then(paintGridState).catch(()=>paintGridState(null));
      }
      const frames=data.frames.filter(f=>hour===null||Number(localValue(new Date(f.t)).slice(11,13))===hour);
      const valid=frames.filter(f=>f.state==="full"&&f.v?.[0]!=null&&Number.isFinite(Number(f.v[0]))&&Number(f.v[0])>=0);
      if(!valid.length){body.appendChild(element("p","subtle","За вибраний період немає повністю покритих інтервалів."));return;}
      const band=data.band.filter(b=>hour===null||Number(localValue(new Date(b.start)).slice(11,13))===hour);
      const peak=valid.reduce((a,b)=>Number(a.v[0])>=Number(b.v[0])?a:b);
      const tools=element("div","grid-day-controls"),peakButton=element("button","rv7-range","Макс. 5-хв середнє · "+pretty(Number(peak.v[0]),2)+" кВт · "+time(peak.t));
      peakButton.type="button";tools.appendChild(peakButton);
      if(hour!==null){
        const back=element("button","rv7-range","Уся доба · "+date);
        back.type="button";back.onclick=()=>{day.value=date;refresh(date);};tools.appendChild(back);
      }
      // The common profile carries one mean power per interval and no phases, so there are no phase bars here.
      const stampLabel=element("strong","");
      const rawArchive=element("button","rv7-range","Первинні записи · обидва Deye");rawArchive.type="button";rawArchive.disabled=true;rawArchive.title="Відкрити окремі первинні ряди двох інверторів за межами вибраного інтервалу, без підстановки його середньої точки як вимірювання.";
      const comparison=element("button","rv7-range","Зіставити Output / UPS / Load Consumption");
      comparison.type="button";comparison.disabled=true;
      const comparisonBody=element("div","load-phase-comparison");
      const phaseHistory=element("button","rv7-range","Пофазна історія вибраної години");
      phaseHistory.type="button";phaseHistory.disabled=true;
      const phaseHistoryBody=element("div","load-phase-history");
      let comparisonRev=0,phaseRev=0,selection=null;
      function paintPhaseHistory(r,lo,hi){
        phaseHistoryBody.replaceChildren();
        const valid=v=>v!==null&&v!==undefined&&v!==""&&typeof v!=="boolean"&&Number.isFinite(Number(v));
        const fmt=v=>valid(v)?pretty(Number(v)/1000,3)+" кВт":"—";
        if(r?.method!=="paired_load_phase_utc5_v1"||r.aggregation_verified!==false||r.estimated!==true||
          r.physical_boundary_verified!==false||Date.parse(r.start)!==lo||Date.parse(r.end)!==hi||!Array.isArray(r.buckets)){
          phaseHistoryBody.textContent="Пофазна історія недоступна.";return;
        }
        add(phaseHistoryBody,element("h3","","Пофазна історія · Load Consumption"),
            element("p","subtle","Повні 5-хв інтервали: "+r.complete_buckets+" / "+r.expected_completed_buckets+
              " · спільна часова підтримка · розрахункова сума двох звітів, не підтверджена межа вимірювання Офісу."));
        const table=element("table","data-table"),header=element("tr","");
        for(const label of ["Інтервал","L1","L2","L3","Σ","Відхилення фаз","Покриття"])header.appendChild(element("th","",label));
        table.appendChild(header);
        const details=element("details","");details.appendChild(element("summary","","Окремі звіти Deye №1 / №2"));
        for(const b of r.buckets){
          const at=Date.parse(b.start),end=Date.parse(b.end);
          if(!Number.isFinite(at)||end-at!==300000||at<lo||end>hi)continue;
          const v=b.branch_sum_mean_w;
          const full=b.state==="full"&&Number(b.covered_seconds)===300&&Array.isArray(v)&&v.length===4&&v.every(valid);
          const cells=full?v.map(fmt):["—","—","—","—"];
          const tr=element("tr","");
          for(const label of [time(b.start)+" — "+time(b.end),...cells,full&&valid(b.phase_magnitude_deviation_pct)?pretty(Number(b.phase_magnitude_deviation_pct),1)+" %":"—",valid(b.covered_seconds)?pretty(Number(b.covered_seconds),1)+" / 300 с":"—"])tr.appendChild(element("td","",label));
          table.appendChild(tr);
          if(full&&Array.isArray(b.slot_means_w)&&b.slot_means_w.length===2){
            for(const [i,values] of b.slot_means_w.entries()){
              if(Array.isArray(values)&&values.length===4&&values.every(valid))details.appendChild(element("p","subtle",time(b.start)+" · Deye №"+(i+1)+" · "+values.map((x,k)=>["L1","L2","L3","Σ"][k]+" "+fmt(x)).join(" · ")));
            }
          }
        }
        const wrap=element("div","table-wrap");wrap.appendChild(table);
        add(phaseHistoryBody,wrap,details,element("p","subtle","Відхилення — максимум відхилення модулів фазної активної потужності від їх середнього. Це не коефіцієнт несиметрії струму. Output і UPS не додаються. Неповне покриття не перетворюється на нуль."));
      }
      const comparisonLabels={output:"Output",ups:"UPS",load_consumption:"Load Consumption"};
      function paintComparison(r,lo,hi){
        comparisonBody.replaceChildren();
        const valid=v=>v!=null&&v!==""&&typeof v!=="boolean"&&Number.isFinite(Number(v));
        const fmt=v=>valid(v)?pretty(Number(v),3)+" Вт":"—";
        if(r?.method!=="wire_verified_load_groups_interval_v1"||r.state!=="available"||r.wire_verified!==true||
          r.aggregation_verified!==false||r.physical_boundary_verified!==false||r.interval_mean!==false||
          Date.parse(r.start)!==lo||Date.parse(r.end)!==hi||!(Date.parse(r.first_at)>=lo&&Date.parse(r.at)<hi&&Date.parse(r.at)>=Date.parse(r.first_at))||
          !Array.isArray(r.devices)||r.devices.length!==2||r.devices[0].slot!==1||r.devices[1].slot!==2){
          comparisonBody.textContent="Немає повного перевіреного первинного пакета в цьому інтервалі.";return;
        }
        add(comparisonBody,element("h3","","Первинний пакет · "+time(r.first_at)+" — "+time(r.at)),
          element("p","subtle","Один підтверджений пакет усередині інтервалу, не середнє значення. Дані кожного Deye окремо. Різниця звітів не є фізичними втратами."));
        for(const d of r.devices){
          const table=element("table","data-table"),header=element("tr","");
          for(const x of ["Група","L1","L2","L3","Total","Σ−Total"])header.appendChild(element("th","",x));
          table.appendChild(header);
          const details=element("details","");details.appendChild(element("summary","","Первинні слова signed32 · Deye №"+d.slot));
          for(const [key,label] of Object.entries(comparisonLabels)){
            const g=d.groups?.[key],tr=element("tr","");
            const ok=g?.state==="available"&&Array.isArray(g.values_w)&&g.values_w.length===4&&g.values_w.every(valid)&&valid(g.residual_w)&&Array.isArray(g.words)&&g.words.length===4;
            for(const x of [label,...(ok?[...g.values_w,g.residual_w].map(fmt):["—","—","—","—","—"])])tr.appendChild(element("td","",x));
            table.appendChild(tr);
            if(ok){
              for(let i=0;i<4;i++){
                const w=g.words[i];
                details.appendChild(element("p","subtle",label+" · "+["L1","L2","L3","Total"][i]+" · low "+w.low_address+"="+w.low_uint16+" · high "+w.high_address+"="+w.high_uint16+" · "+fmt(w.signed32_w)));
              }
            }
          }
          const wrap=element("div","table-wrap");wrap.appendChild(table);
          add(comparisonBody,element("h4","","Deye №"+d.slot),wrap);
          for(const [k,label] of [["output_minus_ups","Output − UPS"],["load_consumption_minus_ups","Load Consumption − UPS"],["load_consumption_minus_output","Load Consumption − Output"]]){
            const values=d.differences_w?.[k];
            comparisonBody.appendChild(element("p","subtle",label+": "+(Array.isArray(values)&&values.length===4&&values.every(valid)?values.map((v,i)=>["L1","L2","L3","Σ"][i]+" "+fmt(v)).join(" · "):"— немає спільного кадру")));
          }
          comparisonBody.appendChild(details);
          const ac=element("details","");
          ac.appendChild(element("summary","","Первинні фазні U/I · Deye №"+d.slot));
          const acLabels={output_current:"Output · струм",output_voltage:"Output · напруга",ups_voltage:"UPS · напруга",internal_ct_current:"Internal CT · струм",external_ct_current:"External CT · струм"+(d.slot===2?" (лише діагностика)":"")};
          for(const [key,label] of Object.entries(acLabels)){
            const report=d.ac_reports?.[key],unit=key.endsWith("_current")?"A":"V";
            const values=report?.values;
            const ok=report?.state==="available"&&report.unit===unit&&report.physical_boundary_verified===false&&Array.isArray(values)&&values.length===3&&values.every(valid);
            ac.appendChild(element("p","subtle",label+": "+(ok?values.map((v,i)=>"L"+(i+1)+" "+pretty(Number(v),3)+" "+(unit==="A"?"А":"В")).join(" · "):"—")));
          }
          ac.appendChild(element("p","subtle","Струм Офісу окремим вимірюванням не підтверджено; P/U не використовується."));
          comparisonBody.appendChild(ac);
        }
        comparisonBody.appendChild(element("p","subtle","Молодше та старше слово утворюють одне знакове 32-бітне значення; це не два незалежні вимірювання. UPS та Output не додаються до Load Consumption."));
      }
      const stamps=new Map(frames.map(f=>[f.t,f]));
      function inspect(t,stamp){
        const f=stamps.get(stamp);
        if(selection!==stamp){
          selection=stamp;comparisonRev++;phaseRev++;comparison.disabled=true;comparison.onclick=null;comparisonBody.replaceChildren();
          phaseHistory.disabled=true;phaseHistory.onclick=null;phaseHistoryBody.replaceChildren();
          const lo=Date.parse(f?.interval_start),hi=Date.parse(f?.interval_end);
          if(f?.state==="full"&&f.v?.[0]!=null&&Number.isFinite(lo)&&hi-lo===300000&&hi<=Date.now()){
            const hourLo=Math.floor(lo/3600000)*3600000,hourHi=hourLo+3600000;
            phaseHistory.disabled=false;
            phaseHistory.onclick=async()=>{
              const rev=++phaseRev;
              phaseHistory.disabled=true;phaseHistoryBody.textContent="Читання пофазної історії…";
              let report;
              try{report=await api("/load/phase-history?"+new URLSearchParams({start:new Date(hourLo).toISOString(),end:new Date(hourHi).toISOString()}));}
              catch(error){report=null;}
              if(!current(cycle)||revision!==token||phaseRev!==rev||!phaseHistoryBody.isConnected)return;
              phaseHistory.disabled=false;paintPhaseHistory(report,hourLo,hourHi);
            };
            comparison.disabled=false;
            comparison.onclick=async()=>{
              const requestToken=++comparisonRev;
              comparison.disabled=true;comparisonBody.textContent="Читання первинного пакета…";
              let report;
              try{report=await api("/load/phase-frame?"+new URLSearchParams({start:new Date(lo).toISOString(),end:new Date(hi).toISOString()}));}
              catch(error){report=null;}
              if(!current(cycle)||revision!==token||comparisonRev!==requestToken||!comparisonBody.isConnected)return;
              comparison.disabled=false;paintComparison(report,lo,hi);
            };
          }
        }
        if(!f||f.state!=="full"||f.v[0]==null){stampLabel.textContent="Немає повного інтервалу";rawArchive.disabled=true;rawArchive.onclick=null;return;}
        stampLabel.textContent=time(f.interval_start)+" — "+time(f.interval_end)+" · середня потужність "+pretty(Number(f.v[0]),2)+" кВт";
        // Navigate to exact interval bounds and two independent source rows.
        // The mean's midpoint is NOT an observed primary-record timestamp.
        const lo=Date.parse(f.interval_start),hi=Date.parse(f.interval_end);
        const sources=[1,2].map(slot=>devices.find(d=>Number(d.slot_no)===slot)?.device_key);
        rawArchive.disabled=!(Number.isFinite(lo)&&Number.isFinite(hi)&&hi>lo&&sources.every(Boolean)&&new Set(sources).size===2);
        rawArchive.onclick=rawArchive.disabled?null:()=>{
          if(!setRange(lo,hi-1))return;
          sharedCursor(null);
          const q=new URLSearchParams({a:new Date(lo).toISOString(),b:new Date(hi-1).toISOString()});
          for(const d of sources)q.append("s",d+"/load_power");
          root.location.hash="#/archive?"+q.toString();
        };
      }
      const points=frames.map(f=>({observed_at_utc:f.t,value_decimal:f.state==="full"?f.v[0]:null,unit:"кВт",quality:f.state==="full"&&f.v[0]!=null?"estimated":"missing",source_kind:"common_interval_mean",interval_start_utc:f.interval_start,interval_end_utc:f.interval_end}));
      const start=hour===null?Date.parse(data.start):Date.parse(frames[0].interval_start);
      const end=hour===null?Date.parse(data.end):Date.parse(frames.at(-1).interval_end);
      // Axis starts at zero and always reaches the largest observed value and the top of the corridor.
      const axisTop=Math.max(1,...valid.map(f=>Number(f.v[0])),...band.map(b=>Number(b.high)).filter(Number.isFinite)),
            axisMax=Math.ceil(axisTop*1.08*10)/10;
      const chart=makeProductChart({lines:[{label:"Спільне навантаження",key:"load_power",points}],unit:"кВт",start,end,band,bounds:[0,axisMax],maxGap:301000,area:true,zoom:true,intervalSelection:true,onSelect:(stamp,ms)=>inspect(ms,stamp)});
      if(!chart){body.textContent="Графік спільних інтервалів недоступний.";return;}
      function selectPeak(){chart.showStamp(Date.parse(peak.t),"load_power",peak.t);inspect(Date.parse(peak.t),peak.t);}
      peakButton.onclick=()=>{sharedCursor(peak.t);selectPeak();};
      add(body,tools,chart);

      if(band.length){const counts=band.map(b=>b.reference_days).filter(n=>Number.isInteger(n)&&n>=3);body.appendChild(element("small","subtle","Сіра смуга — середні 50 % повних погодинних середніх за попередні 28 днів, окремо для буднів і вихідних."+(counts.length?" Кількість опорних діб на годину: "+Math.min(...counts)+"–"+Math.max(...counts)+".":"")));}
      else body.appendChild(element("small","subtle","Для історичного коридору ще недостатньо сумісних повних годин."));
      add(body,stampLabel,rawArchive,comparison,comparisonBody,phaseHistory,phaseHistoryBody);
      selectPeak();
    }catch(error){if(current(cycle)&&revision===token)body.textContent="Профіль навантаження недоступний.";}
  }
  day.onchange=()=>{chooseDay(day.value);refresh(day.value);};await refresh(day.value);
}

const gridWindowLabels={normal_window:"Три фази в діапазоні 180–260 В, частота 45–55 Гц",
  all_low:"На всіх фазах до 30 В включно",partial_low:"На частині фаз до 30 В включно",
  outside_window:"Напруга або частота поза діапазоном",unknown:"Недостатньо узгоджених даних"};
function liveGridWindow(observation,now){
  const age=now-Date.parse(observation?.at);
  if(!(age>=0&&age<=120000)||!observation.frame_id||!Array.isArray(observation.volts)||observation.volts.length!==3||
      ![...observation.volts,observation.hz].every(v=>v!=null&&v!==""&&typeof v!=="boolean"&&Number.isFinite(Number(v)))||
      !Object.hasOwn(gridWindowLabels,observation.state)||observation.state==="unknown")return null;
  return observation;
}

// Display elapsed time by agreement of adjacent verified voltage frames.
function gridTimelinePanel(data){
  const box=element("details","product-analytics grid-timeline"),r=data.timeline;
  box.appendChild(element("summary","","Доступність напруги · погодинна карта та переходи"));
  const labels={normal_window:"У межах",all_low:"Усі ≤30 В",partial_low:"Частина ≤30 В",outside_window:"Поза межами",transition:"Перехід",unknown:"Невідомо"};
  const colors={normal_window:"#27876d",all_low:"#c35d55",partial_low:"#b88436",outside_window:"#8b71bb",transition:"#d0ae52",unknown:"#929ba5"};
  const keys=Object.keys(labels),finite=v=>v!=null&&v!==""&&typeof v!=="boolean"&&Number.isFinite(Number(v))&&Number(v)>=0;
  const valid=x=>x&&finite(x.expected_seconds)&&keys.every(k=>finite(x.state_seconds?.[k]))&&Math.abs(keys.reduce((s,k)=>s+Number(x.state_seconds[k]),0)-Number(x.expected_seconds))<.001;
  if(r?.method!=="grid_endpoint_timeline_v1"||r.physical_verified!==false||r.continuous_outage_verified!==false||r.max_gap_seconds!==45||!valid(r)||!Array.isArray(r.hours)||!r.hours.length||!r.hours.every(valid)||!Array.isArray(r.events)){
    box.appendChild(element("p","subtle","Часова оцінка недоступна."));return box;
  }
  box.dataset.gridTimeline="available";
  box.dataset.expectedSeconds=String(r.expected_seconds);
  const fmt=v=>pretty(Number(v)/60,3)+" хв";
  const stats=element("div","weather-stats");
  for(const k of keys){const tile=element("div","weather-stat");tile.dataset.timelineState=k;tile.dataset.seconds=String(r.state_seconds[k]);add(tile,element("small","",labels[k]),element("strong","",fmt(r.state_seconds[k])));stats.appendChild(tile);}
  add(box,element("p","subtle","Deye №"+data.slot_no+" · "+time(r.start)+" — "+time(r.end)+". Час між сусідніми підтвердженими кадрами ≤45 с; лише однакові стани віднесено до відповідного класу. Прогалини, відхилені кадри та краї періоду — невідомо. Це не підтверджений журнал знеструмлень."),stats);
  const table=element("table","data-table"),head=element("tr","");
  for(const label of ["Інтервал · Київ","Розподіл часу",...keys.map(k=>labels[k])])head.appendChild(element("th","",label));
  const thead=element("thead",""),tbody=element("tbody","");thead.appendChild(head);table.appendChild(thead);
  for(const h of r.hours){
    const row=element("tr","");row.dataset.gridHourStart=h.start;row.dataset.gridHourEnd=h.end;
    row.appendChild(element("td","",time(h.start)+" — "+time(h.end)));
    const cell=element("td",""),bar=element("div","");
    bar.style.display="flex";bar.style.width="100%";bar.style.minWidth="96px";bar.style.height="12px";
    for(const k of keys){const n=Number(h.state_seconds[k]);if(!n)continue;const segment=element("span","");segment.style.width=(100*n/Number(h.expected_seconds))+"%";segment.style.backgroundColor=colors[k];segment.title=labels[k]+" · "+fmt(n);bar.appendChild(segment);}
    cell.appendChild(bar);row.appendChild(cell);
    for(const k of keys){const td=element("td","",fmt(h.state_seconds[k]));td.dataset.timelineState=k;td.dataset.seconds=String(h.state_seconds[k]);row.appendChild(td);}
    tbody.appendChild(row);
  }
  table.appendChild(tbody);const wrap=element("div","table-wrap");wrap.appendChild(table);box.appendChild(wrap);
  const events=element("section","grid-timeline-events");events.dataset.eventCount=String(r.event_count);
  add(events,element("h3","","Кандидати зникнення та повернення напруги"),element("p","subtle","Виявлено "+r.event_count+"; показано "+r.events.length+". "+(r.events_truncated?"Останні записи; перелік обмежено. ":"")+"Межі переходу — два сусідні кадри, не точний момент відключення."));
  const et=element("table","data-table"),eh=element("tr","");
  for(const label of ["Кандидат","Від","До","Кадри"])eh.appendChild(element("th","",label));
  const ehead=element("thead",""),ebody=element("tbody","");ehead.appendChild(eh);et.appendChild(ehead);
  for(const e of r.events){const row=element("tr","");row.dataset.eventKind=e.kind;row.dataset.eventStart=e.start;row.dataset.eventEnd=e.end;
    for(const label of [e.kind==="voltage_loss_candidate"?"Зникнення напруги":"Повернення напруги",time(e.start),time(e.end),e.first_frame_id+" → "+e.last_frame_id])row.appendChild(element("td","",label));ebody.appendChild(row);}
  et.appendChild(ebody);const ew=element("div","table-wrap");ew.appendChild(et);events.appendChild(ew);box.appendChild(events);
  return box;
}

// Read configuration on demand, independently of the selected historical day.
function renderGridProtection(host,cycle){
  const box=element("details","product-analytics grid-protection-settings"),out=element("div","");
  const button=element("button","rv7-range","Прочитати налаштування");button.type="button";
  add(box,element("summary","","Мережеві захисти · налаштування інверторів"),
    element("p","subtle","Останні архівні налаштування, не історія вибраної доби. Не змінюють аналітичне вікно 180–260 В / 45–55 Гц."),
    button,out);
  host.appendChild(box);
  const fields=[[138,"Код конфігурації напруги",null],[180,"Затримка повторного підключення","s"],
    [183,"Код конфігурації частоти",null],[185,"Верхня межа напруги","V"],[186,"Нижня межа напруги","V"],
    [187,"Верхня межа частоти","Hz"],[188,"Нижня межа частоти","Hz"]];
  const units={s:"с",V:"В",Hz:"Гц"},states={fresh:"актуальний запис",archived:"застарілий запис",
    missing:"немає запису",unverified:"непідтверджене походження",ambiguous:"неоднозначність",
    binding_mismatch:"невідповідна прив’язка",invalid_timestamp:"некоректний час",invalid_value:"некоректне значення"};
  let rev=0;
  function reset(){rev++;button.disabled=false;out.textContent="Прочитайте поточні архівні налаштування.";}
  reset();
  box.addEventListener("toggle",()=>{if(!box.open)reset();else if(cached){const data=cached();if(diagnosticEnvelope(data,scope,slot))paint(data);else button.onclick();}});
  button.onclick=async()=>{
    const token=++rev;button.disabled=true;out.textContent="Читання MySQL…";
    let report=null;
    try{report=await api("/grid/protection-settings");}catch(_error){}
    if(!current(cycle)||token!==rev)return;
    button.disabled=false;
    if(report?.method!=="grid-protection-archive-v1"||report.data_source!=="mysql"||
      report.age_limit_seconds!==600||report.atomic_snapshot!==false||report.voltage_basis_verified!==false||
      report.firmware_semantics_verified!==false||report.physical_protection_verified!==false||
      report.reconnect_observed!==false||report.history_thresholds_changed!==false||report.control_commands!==false){
      out.textContent="Налаштування недоступні або не відповідають контракту джерела.";return;
    }
    const table=element("table","data-table"),thead=element("thead",""),head=element("tr",""),tbody=element("tbody","");
    for(const label of ["Параметр · FC03","Deye №1 · MASTER","Deye №2 · SLAVE","Зіставлення"])head.appendChild(element("th","",label));
    thead.appendChild(head);add(table,thead,tbody);
    for(const [address,label,unit] of fields){
      const row=element("tr","");row.dataset.protectionAddress=String(address);
      row.appendChild(element("td","",label+" · "+address));
      for(const slot of ["1","2"]){
        const r=report.slots?.[slot]?.[address],cell=element("td",""),age=r?.age_seconds;
        cell.dataset.slot=slot;
        const valid=r?.address===address&&r.unit===unit&&Number.isInteger(age)&&age>=0&&
          ((r.state==="fresh"&&age<=600)||(r.state==="archived"&&age>600))&&
          typeof r.value==="string"&&r.value!==""&&
          (unit===null?/^[0-9A-F]{4}$/.test(r.value):Number.isFinite(Number(r.value))&&Number(r.value)>=0)&&
          Number.isInteger(r.poll_id)&&r.poll_id>0&&Number.isInteger(r.frame_id)&&r.frame_id>0&&
          /^[0-9a-f]{64}$/.test(r.mapping_revision)&&Number.isFinite(Date.parse(r.observed_at_utc));
        cell.dataset.state=valid?r.state:(states[r?.state]&&r.state!=="fresh"&&r.state!=="archived"?r.state:"missing");
        if(valid){
          cell.dataset.value=r.value;cell.dataset.frameId=String(r.frame_id);
          add(cell,element("strong","",unit===null?"0x"+r.value:pretty(Number(r.value),unit==="Hz"?2:unit==="V"?1:0)+" "+units[unit]),
            element("div","subtle",states[r.state]+" · "+time(r.observed_at_utc)+" · кадр "+r.frame_id));
        }else cell.textContent="— · "+states[cell.dataset.state];
        row.appendChild(cell);
      }
      const [a,b]=Array.from(row.querySelectorAll("[data-slot]")),comparison=report.comparisons?.[address];
      const both=a.dataset.state==="fresh"&&b.dataset.state==="fresh";
      const equal=both&&(unit===null?a.dataset.value===b.dataset.value:Number(a.dataset.value)===Number(b.dataset.value));
      const state=both&&(comparison?.state===(equal?"equal":"different"))?(equal?"equal":"different"):"unavailable";
      const cell=element("td","",state==="equal"?"Збігаються":state==="different"?"Різні":"Не зіставлено");
      cell.dataset.comparison=state;
      if(state!=="unavailable"&&Number.isFinite(Number(comparison.capture_skew_seconds))&&comparison.capture_skew_seconds!=null)
        cell.appendChild(element("div","subtle","Розбіжність часу "+pretty(Number(comparison.capture_skew_seconds),2)+" с"));
      row.appendChild(cell);tbody.appendChild(row);
    }
    const wrap=element("div","table-wrap");wrap.appendChild(table);
    out.replaceChildren(wrap,element("p","subtle","Затримка — налаштоване значення, не таймер фактичного підключення. Наявність напруги, очікування повторного підключення і робота від мережі — різні стани. Основа виміру напруги, семантика прошивки, спрацювання захистів та час повторного підключення фізично не підтверджені."));
  };
}


function phaseVectorPanel(container, report){
  container.replaceChildren();
  const finite=v=>v!=null&&v!==""&&typeof v!=="boolean"&&Number.isFinite(Number(v));
  const n=v=>finite(v)?Number(v):null;
  const fmt=(v,d,unit="")=>finite(v)?pretty(Number(v),d)+(unit?" "+unit:""):"—";
  if(report?.state!=="available"||!Array.isArray(report.phases)||report.phases.length!==3||
     !report.phases.every((r,k)=>r?.phase===k+1)||!report.totals){
    container.dataset.state="unavailable";
    container.appendChild(element("p","subtle","Немає підтверджених фазних U/I/P для вибраного кадру."));
    return;
  }
  container.dataset.state="available";container.dataset.frame=String(report.frame_id);
  const names=["A","B","C"],colors=["#cca500","#16a34a","#e04444"];
  const rows=report.phases;
  const layout=element("div","grid-phasor-layout");
  layout.style.cssText="display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,300px),1fr));align-items:start;gap:.65rem";
  const visual=element("div",""),cards=element("div","grid-phasor-phases");
  cards.style.cssText="display:grid;gap:.4rem;min-width:0";
  const node=(tag,attrs={},txt)=>{const e=document.createElementNS("http://www.w3.org/2000/svg",tag);for(const [k,v] of Object.entries(attrs))e.setAttribute(k,String(v));if(txt!==undefined)e.textContent=txt;return e;};
  const svg=node("svg",{viewBox:"0 0 340 340",role:"img",class:"grid-phasor-plot",
    "aria-label":"Фазна векторна діаграма U/I, розрахункова, градуси за годинниковою стрілкою"});
  svg.style.cssText="display:block;width:100%;height:auto;max-width:475px;margin:auto";
  const cx=170,cy=170,radius=130,baseAngles=[0,120,240],rad=a=>a*Math.PI/180;
  const coord=(a,r)=>[cx+r*Math.sin(rad(a)),cy-r*Math.cos(rad(a))];
  for(const r of [radius/3,radius*2/3,radius])svg.appendChild(node("circle",{cx,cy,r,fill:"none",stroke:"currentColor",opacity:r===radius?.38:.16,"stroke-dasharray":r===radius?"none":"3 3"}));
  for(let deg=0;deg<360;deg+=30){
    const [x,y]=coord(deg,radius),[tx,ty]=coord(deg,radius+17);
    add(svg,node("line",{x1:cx,y1:cy,x2:x,y2:y,stroke:"currentColor",opacity:deg%90===0?.28:.12}),
      node("text",{x:tx,y:ty+4,"text-anchor":"middle",fill:"currentColor","font-size":11},deg+"°"));
  }
  const maxU=Math.max(0,...rows.map(r=>n(r.u_v)||0)),maxI=Math.max(0,...rows.map(r=>n(r.i_a)||0));
  const scaleU=Math.max(1,Math.ceil(maxU/20)*20),scaleI=Math.max(1,Math.ceil(maxI*1.35*10)/10);
  // Allocate annotation boxes after all vectors are known. Ring ticks are
  // outside the plotting circle; vector labels stay inside it and cannot
  // overlap one another or the origin. Do not alter vector endpoints.
  const annotations=[];
  function arrow(kind,k,angle,length,dash,label){
    if(!Number.isFinite(length)||length<=0||!Number.isFinite(angle))return;
    const [x,y]=coord(angle,length),dx=Math.sin(rad(angle)),dy=-Math.cos(rad(angle));
    const head=Math.min(8,length*.6),wide=head*.46,bx=x-dx*head,by=y-dy*head,color=colors[k];
    const g=node("g",{"data-vector":kind,"data-phase":k+1,"data-angle":angle,"data-length":length});
    add(g,node("line",{x1:cx,y1:cy,x2:bx,y2:by,stroke:color,"stroke-width":kind==="U"?2.8:2.2,"stroke-dasharray":dash||"none"}),
      node("polygon",{points:[x,y,bx-dy*wide,by+dx*wide,bx+dy*wide,by-dx*wide].join(","),fill:color}));
    if(label)annotations.push({kind,k,angle,length,label,x,y,dx,dy,color});
    svg.appendChild(g);
  }
  function annotate(){
    const occupied=[],omitted=[],labels=node("g",{"data-phasor-labels":"true"});
    const overlaps=(a,b)=>a.left<b.right&&a.right>b.left&&a.top<b.bottom&&a.bottom>b.top;
    const limit=radius-5,origin={left:cx-14,right:cx+14,top:cy-14,bottom:cy+14};
    const within=b=>[b.left,b.right].every(x=>[b.top,b.bottom].every(y=>Math.hypot(x-cx,y-cy)<=limit));
    const ordered=[...annotations].sort((a,b)=>(a.kind==="U"?0:1)-(b.kind==="U"?0:1)||b.length-a.length);
    for(const a of ordered){
      const w=a.label.length*8+6,h=18;
      const preferred=a.kind==="U"?a.length*.80:Math.max(28,a.length+10);
      let chosen=null;
      // The finite search is deterministic and intentionally conservative.
      // If the diagram is too crowded, keep the vector and list its label
      // below instead of allowing overlapping or misleading annotations.
      const radial=[0,-14,14,-28,28,-42,42,-56,56];
      const tangent=[14,-14,24,-24,34,-34,44,-44,0];
      for(const offset of radial){
        const r=Math.max(24,Math.min(radius-20,preferred+offset));
        for(const t of tangent){
          const x=cx+a.dx*r-a.dy*t,y=cy+a.dy*r+a.dx*t;
          const b={left:x-w/2,right:x+w/2,top:y-h/2,bottom:y+h/2,x,y};
          if(!within(b)||overlaps(b,origin)||occupied.some(p=>overlaps(b,p)))continue;
          chosen=b;break;
        }
        if(chosen)break;
      }
      if(!chosen){omitted.push(a.label);continue;}
      occupied.push(chosen);
      const {x,y,left,right,top,bottom}=chosen;
      const lx=Math.max(left,Math.min(right,a.x)),ly=Math.max(top,Math.min(bottom,a.y));
      if(a.kind!=="U"&&Math.hypot(lx-a.x,ly-a.y)>9)
        labels.appendChild(node("line",{x1:a.x,y1:a.y,x2:lx,y2:ly,stroke:"currentColor",opacity:.35,"stroke-width":.8,"stroke-dasharray":"2 2","data-label-leader":a.label}));
      labels.appendChild(node("text",{x,y:y+4,fill:a.color,"font-size":12,"font-weight":700,"text-anchor":"middle",
        "data-phasor-label":a.label,"data-label-box":[left,top,right,bottom].join(",")},a.label));
    }
    svg.appendChild(labels);
    return omitted;
  }
  const rowLine=(label,value)=>{const line=element("div","grid-phasor-value");line.style.cssText="display:flex;justify-content:space-between;align-items:baseline;gap:.3rem;flex-wrap:wrap;min-width:0;line-height:1.25;font-size:.88rem";add(line,element("span","subtle",label),element("strong","",value));return line;};
  rows.forEach((r,k)=>{
    const u=n(r.u_v),i=n(r.i_a),p=n(r.p_w),s=n(r.s_va),pf=n(r.pf),q=n(r.q_var),abs=n(r.angle_abs_deg),angle=n(r.angle_deg);
    const voltageOk=u!==null&&u>=0&&u<=400,currentOk=i!==null&&i>=0&&i<=1000;
    if(voltageOk&&u>0)arrow("U",k,baseAngles[k],radius*u/scaleU,null,"U"+names[k].toLowerCase());
    if(voltageOk&&u>0&&currentOk&&i>0){
      if(["native_q_provisional","axis_only"].includes(r.direction)&&angle!==null&&Math.abs(angle)<=180){
        arrow("I",k,baseAngles[k]+angle,radius*i/scaleI,"6 3","I"+names[k].toLowerCase());
      }else if(r.direction==="ambiguous"&&abs!==null&&abs>=0&&abs<=180){
        arrow("I?",k,baseAngles[k]+abs,radius*i/scaleI,"3 4","I"+names[k].toLowerCase()+"+");
        arrow("I?",k,baseAngles[k]-abs,radius*i/scaleI,"2 5","I"+names[k].toLowerCase()+"−");
      }
    }
    const card=element("section","grid-phasor-phase");card.style.cssText="border:1px solid #8491a044;border-left:4px solid "+colors[k]+";border-radius:.5rem;padding:.4rem .55rem;min-width:0;display:grid;gap:.28rem";
    card.dataset.phase=String(k+1);card.dataset.direction=r.direction||"unavailable";
    const direction=r.direction==="native_q_provisional"&&angle!==null?fmt(angle,1,"°")+" (звіт.)":
      r.direction==="axis_only"&&angle!==null?fmt(angle,1,"°"):abs!==null?"±"+fmt(abs,1,"°"):"—";
    const metrics=element("div","grid-phasor-metrics");
    metrics.style.cssText="display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,200px),1fr));column-gap:.8rem;row-gap:.22rem;min-width:0";
    add(metrics,rowLine("Напруга U",fmt(u,1,"В")),rowLine("Струм I",fmt(i,2,"А")),
      rowLine("Кут φ (розрах.)",direction),rowLine("PF = P/S",fmt(pf,3)),
      rowLine("Активна P",fmt(p===null?null:p/1000,3,"кВт")),
      rowLine("Реактивна Q (звіт)",fmt(q===null?null:q/1000,3,"квар")),
      rowLine("Повна S = U·I",fmt(s===null?null:s/1000,3,"кВА")));
    add(card,element("strong","","Фаза "+names[k]+" · L"+(k+1)),metrics);
    if(q===null&&finite(r.q_raw_s16))card.appendChild(element("small","subtle","Q raw S16: "+r.q_raw_s16+" · масштаб не підтверджено"));
    const pTol=Math.max(1,(report.power_source==="paired_external_ct_sum"?.025:.005)*s);
    if(r.direction==="unavailable"&&p!==null&&s!==null&&Math.abs(p)>s+pTol)
      card.appendChild(element("small","subtle grid-phasor-inconsistent","|P| > U·I — кут і PF недоступні."));
    cards.appendChild(card);
  });
  const omitted=annotate();
  add(svg,node("circle",{cx,cy,r:2.5,fill:"currentColor"}));
  const legend=element("div","grid-phasor-legend");
  legend.style.cssText="font-size:.82rem;line-height:1.3;display:grid;gap:.15rem";
  add(legend,element("span","subtle","━ U · ┄ I · пунктир ±: невідомий напрям кута"),
    element("span","subtle","Зовнішнє коло: U "+fmt(scaleU,0,"В")+"; I "+fmt(scaleI,1,"А")+" (різні масштаби)"));
  if(omitted.length)legend.appendChild(element("span","subtle","Короткі або щільні вектори без підпису: "+omitted.join(", ")));
  add(visual,svg,legend);
  add(layout,visual,cards);
  const t=report.totals,totals=element("div","grid-phasor-totals");
  totals.style.cssText="display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,135px),1fr));gap:.3rem";
  const kw=v=>finite(v)?Number(v)/1000:null;
  for(const [label,v] of [["ΣP",fmt(kw(t.p_w),3,"кВт")],["ΣQ (звіт)",fmt(kw(t.q_var),3,"квар")],["ΣS",fmt(kw(t.s_va),3,"кВА")],
        ["PF ΣP/ΣS",fmt(t.pf,3)],["Частота",fmt(t.frequency_hz,2,"Гц")]]){
    const box=element("div","grid-phasor-total");box.style.cssText="border:1px solid #8491a044;border-radius:.45rem;padding:.32rem .45rem;min-width:0;font-size:.9rem;line-height:1.3";add(box,element("small","subtle",label),element("strong","",v));totals.appendChild(box);
  }
  cards.appendChild(totals);
  add(container,layout);
  const pp=report.p_pair;
  if(report.scope==="grid"&&report.power_source==="paired_external_ct_sum"&&pp&&finite(pp.skew_seconds))
    container.appendChild(element("p","subtle","P парно: Deye №1 + Deye №2 · кадр №"+pp.frame_id+" · Δt "+fmt(pp.skew_seconds,3,"с")+" · допуск |P| ≤ 1,025·S для несинхронної пари."));
  const q=report.q_report;
  if(q&&finite(q.skew_seconds))container.appendChild(element("p","subtle","Кадр Q: "+time(q.at)+" · №"+q.frame_id+
    " · Δt "+fmt(q.skew_seconds,3,"с")+(report.scope==="grid"?" · масштаб 10 вар підтверджено для суми MASTER; фази і знак не повірені.":" · 713–715, фізичний масштаб не підтверджено.")));
  else container.appendChild(element("p","subtle","Q: немає окремого підтвердженого кадру в межах ±5 с від вибраного виміру."));
  container.appendChild(element("p","subtle","Розрахункова діаграма: осі U — 0°/120°/240°, не виміряні кути. PF=P/S; без гармонічного аналізу це не обов’язково cos φ основної гармоніки. Звітний знак Q не є підтвердженим індуктивним/ємнісним напрямом."+
    (report.scope==="grid"?(report.power_source==="paired_external_ct_sum"?" U — Grid, I — зовнішні CT MASTER, P — парна сума зовнішніх CT (Deye №1 + Deye №2) після відгалуження КРП. Відповідність фазного Q цій межі не повірена.":" U — Grid, I/P — зовнішні CT MASTER після відгалуження КРП. Відповідність фазного Q цій межі не повірена."):" U/I/P — вихід обраного інвертора; Q не масштабується до незалежного підтвердження.")));
}

async function renderGridDay(host,cycle,devices){
  const device=devices?.find(d=>Number(d.slot_no)===1)||devices?.[0];
  if(!device){host.textContent="Немає зареєстрованого інвертора.";return;}
  const dates=Object.values(device.values||{}).map(r=>Date.parse(r.observed_at_utc)).filter(Number.isFinite);
  const head=element("div","grid-day-head"),controls=element("div","grid-day-controls");
  const day=settingsField(controls,"Доба за Києвом",sharedDay(dates.length?Math.max(...dates):Date.now()),"date");
  const source=settingsField(controls,"Джерело фазної напруги",String(device.slot_no),"select",devices.map(d=>[String(d.slot_no),"Deye №"+d.slot_no]));
  const peak=element("button","rv7-range","Найбільша різниця між фазами");peak.type="button";peak.disabled=true;
  const body=element("div","grid-day-body");
  controls.appendChild(peak);add(head,element("h2","","Напруга трьох фаз"),controls,element("p","subtle grid-day-scope","Графік — архів Deye за вибрану добу; значення в інших блоках можуть мати інші часові мітки."));add(host,head,body);
  renderGridProtection(host,cycle);
  const ctBox=element("details","product-analytics grid-ct-evidence");
  const ctControls=element("div","grid-day-controls"),ctBody=element("div","");
  const ctWindow=settingsField(ctControls,"Інтервал за Києвом","0","select",[["0","00:00–06:00"],["1","06:00–12:00"],["2","12:00–18:00"],["3","18:00–24:00"]]);
  const ctLoad=element("button","rv7-range","Читати історію External CT");ctLoad.type="button";ctControls.appendChild(ctLoad);
  add(ctBox,element("summary","","Zero Export · звіти зовнішніх CT"),ctControls,ctBody);
  host.appendChild(ctBox);
  let ctRev=0;
  function clearCt(){ctRev++;ctLoad.disabled=false;ctBody.textContent="Оберіть інтервал і прочитайте архів. Налаштування — останні зафіксовані, не історичні.";}
  clearCt();
  ctWindow.addEventListener("change",clearCt);
  ctLoad.onclick=async()=>{
    const token=++ctRev,date=day.value,window=ctWindow.value;
    if(!date)return;
    ctLoad.disabled=true;ctBody.textContent="Читання архіву CT…";
    let g;
    try{g=await api("/grid/ct-evidence?"+new URLSearchParams({day:date,window}));}
    catch(error){g=null;}
    if(!current(cycle)||token!==ctRev||date!==day.value||window!==ctWindow.value)return;
    ctLoad.disabled=false;ctBody.replaceChildren();
    const finite=v=>v!=null&&v!==""&&typeof v!=="boolean"&&Number.isFinite(Number(v));
    const nonneg=v=>finite(v)&&Number(v)>=0;
    const fmt=v=>finite(v)?pretty(Number(v),3)+" Вт":"—";
    const hrs=v=>nonneg(v)?pretty(Number(v)/3600,3)+" год":"—";
    if(g?.method!=="master_external_ct_signed_frames_v1"||g.source_slot!==1||g.selected_day!==date||g.window!==Number(window)||g.physical_direction_verified!==false||g.continuous_compliance_established!==false){ctBody.textContent="Дані External CT недоступні.";return;}
    ctBody.appendChild(element("h3","","Zero Export power · регістр 104"));
    for(const slot of [1,2]){
      const s=Array.isArray(g.settings)?g.settings.find(x=>x.slot===slot):null;
      const valid=s&&s.register===104&&["fresh","archived"].includes(s.state)&&nonneg(s.value_w)&&nonneg(s.age_seconds)&&Number.isFinite(Date.parse(s.observed_at_utc))&&s.mode_verified===false;
      ctBody.appendChild(element("p","subtle","Deye №"+slot+": "+(valid?fmt(s.value_w)+" · "+(s.state==="fresh"?"актуальний на момент запиту":"архівний")+" · "+time(s.observed_at_utc)+" · вік "+s.age_seconds+" с":"— немає підтвердженого запису")));
    }
    ctBody.appendChild(element("p","subtle","Останнє зафіксоване значення параметра; активність режиму Zero Export To CT не підтверджена. Історична відповідність уставці не визначається."));
    const names=["L1","L2","L3","total"];
    const paired=g.source_scope==="paired_external_ct"&&Array.isArray(g.paired_slots)&&g.paired_slots.length===2&&g.paired_slots[0]===1&&g.paired_slots[1]===2&&g.pair_max_skew_seconds===2&&g.pair_time==="later_observation";
    const master=g.source_scope==="master_external_ct_only";
    const ok=g.state==="available"&&g.unit==="W"&&(paired||master)&&Number.isInteger(g.accepted_frames)&&g.accepted_frames>0&&nonneg(g.supported_seconds)&&nonneg(g.unsupported_seconds)&&names.every(k=>{
      const r=g.phases?.[k];return r&&finite(r.min_w)&&finite(r.max_w)&&["positive","negative","zero"].every(s=>Number.isInteger(r.counts?.[s])&&r.counts[s]>=0)&&["positive","negative","zero","transition"].every(s=>nonneg(r.endpoint_seconds?.[s]));
    });
    if(!ok){ctBody.appendChild(element("p","subtle","Історичні вимірювання недоступні або немає повного кадру."));return;}
    add(ctBody,element("h3","",paired?"Знакова потужність External CT · Deye №1 + №2":"Знакова потужність External CT · Deye №1"),element("p","subtle","Період "+time(g.start)+" — "+time(g.end)+(paired?" · повні пари ":" · повні кадри ")+g.accepted_frames+" · непідтверджені мітки "+g.rejected_timestamps+" · різні знаки фаз "+g.mixed_phase_frames),
      element("p","subtle","Час між узгодженими кадрами: "+hrs(g.supported_seconds)+" · непідтверджений час: "+hrs(g.unsupported_seconds)));
    const table=element("table","data-table"),header=element("tr","");
    for(const x of ["Фаза","Мін. / макс.","Додатні","Від’ємні","Нульові"])header.appendChild(element("th","",x));table.appendChild(header);
    for(const k of names){
      const r=g.phases[k],tr=element("tr","");
      for(const x of [k==="total"?"Σ":k,fmt(r.min_w)+" / "+fmt(r.max_w),...["positive","negative","zero"].map(s=>r.counts[s]+" · "+hrs(r.endpoint_seconds[s]))])tr.appendChild(element("td","",String(x)));
      table.appendChild(tr);
    }
    const wrap=element("div","table-wrap");wrap.appendChild(table);ctBody.appendChild(wrap);
    ctBody.appendChild(element("p","subtle","Усі стани фазної напруги; підрахунок знаків за звітами інверторів. Час — лише між сусідніми повними "+(paired?"парами":"кадрами")+" (≤45 с); зміни знаку не віднесені до додатних чи від’ємних. Фізичний імпорт / експорт і виконання Zero Export не підтверджені. "+(paired?"Розрахункова сума звітів Deye №1 і №2, парування за пакетом з розбіжністю до 2 с; фізична межа не підтверджена.":"Deye №2 не додається.")));
  };
  let rev=0,vectorMode=Number(source.value)===1?"grid-1":"output-2",vectorPreferred=null;
  async function refresh(){
    const token=++rev;peak.disabled=true;peak.onclick=null;
    body.textContent="Читання архіву…";
    if(!day.value){body.textContent="Оберіть добу.";return;}
    let data;
    const slot=Number(source.value);
    try{data=await api("/grid/day?"+new URLSearchParams({day:day.value,slot:String(slot),method:"verified-v1"}));}
    catch(error){if(current(cycle)&&token===rev)body.textContent="Архів напруги недоступний.";return;}
    if(!current(cycle)||token!==rev)return;
    if(data.state==="future"){body.textContent="Ця доба ще не почалася.";return;}
    if(data.state==="unavailable"||data.data_source!=="mysql"||data.day!==day.value||data.slot_no!==slot||
        data.scope!=="grid_wide_frame_v1"||data.physical_verified!==false){
      body.textContent="Не вдалося підтвердити архів фазної напруги.";return;
    }
    const frames=data.frames||[],indices=data.plot||[],counts=data.voltage_counts;
    const description=element("p","subtle grid-day-source","Архів · "+data.day+" · Deye №"+slot+
      (data.complete_day?"":" · до "+time(data.cutoff))+" · опитувань "+data.observed+" · відхилено "+data.rejected+
      " · рівно 0 В на трьох фазах у "+data.zero_triplets+" кадрах.");
    description.dataset.slot=String(slot);description.dataset.day=data.day;
    const detail=element("details","grid-day-counts"),detailBody=element("p","subtle",Object.entries(gridWindowLabels).map(([k,label])=>label+" — "+(counts[k]??0)).join(" · ")+". Це кількість спостережень, не тривалість знеструмлення.");
    add(detail,element("summary","","Статистика архіву напруги"),detailBody);
    if(!indices.length){
      body.replaceChildren(description,detail,element("p","",data.observed?"Немає підтверджених значень напруги.":"За цю добу немає записів."),gridTimelinePanel(data));
      return;
    }
    const start=Date.parse(data.start),end=Date.parse(data.end);
    const labels=["L1","L2","L3","Частота","Навантаження гілки","АКБ гілки"],units=["В","В","В","Гц","кВт","кВт"];
    const fmt=(value,unit)=>value==null?"—":pretty(Number(value),3)+" "+unit;
    const spread=f=>f.v.slice(0,3).every(v=>v!=null)?Math.max(...f.v.slice(0,3))-Math.min(...f.v.slice(0,3)):null;
    const stats=element("div","grid-day-stats"),plot=element("div",""),inspection=element("div","grid-inspect");
    const gapBox=element("div","grid-day-coverage"),strip=element("div","grid-gap-strip"),gapInfo=element("p","subtle");
    add(gapBox,element("strong","","Записи фазної напруги"),strip,gapInfo);
    body.replaceChildren(description,detail,stats,plot,gapBox,inspection,gridTimelinePanel(data));
    const vector=element("section","grid-phasor"),vectorHeader=element("div","grid-phasor-header"),vectorBody=element("div","grid-phasor-body"),vectorStamp=element("p","subtle");
    vector.style.cssText="margin:.7rem 0;padding:.7rem;border:1px solid #8491a044;border-radius:.65rem;min-width:0;scroll-margin-top:6rem";
    if(!vectorMode.endsWith("-"+slot))vectorMode=slot===1?"grid-1":"output-2";
    const vectorOptions=[["grid-1","Мережа · External CT MASTER"],["output-1","Deye №1 · вихід"],["output-2","Deye №2 · вихід"]].filter(([key])=>devices.some(d=>Number(d.slot_no)===Number(key.at(-1))));
    const vectorSelect=settingsField(vectorHeader,"Джерело векторів",vectorMode,"select",vectorOptions);
    add(vector,element("h3","","Векторна діаграма фаз"),vectorHeader,vectorStamp,vectorBody);
    body.insertBefore(vector,gapBox);
    let vectorTimer,vectorRev=0,vectorFrame=null;
    const vectorCache=new Map();
    function readVector(f){
      clearTimeout(vectorTimer);const requestRev=++vectorRev;
      vectorFrame=f;
      vector.dataset.frame=f.frame_id==null?"":String(f.frame_id);
      vectorStamp.textContent="Архів · "+time(f.t)+(f.frame_id?" · кадр "+f.frame_id:" · кадр відхилено");
      vectorBody.dataset.state="loading";delete vectorBody.dataset.frame;
      vectorBody.textContent="Читання вибраного архівного кадру…";
      if(!Number.isSafeInteger(f.frame_id)||f.frame_id<=0||!Number.isFinite(Date.parse(f.t))){
        phaseVectorPanel(vectorBody,null);return;
      }
      const scope=vectorMode.startsWith("grid")?"grid":"output",key=scope+":"+f.frame_id+":"+f.t;
      const valid=()=>current(cycle)&&token===rev&&requestRev===vectorRev&&vector.isConnected;
      if(vectorCache.has(key)){phaseVectorPanel(vectorBody,vectorCache.get(key));return;}
      vectorTimer=setTimeout(async()=>{
        if(!valid())return;
        let report;
        try{report=await api("/grid/phase-vector?"+new URLSearchParams({slot:String(slot),scope,at:f.t,frame:String(f.frame_id)}));}
        catch(error){report=null;}
        if(!valid())return;
        if(report?.method!=="selected_phase_vector_v1"||report.data_source!=="mysql"||report.source_slot!==slot||
           report.scope!==scope||report.frame_id!==f.frame_id||report.at!==f.t||
           report.physical_verified!==false||report.phase_voltage_angles_measured!==false||
           report.q_polarity_verified!==false||report.q_phase_accuracy_verified!==false||report.control_commands!==false)report=null;
        if(report?.state==="available"){
          vectorCache.set(key,report);
          if(vectorCache.size>32)vectorCache.delete(vectorCache.keys().next().value);
        }
        phaseVectorPanel(vectorBody,report);
      },160);
    }
    vectorSelect.addEventListener("change",()=>{
      if(!vectorOptions.some(([key])=>key===vectorSelect.value))return;
      vectorMode=vectorSelect.value;
      const next=Number(vectorMode.at(-1));
      if(next!==slot){
        vectorPreferred=vectorFrame?.t||null;
        source.value=String(next);refresh();
      }else if(vectorFrame)readVector(vectorFrame);
    });
    const names=["L1","L2","L3"],colors=["#3279db","#b86d0c","#148275"];
    const samples=indices.map(i=>frames[i]),ts=samples.map(f=>Date.parse(f.t));
    const voltage=samples.flatMap(f=>f.v.slice(0,3).filter(v=>v!=null).map(Number));
    const lo=Math.floor((Math.min(...voltage)-1)/2)*2,hi=Math.ceil((Math.max(...voltage)+1)/2)*2;
    const node=(tag,attrs={},txt)=>{const n=document.createElementNS("http://www.w3.org/2000/svg",tag);for(const [k,v] of Object.entries(attrs))n.setAttribute(k,v);if(txt!==undefined)n.textContent=txt;return n;};
    const svg=node("svg",{viewBox:"0 0 640 215",class:"chart product-timeseries",tabindex:0,role:"group","aria-label":"Напруга L1, L2, L3. Стрілки вибирають вимірювання."});
    const left=46,right=626,top=18,bottom=178;
    const x=t=>left+(t-start)/(end-start)*(right-left),y=v=>bottom-(v-lo)/(hi-lo)*(bottom-top);
    for(let i=0;i<=4;i++){
      const v=lo+(hi-lo)*i/4;
      add(svg,node("line",{x1:left,x2:right,y1:y(v),y2:y(v),class:"product-gridline"}),node("text",{x:left-5,y:y(v)+4,"text-anchor":"end",class:"product-axis"},pretty(v,1)));
    }
    for(let i=0;i<=4;i++){
      const t=start+(end-start)*i/4;
      svg.appendChild(node("text",{x:x(t),y:202,"text-anchor":i===4?"end":i===0?"start":"middle",class:"product-axis"},i===4?"24:00":localValue(new Date(t)).slice(-5)));
    }
    for(let k=0;k<3;k++){
      let path="",previous=false;
      samples.forEach((f,i)=>{
        const value=f.v[k];if(value==null){previous=false;return;}
        const move=!previous||f.breaks.includes(k),px=x(ts[i]),py=y(Number(value));
        path+=(move?" M":" L")+px+" "+py;
        if(move)svg.appendChild(node("circle",{cx:px,cy:py,r:2,fill:colors[k]}));
        previous=true;
      });
      svg.appendChild(node("path",{d:path,stroke:colors[k],fill:"none","stroke-width":2.3,"stroke-dasharray":["none","7 3","2 3"][k]}));
    }
    const cursor=node("line",{y1:top,y2:bottom,class:"product-cursor"});svg.appendChild(cursor);
    const modern=makeProductChart({lines:names.map((label,k)=>({label:"Deye №"+slot+" · "+label,key:"grid_l"+(k+1)+"_voltage",device_key:data.device_key||devices.find(d=>Number(d.slot_no)===slot)?.device_key||"",slot,color:colors[k],dashed:k>0,points:samples.map(f=>({observed_at_utc:f.t,value_decimal:f.v[k],unit:"В",quality:f.v[k]==null?"missing":"good",breakBefore:(f.breaks||[]).includes(k)}))})),unit:"В",start,end,bounds:[lo,hi],zoom:true,onSelect:stamp=>select(samples.findIndex(f=>f.t===stamp)),fallback:()=>svg});
    plot.appendChild(modern||svg);if(!modern)window.RakursV7?.fitChart?.(svg);
    let active=-1;
    function select(i){
      if(i<0||i===active)return;active=i;
      const f=samples[i],px=x(ts[i]);cursor.setAttribute("x1",px);cursor.setAttribute("x2",px);modern?.showStamp(ts[i],null,f.t);
      stats.replaceChildren(...names.map((name,k)=>{const card=element("div","grid-voltage");card.style.borderColor=colors[k];add(card,element("small","",name),element("strong","",fmt(f.v[k],"В")));return card;}));
      const table=element("table","data-table"),header=element("tr","");
      const columns=["Час",...labels,"Різниця фаз"];
      const rows=[[-1,"Попереднє"],[0,"Вибране"],[1,"Наступне"]].flatMap(([delta,label])=>{
        const row=frames[indices[i]+delta];
        return row?[{label,selected:delta===0,values:[time(row.t),...row.v.map((v,k)=>fmt(v,units[k])),fmt(spread(row),"В")]}]:[];
      });
      if(window.innerWidth<=760){
        ["Показник",...rows.map(r=>r.label)].forEach(v=>header.appendChild(element("th","",v)));
        table.appendChild(header);
        columns.forEach((name,k)=>{
          const tr=element("tr","");tr.appendChild(element("th","",name));
          rows.forEach(r=>tr.appendChild(element("td",r.selected?"grid-selected":"",k===0?r.values[k].split(", ").at(-1):r.values[k])));
          table.appendChild(tr);
        });
      }else{
        ["Вимірювання",...columns].forEach(v=>header.appendChild(element("th","",v)));
        table.appendChild(header);
        for(const row of rows){
          const tr=element("tr",row.selected?"grid-selected":"");
          [row.label,...row.values].forEach(v=>tr.appendChild(element("td","",v)));table.appendChild(tr);
        }
      }
      const wrap=element("div","table-wrap");wrap.appendChild(table);
      inspection.dataset.frame=f.frame_id==null?"":String(f.frame_id);
      inspection.dataset.state=f.voltage_state;
      inspection.replaceChildren(element("strong","","Архів · "+time(f.t)+(f.frame_id?" · кадр "+f.frame_id:" · кадр відхилено")),
        element("p","subtle",gridWindowLabels[f.voltage_state]||gridWindowLabels.unknown),wrap);
      readVector(f);
    }
    function nearest(event){
      const matrix=svg.getScreenCTM();if(!matrix)return;
      const point=svg.createSVGPoint();point.x=event.clientX;point.y=event.clientY;
      const target=start+(point.matrixTransform(matrix.inverse()).x-left)/(right-left)*(end-start);
      let best=0;for(let i=1;i<ts.length;i++)if(Math.abs(ts[i]-target)<Math.abs(ts[best]-target))best=i;
      select(best);
    }
    svg.addEventListener("click",nearest);svg.addEventListener("pointermove",e=>{if(e.pointerType==="mouse")nearest(e);});
    svg.addEventListener("keydown",e=>{if(["Home","End","ArrowLeft","ArrowRight"].includes(e.key)){e.preventDefault();select(e.key==="Home"?0:e.key==="End"?ts.length-1:Math.max(0,Math.min(ts.length-1,active+(e.key==="ArrowLeft"?-1:1))));}});
    const pct=t=>100*(t-start)/(end-start);
    const covered=element("span","grid-span");covered.style.left=pct(ts[0])+"%";covered.style.width=Math.max(0,pct(ts.at(-1))-pct(ts[0]))+"%";strip.appendChild(covered);
    if(ts.length===1)covered.style.minWidth="2px";
    const gaps=data.gaps||[];
    for(const [a,b] of gaps){
      const first=frames[a],last=frames[b],btn=element("button","grid-gap");
      btn.type="button";btn.style.left=pct(Date.parse(first.t))+"%";btn.style.width=(pct(Date.parse(last.t))-pct(Date.parse(first.t)))+"%";
      btn.title="Прогалина · "+time(first.t)+" — "+time(last.t);btn.setAttribute("aria-label",btn.title);
      btn.onclick=()=>{gapInfo.textContent="Останній запис перед прогалиною · "+time(first.t)+" · Перший після · "+time(last.t);sharedCursor(last.t);select(indices.indexOf(b));};
      strip.appendChild(btn);
    }
    gapInfo.textContent="Від "+time(samples[0].t)+" до "+time(samples.at(-1).t)+" · Прогалин між записами: "+gaps.length;
    const peakIndex=data.peak==null?-1:indices.indexOf(data.peak);
    peak.disabled=peakIndex<0;peak.onclick=()=>{sharedCursor(samples[peakIndex].t);select(peakIndex);gapInfo.textContent="Найбільша різниця за добу · "+fmt(spread(samples[peakIndex]),"В")+" · "+time(samples[peakIndex].t);};
    const preferred=vectorPreferred?Date.parse(vectorPreferred):NaN;vectorPreferred=null;
    select(Number.isFinite(preferred)?ts.reduce((best,t,i)=>Math.abs(t-preferred)<Math.abs(ts[best]-preferred)?i:best,0):samples.length-1);
  }
  source.addEventListener("change",()=>{vectorMode=Number(source.value)===1?"grid-1":"output-2";vectorPreferred=null;refresh();});
  day.addEventListener("change",()=>{vectorPreferred=null;clearCt();chooseDay(day.value);refresh();});await refresh();
}

async function renderBatteryHistory(host,cycle,devices,liveReports={}){
  if(!devices?.length){host.textContent="Записів АКБ немає.";return;}
  const device=devices[0],values=device.values||{};
  const stamps=["battery_soc","battery_power"].map(k=>Date.parse(values[k]?.observed_at_utc)).filter(Number.isFinite);
  const anchor=stamps.length?Math.max(...stamps):Date.now();
  const header=element("div","battery-history-head"),latest=element("div",""),tools=element("div","battery-history-tools");
  latest.appendChild(element("h2","","Спільна АКБ"));
  let stampSource=null;
  for(const [key,unit] of [["battery_soc","%"],["battery_power","кВт"]]){
    const r=liveReports[key];
    if(r?.value_decimal==null){latest.appendChild(element("small","subtle",(key==="battery_power"?"Потужність АКБ":"SOC MASTER")+" — немає узгодженого пакета"));continue;}
    const v=Number(r.value_decimal),label=key==="battery_power"?"Сума звітів АКБ ":"";
    latest.appendChild(element("strong","battery-latest",label+pretty(r.report_only?v:Math.abs(v),3)+" "+unit));
    stampSource=stampSource||r;
  }
  // One coordinate line for the packet, to the second; exact stamps on hover.
  if(stampSource){
    const seconds=t=>String(time(t)).replace(/(\d{2}:\d{2}:\d{2})\.\d{1,6}/,"$1");
    const line=element("small","subtle","Пакет: "+seconds(stampSource.coordinate_at_utc)+" · "+stampSource.sample_times_utc.map((t,i)=>"№"+(i+1)+" "+seconds(t).split(" ").pop()).join(" · "));
    line.title="Координата пакета: "+time(stampSource.coordinate_at_utc)+" · "+stampSource.sample_times_utc.map((t,i)=>"Deye №"+(i+1)+": "+time(t)).join(" · ");
    latest.appendChild(line);
  }
  const day=settingsField(tools,"Доба за Києвом",sharedDay(anchor),"date");
  const peak=element("button","rv7-range","Найбільший розкид за добу");peak.type="button";
  const peakInfo=element("span","subtle");
  add(tools,peak,peakInfo);add(header,latest,tools);
  const plots=element("div","battery-plots"),frame=element("div","battery-frame");
  add(host,header,plots,frame);
  let rangeToken=0,frameToken=0,timer,best=null,charts=[];
  function select(stamp,highlight=null){
    const token=++frameToken;
    clearTimeout(timer);
    charts.forEach(g=>g.showStamp?.(Date.parse(stamp),g.dataset.signal,stamp));
    frame.textContent="Комірки · "+time(stamp)+" · завантаження…";
    timer=setTimeout(async()=>{
      if(!current(cycle)||token!==frameToken)return;
      try{
        const response=await api("/bms/history?at="+encodeURIComponent(stamp)+"&device="+encodeURIComponent(device.device_key));
        if(!masterArchive(response,device.device_key))throw Error("BMS source");
        if(!current(cycle)||token!==frameToken)return;
        frame.replaceChildren(element("h3","","Напруга комірок · "+time(stamp)),element("p","subtle","Архів Deye №1 · номери груп у каталозі не ідентифікують фізичні модулі"));
        const matrix=element("div","battery-module-matrix");frame.appendChild(matrix);
        const modules=Object.entries(response.modules||{}).sort(([a],[b])=>Number(b===highlight)-Number(a===highlight)||Number(a)-Number(b));
        if(!modules.length)frame.appendChild(element("p","subtle","За вибрану мить показів комірок немає."));
        for(const [id,fields] of modules){
          const cells=Object.entries(fields).filter(([k,v])=>/^cell_\d+_voltage$/.test(k)&&v!=null&&v!==""&&Number.isFinite(Number(v))).map(([k,v])=>({n:Number(k.split("_")[1]),v:Number(v)})).sort((a,b)=>a.n-b.n);
          const pair=[fields.min_cell_voltage,fields.max_cell_voltage].every(v=>v!=null&&v!==""&&Number.isFinite(Number(v)))&&Number(fields.max_cell_voltage)>=Number(fields.min_cell_voltage);
          const lo=pair?Number(fields.min_cell_voltage):cells.length>=2?Math.min(...cells.map(c=>c.v)):null;
          const hi=pair?Number(fields.max_cell_voltage):cells.length>=2?Math.max(...cells.map(c=>c.v)):null;
          const box=element("details","battery-module"),head=element("strong","","Група BMS "+id),summary=element("summary","");
          summary.appendChild(head);box.appendChild(summary);if(id===highlight)box.open=true;
          if(lo!=null)summary.appendChild(element("span","battery-spread","Мін. "+pretty(lo/1000,3)+" В · Макс. "+pretty(hi/1000,3)+" В · Розкид "+pretty(hi-lo,2)+" мВ"));
          const tiles=element("div","battery-cells");
          for(const c of cells){
            const tag=element("span","battery-cell","C"+c.n+" · "+pretty(c.v/1000,3)+" В");
            if(c.v===lo||c.v===hi)tag.appendChild(element("small","",lo===hi?"Мін./макс.":c.v===lo?"Мін.":"Макс."));
            tiles.appendChild(tag);
          }
          add(box,tiles);matrix.appendChild(box);
        }
      }catch(error){if(current(cycle)&&token===frameToken)frame.textContent="Не вдалося прочитати кадр BMS.";}
    },120);
  }
  async function refresh(){
    const token=++rangeToken;frameToken++;clearTimeout(timer);best=null;peak.disabled=true;charts=[];
    plots.replaceChildren();frame.replaceChildren();peakInfo.textContent="";
    if(!day.value)return;
    const next=new Date(day.value+"T12:00:00Z");next.setUTCDate(next.getUTCDate()+1);
    const start=+parseKyiv(day.value+"T00:00",false),end=+parseKyiv(next.toISOString().slice(0,10)+"T00:00",false)-1;
    const query=rangeQuery({start,end});
    api("/bms/history?"+query+"&device="+encodeURIComponent(device.device_key)).then(data=>{
      if(!masterArchive(data,device.device_key))throw Error("BMS source");
      if(!current(cycle)||token!==rangeToken)return;
      best=data.peak;peak.disabled=!best;
      peakInfo.textContent=best?"Група BMS "+best.module+" · "+pretty(Number(best.spread),2)+" мВ":data.cell_data_present===false?"За добу немає показів комірок BMS: розширений протокол BMS не надходить.":"За добу немає одночасних показів для розрахунку.";
    }).catch(()=>{if(current(cycle)&&token===rangeToken)peakInfo.textContent="Розрахунок розкиду недоступний.";});
    const cutoff=Math.min(end+1,anchor);
    const common=cutoff>start?readSystemHistory({start,end:cutoff},()=>!current(cycle)||token!==rangeToken):Promise.resolve(null);
    const all=await Promise.allSettled(["battery_soc","battery_power"].map(key=>common.then(report=>report?root.RakursV7Model.commonHistoryRows(report,key):{points:[]})));
    if(!current(cycle)||token!==rangeToken)return;
    let newest=null;
    all.forEach((result,i)=>{
      const points=result.value?.points||[],key=i?"battery_power":"battery_soc";
      plots.appendChild(element("h3","",i?"Потужність АКБ":"Рівень заряду · Deye №1"));
      if(result.status==="rejected"){plots.appendChild(element("p","subtle","Історія недоступна."));return;}
      const limit=Math.max(.1,...points.map(p=>Math.abs(Number(p.value_decimal))||0));
      const graph=svgChart(points,i?"кВт":"%",{key,start,end,bounds:i?[-limit,limit]:[0,100],batteryFlow:!!i,label:i?"Спільна АКБ":"SOC Deye №1",maxGap:300000,onSelect:(_,stamp)=>select(stamp)});
      graph.dataset.signal=key;charts.push(graph);plots.appendChild(graph);
      if(!i)for(const p of points)if(p.value_decimal!=null&&(!newest||Date.parse(p.observed_at_utc)>Date.parse(newest)))newest=p.observed_at_utc;
    });
    if(newest){const shared=productCharts()?.getCursor();select(shared&&Date.parse(shared)>=start&&Date.parse(shared)<=end?shared:newest);}
  }
  peak.onclick=()=>{if(best){sharedCursor(best.stamp);select(best.stamp,String(best.module));}};
  day.addEventListener("change",()=>{chooseDay(day.value);refresh();});
  await refresh();
}

// Explicit opt-in: nominal energy is not a measurement or a BMS limit.
function batteryPassportInput(host,input,passport,eventName="change"){
  const p=passport?.state==="configured"?passport.profile:null;
  if(!p||!Number.isFinite(p.nominal_kwh)||p.nominal_kwh<=0||!Number.isInteger(p.module_count)||p.module_count<=0)return;
  const note=element("p","subtle",p.manufacturer+" "+p.model+" · "+p.module_count+" модулів за фото · "+pretty(p.nominal_kwh,2)+" кВт·год номінально. Паспортна оцінка на шкалі SOC 0–100%; резерв задається окремо. Поточні ліміти — за доступними показниками BMS.");
  const use=element("button","rv7-range","Використати номінальну ємність");use.type="button";
  use.onclick=()=>{input.value=String(p.nominal_kwh);input.dispatchEvent(new Event(eventName,{bubbles:true}));};
  // An empty field takes the passport value without saving it as a manual
  // entry, so cycles and plans are not blank in a new browser.
  if(String(input.value).trim()===""){input.value=String(p.nominal_kwh);input.dataset.passportDefault="1";}
  add(host,note,use);
}
// One set of inputs per open battery page. Do not share a scenario's initial
// SOC with the live SOC or infer usable capacity from the inventory.
function batteryPreferences(){
  const inputs={capacity:[],reserve:[]};
  let saved={};
  try{saved=JSON.parse(localStorage.getItem("rakurs.battery.estimate")||"{}")||{};}catch(_){}
  function acceptable(key,v){
    return (typeof v==="number"||typeof v==="string"&&v.trim()!=="")&&Number.isFinite(Number(v))&&
      (key==="capacity"?Number(v)>=.01&&Number(v)<=10000:Number(v)>=0&&Number(v)<=100);
  }
  const values={};
  for(const key of Object.keys(inputs))if(acceptable(key,saved[key]))values[key]=Number(saved[key]);
  let syncing=false;
  return (key,input)=>{
    if(key in values)input.value=String(values[key]);
    inputs[key].push(input);
    const sync=()=>{
      if(syncing)return;
      const value=input.value;
      if(value!==""&&!acceptable(key,value))return;
      if(value==="")delete values[key];else values[key]=Number(value);
      try{localStorage.setItem("rakurs.battery.estimate",JSON.stringify(values));}catch(_){}
      syncing=true;
      try{
        for(const target of inputs[key])if(target!==input&&target.value!==value){
          target.value=value;
          target.dispatchEvent(new Event("input",{bubbles:true}));
        }
      }finally{syncing=false;}
    };
    input.addEventListener("input",sync);input.addEventListener("change",sync);
  };
}
// One date for both energy reports, without an automatic query on change.
function batteryDayPreferences(){
  const fields=[];let selected=null,syncing=false;
  return input=>{
    if(selected!=null)input.value=selected;
    else selected=input.value;
    fields.push(input);
    function sync(){
      if(syncing||!input.value||input.value===selected)return;
      selected=input.value;syncing=true;
      try{for(const field of fields)if(field!==input&&field.value!==selected){
        field.value=selected;field.dispatchEvent(new Event("change",{bubbles:true}));
      }}finally{syncing=false;}
    }
    input.addEventListener("input",sync);input.addEventListener("change",sync);
  };
}
function renderPairedBatteryDay(cycle,host,context){
  const box=element("details","product-analytics battery-paired-day"),tools=element("div","product-analytics-controls"),out=element("div","");
  const day=settingsField(tools,"Доба парних вимірів АКБ",sharedDay(Date.now()),"date");context.bindDay(day);
  const run=element("button","rv7-range","Звірити виміри");run.type="button";
  tools.appendChild(run);
  add(box,element("summary","","Спільна АКБ · потужність, струм і звіти BMS за добу"),tools,out);
  host.appendChild(box);
  let rev=0;
  function clear(){rev++;run.disabled=false;out.replaceChildren();}
  day.addEventListener("input",clear);day.addEventListener("change",clear);
  box.addEventListener("toggle",()=>{if(!box.open)clear();});
  const reasons={unpaired:"немає пари",rejected_frame:"кадр відхилено",timing:"час не узгоджено",
    missing_or_invalid_value:"немає коректного значення",missing_or_rejected:"кадр відсутній або відхилений"};
  const explain=counts=>Object.entries(counts).map(([k,v])=>(reasons[k]||k)+" — "+v).join(", ");
  run.onclick=async()=>{
    clear();
    if(!day.value){out.textContent="Оберіть дату.";return;}
    const token=rev,date=day.value;
    run.disabled=true;out.textContent="Зіставляємо кадри обох Deye…";
    try{
      const d=await api("/battery/paired-day?"+new URLSearchParams({day:date}));
      if(!current(cycle)||token!==rev||!box.open||day.value!==date)return;
      if(d.data_source!=="mysql"||d.day!==date)throw Error("source");
      if(d.state==="future"||d.state==="empty"){out.textContent=d.state==="future"?"Ця доба ще не почалася.":"За вибрану добу немає записів обох гілок.";return;}
      if(d.scope!=="paired_battery_frames_v1"||d.physical_verified!==false||
          !["available","no_pairs"].includes(d.state))throw Error("scope");
      out.replaceChildren(element("p","subtle",date+" · Київ"+(d.complete_day?"":" · до "+d.end)+
        " · синхронних пар "+d.pairs+" із "+d.observed+" спостережених циклів. "+
        (d.pairs<d.observed?"Виключено — "+explain(d.excluded)+".":"")));
      if(!d.pairs)return;
      const wrap=element("div","weather-table-scroll"),table=element("table",""),head=element("thead",""),tr=element("tr",""),body=element("tbody","");
      for(const title of ["Вимір","Мін.","Середнє","Макс.","Нулів","Вимірів"])tr.appendChild(element("th","",title));
      head.appendChild(tr);
      const labels={net_w:"Сума гілок · Вт",w1:"Deye №1 · Вт",w2:"Deye №2 · Вт",net_a:"Сума гілок · А",a1:"Deye №1 · А",a2:"Deye №2 · А",
        charge_a:"BMS · заряд, А",discharge_a:"BMS · розряд, А",charge_w:"BMS · U × I заряду, Вт",discharge_w:"BMS · U × I розряду, Вт"};
      for(const [name,label] of Object.entries(labels)){
        const r=d.stats[name],row=element("tr","");row.dataset.metric=name;
        for(const value of [label,...[r.low,r.mean,r.high].map(v=>v==null?"—":pretty(Number(v),3)),r.n?r.zeros:"—",r.n])
          row.appendChild(element("td","",String(value)));
        body.appendChild(row);
      }
      add(table,head,body);wrap.appendChild(table);
      add(out,element("p","subtle","Спочатку додаємо значення зі знаками в одному циклі (до "+d.pair_limit_s+
        " с), потім обчислюємо статистику за вимірами. Протилежні знаки потужності гілок у "+d.opposing+" парах."),
        wrap,element("p","subtle","Звіти BMS через Deye №1 — "+d.bms_frames+" із "+d.pairs+" пар (до "+d.bms_limit_s+
        " с від початку циклу). "+(d.bms_frames<d.pairs?"Пропуски — "+explain(d.bms_missing)+". ":"")+
        "Напруга та струмові обмеження взяті з одного кадру. Фізичні ліміти та напрям струму не підтверджені."),
        element("p","subtle battery-pair-peak","Найбільша за модулем сума — "+pretty(Number(d.peak.net_w),0)+" Вт · "+
        d.peak.at.join(" / ")+" · кадри "+d.peak.frames.join(" / ")));
      const weighted=d.time_statistics;
      if(weighted?.method==="paired_cycle_linear_time_v1"&&weighted.physical_verified===false){
        const w=element("div","battery-time-statistics"),table=element("table",""),head=element("thead",""),tr=element("tr",""),body=element("tbody","");
        for(const label of ["Вимір","Середньозважене","Покрито, год","Без покриття, год"])tr.appendChild(element("th","",label));
        head.appendChild(tr);
        const hours=x=>x==null?"—":pretty(Number(x)/3600,3),fmt=x=>x==null?"—":pretty(Number(x),3);
        for(const [key,label] of Object.entries(labels)){
          const r=weighted.statistics[key],row=element("tr","");row.dataset.timeMetric=key;
          for(const value of [label,fmt(r.mean),hours(r.covered_seconds),hours(r.excluded_seconds)])row.appendChild(element("td","",value));
          body.appendChild(row);
        }
        add(table,head,body);
        const scroll=element("div","weather-table-scroll");scroll.appendChild(table);
        add(w,element("h3","","Середньозважена статистика"),element("p","subtle","Лінійна оцінка за парними циклами; проміжки понад "+weighted.max_gap_seconds+" с і відхилені записи не враховуються."),scroll);
        const soc=weighted.soc,tiles=element("div","weather-stats");
        for(const [key,label,value,unit] of [["mean","SOC середньозважений",soc.mean,"%"],["rise","Макс. зростання SOC",soc.max_rise_pp,"в.п."],["fall","Макс. зменшення SOC",soc.max_fall_pp,"в.п."],["covered","Покриття SOC",Number(soc.covered_seconds)/3600,"год"],["excluded","Без покриття SOC",Number(soc.excluded_seconds)/3600,"год"]]){
          const tile=element("div","weather-stat");tile.dataset.socMetric=key;add(tile,element("small","",label),element("strong","",value==null?"—":fmt(value)+" "+unit));tiles.appendChild(tile);
        }
        const bands=element("div","weather-stats");
        for(const b of soc.bands){
          const tile=element("div","weather-stat");tile.dataset.socBand=String(b.low);add(tile,element("small","",b.low+"–"+b.high+"%"+(b.high===100?"":" (без верхньої межі)")),element("strong","",b.seconds==null?"—":hours(b.seconds)+" год"));bands.appendChild(tile);
        }
        add(w,element("h3","","Розподіл часу за SOC · Deye №1"),tiles,bands,element("p","subtle","SOC MASTER; не сума та не середнє двох інверторів. Час прив’язаний до пізнішого виміру пари."));
        add(w,element("h3","","Замкнені зміни SOC"),element("p","subtle","Кандидат: спостережене повернення до початкового SOC після зміни не менш ніж "+soc.min_cycle_depth_pp+" в.п., без пропусків. Відношення розряду до заряду не є фізично підтвердженим ККД. Знайдено: "+soc.cycles.length+"."));
        if(soc.cycles.length){
          const t=element("table",""),h=element("thead",""),r=element("tr",""),b=element("tbody","");
          for(const title of ["Початок UTC","Кінець UTC","SOC, %","Глибина, в.п.","Заряд, кВт·год","Розряд, кВт·год","Розряд / заряд, %"])r.appendChild(element("th","",title));h.appendChild(r);
          for(const c of soc.cycles){const row=element("tr","");for(const v of [c.start,c.end,fmt(c.start_soc),fmt(c.depth_pp),fmt(c.charge_kwh),fmt(c.discharge_kwh),fmt(c.discharge_to_charge_pct)])row.appendChild(element("td","",v));b.appendChild(row);}
          add(t,h,b);const scroll=element("div","weather-table-scroll");scroll.appendChild(t);w.appendChild(scroll);
        }
        add(w,solarExportButton(d,"battery-paired-day"));out.appendChild(w);
      }
    }catch(_){if(current(cycle)&&token===rev)out.textContent="Не вдалося прочитати статистику пар. Повторіть запит.";}
    finally{if(token===rev)run.disabled=false;}
  };
}

function batteryCode(record){
  if(record?.value==null)return "немає підтвердженого запису";
  const raw=String(record.value);
  if(!/^[0-9a-f]{4}$/i.test(raw))return "невідомий формат коду";
  const word=parseInt(raw,16),bits=[];
  for(let i=0;i<16;i++)if(word&(1<<i))bits.push(i);
  return "0x"+raw.toUpperCase()+" · "+(bits.length?"встановлені біти "+bits.join(", "):"встановлених бітів немає")+
    " · "+record.observed_at_utc+" · кадр "+record.frame_id;
}

// Existing materialized daily report: never label estimated energy as counter data.
function renderBatteryPeriodRollup(host,data){
  const fmt=(v,n=3)=>v==null?"—":pretty(Number(v),n);
  const net=data.common_energy_estimate,rows=data.daily_rows;
  host.replaceChildren(element("h3","","Спільна АКБ · збережені добові підсумки"));
  if(data.detail_state!=="not_requested")host.appendChild(element("p","subtle","Детальна вибірка недоступна. Показано окремий збережений розрахунок."));
  if(!net||!Array.isArray(rows)||data.aggregation_verified!==false||data.physical_efficiency_verified!==false){
    host.appendChild(createEmpty("Підсумки недоступні","Не вдалося прочитати сумісний Rollup."));return;
  }
  const stats=element("div","weather-stats");
  for(const [key,label,v,unit] of [["charge","Заряд",net.net_charge_kwh,"кВт·год"],["discharge","Розряд",net.net_discharge_kwh,"кВт·год"],["turnover","Оборот за лічильниками (заряд + розряд)",net.net_throughput_kwh,"кВт·год"],["gross","Валовий оборот за потужністю",net.gross_branch_throughput_kwh,"кВт·год"],["cycles","Еквівалент циклів за заданою ємністю",net.equivalent_cycles_estimate,""],["coverage","Покриття",net.coverage_pct,"%"]]){
    const tile=element("div","weather-stat");tile.dataset.periodMetric=key;add(tile,element("small","",label),element("strong","",fmt(v)+(v==null||!unit?"":" "+unit)));stats.appendChild(tile);
  }
  add(host,stats,element("p","subtle","Збережені добові підсумки: "+net.available_days+" із "+net.elapsed_days+" діб; без підсумку "+net.missing_days+" діб. Відставання від межі звіту: "+(net.cutoff_lag_seconds==null?"—":fmt(Number(net.cutoff_lag_seconds)/60,1)+" хв")+"."),
    element("p","subtle","Нетто-оцінка за спільними покритими ділянками восьми потоків PV, Офіс, Мережа та АКБ двох Deye. Не сума лічильників і не фізично підтверджений ККД. Майбутні дні не входять у знаменник. Детальні SOC, SOH і лічильники — в окремому режимі."));
  const names={full:"Повне покриття",partial:"Часткове покриття",missing:"Немає підсумку",needs_rebuild:"Потрібне оновлення підсумку"};
  const A=productCharts();
  const detail=element("p","subtle battery-period-detail");
  function choose(i){
    const r=rows[i];if(!r)return;
    detail.textContent=r.date+" · "+(names[r.coverage_state]||r.coverage_state)+" · заряд "+fmt(r.net_charge_kwh)+" кВт·год · розряд "+fmt(r.net_discharge_kwh)+" кВт·год · покрито "+fmt(Number(r.covered_seconds)/3600)+" із "+fmt(Number(r.elapsed_seconds)/3600)+" год"+(r.source_cutoff?" · межа джерела UTC "+r.source_cutoff:"");
  }
  const keys=["battery_charge_total","battery_discharge_total"];
  const buckets=rows.map(r=>({start:r.start,end:r.end,label:r.date,local_key:r.date,
    channels:Object.fromEntries(keys.map((k,i)=>[k,{status:r.coverage_state,value:r[i?"net_discharge_kwh":"net_charge_kwh"],first_at:null,last_at:null}]))}));
  const csv=()=>{
    const columns=["date","start","end","coverage_state","source_cutoff","elapsed_seconds","covered_seconds","net_charge_kwh","net_discharge_kwh"];
    return "\uFEFF"+[columns.join(","),...rows.map(r=>columns.map(k=>A.csvCell(r[k],["elapsed_seconds","covered_seconds","net_charge_kwh","net_discharge_kwh"].includes(k))).join(","))].join("\r\n")+"\r\n";
  };
  const chart=A?.energyProfile({buckets,metricKeys:keys,preferenceKey:"battery-period",route:"battery",label:"Добова нетто-енергія АКБ",csv,onSelect:choose});
  if(chart)add(host,element("h3","","Добова енергія АКБ · кВт·год"),chart);
  if(rows.length)host.appendChild(detail);
  if(rows.length){
    const scroll=element("div","weather-table-scroll"),table=element("table","battery-period-table"),head=element("thead",""),tr=element("tr",""),body=element("tbody","");
    for(const h of ["Доба","Заряд, кВт·год","Розряд, кВт·год","Покрито, год","Очікувано, год","Стан"])tr.appendChild(element("th","",h));head.appendChild(tr);
    for(const [i,r] of rows.entries()){
      const row=element("tr","");row.dataset.day=r.date;
      const link=element("button","rv7-range",r.date);link.type="button";link.onclick=()=>{choose(i);chart?.selectEnergyInterval(i);};
      const first=element("td","");first.appendChild(link);row.appendChild(first);
      for(const v of [fmt(r.net_charge_kwh),fmt(r.net_discharge_kwh),fmt(Number(r.covered_seconds)/3600),fmt(Number(r.elapsed_seconds)/3600),names[r.coverage_state]||r.coverage_state])row.appendChild(element("td","",v));
      body.appendChild(row);
    }
    add(table,head,body);scroll.appendChild(table);host.appendChild(scroll);choose(rows.length-1);
  }
  host.appendChild(solarExportButton(data,"battery-analytics"));
}

function renderBmsReportHistory(cycle,host,device,context){
  if(!device)return;
  const box=element("details","product-analytics bms-report-history"),tools=element("div","product-analytics-controls"),out=element("div","");
  const date=settingsField(tools,"Дата історії BMS",sharedDay(Date.now()),"date");
  context.bindDay(date);
  const field=settingsField(tools,"Архівний звіт BMS","p3_0122","select",[["p3_0122","Alarm · 220"],["p3_0123","Fault · 221"],["p3_0161","Уточнена ємність · 592"]]);
  const run=element("button","rv7-range","Прочитати історію BMS");run.type="button";tools.appendChild(run);
  add(box,element("summary","","Історія кодів BMS та уточненої ємності"),tools,out);host.appendChild(box);
  let rev=0;
  function clear(){rev++;run.disabled=false;out.textContent="Параметри змінено. Прочитайте історію.";}
  date.addEventListener("change",clear);field.addEventListener("change",clear);
  box.addEventListener("toggle",()=>{if(!box.open)clear();});
  run.onclick=async()=>{
    if(!box.open||!date.value)return;
    const selected=field.value,day=date.value,lo=+parseKyiv(day+"T00:00",false);
    const next=new Date(day+"T12:00:00Z");next.setUTCDate(next.getUTCDate()+1);
    const hi=+parseKyiv(next.toISOString().slice(0,10)+"T00:00",false);
    if(!Number.isFinite(lo)||!Number.isFinite(hi)||hi<=lo)return;
    const token=++rev;run.disabled=true;out.textContent="Читання архіву MASTER…";
    try{
      const d=await api("/bms/report-history?"+new URLSearchParams({field:selected,device,start:new Date(lo).toISOString(),end:new Date(hi).toISOString()}));
      if(!current(cycle)||token!==rev||!box.open)return;
      if(d.method!=="bms_report_history_v1"||d.source_slot!==1||d.device_key!==device||d.field!==selected||d.physical_meaning_verified!==false||!Array.isArray(d.points))throw Error("contract");
      out.replaceChildren(element("p","subtle","MASTER · "+d.observed+" записів · виключено "+d.rejected+(d.truncated?" · ліміт вибірки досягнуто":"")+". Значення лише на час запису; відсутність коду не означає відсутності аварії. Значення бітів і фізична ємність не підтверджені."));
      const code=selected!=="p3_0161",valid=d.points.filter(p=>p.value_decimal!=null);
      if(!valid.length){out.appendChild(createEmpty("Немає підтверджених звітів","Відсутні дані не замінено нулями."));return;}
      const display=v=>v==null?"—":code?"0x"+Number(v).toString(16).toUpperCase().padStart(4,"0"):pretty(Number(v),0)+" А·год";
      const rows=d.points.filter((p,i)=>i===0||i===d.points.length-1||p.value_decimal!==d.points[i-1].value_decimal||p.value_decimal==null&&d.points[i-1].value_decimal!=null);
      const wrap=element("div","weather-table-scroll"),table=element("table","bms-report-table"),head=element("thead",""),tr=element("tr",""),body=element("tbody","");
      for(const h of ["Час · Київ","Звіт","Кадр","Poll"])tr.appendChild(element("th","",h));head.appendChild(tr);
      for(const p of rows.slice(-250)){const row=element("tr","");for(const v of [time(p.observed_at_utc),display(p.value_decimal),p.frame_id??"—",p.poll_id??"—"])row.appendChild(element("td","",String(v)));body.appendChild(row);}
      add(table,head,body);wrap.appendChild(table);add(out,wrap,element("p","subtle","Таблиця: останні до 250 змін записаних значень та межі. Це не безперервний журнал аварій."),solarExportButton(d,"bms-report-history"));
      if(!code)out.appendChild(multiDeviceChart([{key:"battery_capacity_report",slot:1,label:"Уточнена ємність · Deye №1",points:d.points}],d.unit,lo,hi));
    }catch(_){if(current(cycle)&&token===rev)out.replaceChildren(createEmpty("Історія недоступна","Повторіть запит."));}
    finally{if(token===rev)run.disabled=false;}
  };
}
function renderBatteryAnalytics(cycle,host,devices,passport,context){
  const box=element("details","product-analytics battery-energy-analytics"),tools=element("div","product-analytics-controls"),out=element("div","");
  const d=devices.find(d=>Number(d.slot_no)===1),stamp=Date.parse(d?.values?.battery_soc?.observed_at_utc);
  const date=settingsField(tools,"Дата аналітики АКБ",sharedDay(Number.isFinite(stamp)?stamp:Date.now()),"date");
  const period=settingsField(tools,"Період АКБ","month","select",[["day","Доба"],["month","Місяць"],["year","Рік"]]);
  context.bindDay(date);
  const source=settingsField(tools,"Джерело періодного звіту","rollup","select",[["rollup","Добові підсумки (швидко)"],["detail","Лічильники та статистика (детально)"]]);
  const cap=settingsField(tools,"Ємність АКБ на шкалі SOC 0–100%, кВт·год","","number");cap.min=".01";cap.max="10000";cap.step=".01";
  context.bind("capacity",cap);
  const run=element("button","rv7-range","Розрахувати оборот АКБ");run.type="button";
  batteryPassportInput(tools,cap,passport);add(tools,run);add(box,element("summary","","Енергетичний оборот та статистика АКБ"),tools,out);host.appendChild(box);
  let rev=0;
  const fmt=(v,n=2)=>v==null?"—":pretty(Number(v),n);
  function invalid(){rev++;run.disabled=false;out.replaceChildren(element("p","subtle","Параметри змінено. Повторіть розрахунок."));}
  for(const f of [date,period,cap,source])f.addEventListener("change",invalid);
  period.addEventListener("change",()=>{source.disabled=period.value==="day";});
  cap.addEventListener("input",invalid);
  async function refresh(){
    if(!current(cycle)||!box.open||!date.value)return;
    if(cap.validity?.valid===false){out.replaceChildren(createEmpty("Некоректна ємність","Вкажіть допустиме значення або залиште поле порожнім."));return;}
    const fast=period.value!=="day"&&source.value==="rollup";
    const token=++rev;run.disabled=true;out.replaceChildren(element("p","subtle",fast?"Читання збережених добових підсумків…":"Читання лічильників та статистики АКБ…"));
    try{
      const data=await api("/battery/analytics?"+new URLSearchParams({date:date.value,period:period.value,capacity_kwh:cap.value,compare:"1",net:period.value==="day"?"battery-v1":"1",method:"branch-calendar-v1",...(fast?{rollup_only:"1"}:{})}));
      if(!current(cycle)||token!==rev||!box.open)return;
      if(data.method==="battery_period_rollup_view_v1"){renderBatteryPeriodRollup(out,data);return;}
      if(data.counter_scope!=="branch_gross_sum"||data.physical_scope_verified!==false||data.aggregation_verified!==false||!data.summary){out.replaceChildren(createEmpty("Аналітика АКБ недоступна","Немає узгодженого розрахунку обох гілок."));return;}
      const s=data.summary;
      const scopeNote="Енергетичні показники — валова сума приростів обох гілок за спільні години. SOC, SOH, напруга, температура, струм і потужність у таблиці статистики — окремі записи Deye №1. Фізична агрегація та ККД не підтверджені.";
      const otherNote=(data.branch_totals||[]).map(r=>" Deye №"+r.slot+": заряд "+fmt(r.charge_kwh)+" кВт·год, розряд "+fmt(r.discharge_kwh)+" кВт·год; "+r.matched_hours+" спільних год.").join("");
      const daily=period.value==="day",net=daily?data.battery_net_estimate:data.common_energy_estimate;
      const netAvailable=net?.state==="estimated"&&net.aggregation_verified===false&&
        (daily?net.method==="battery_two_branch_net_v1"&&net.physical_capacity_verified===false&&
          net.physical_efficiency_verified===false&&net.sign_verified===false&&net.active_seconds!=null:net.estimated===true);
      const netNote=netAvailable
        ?" Оцінка спільної АКБ за покритими ділянками: заряд "+fmt(net.net_charge_kwh,3)+" кВт·год, розряд "+fmt(net.net_discharge_kwh,3)+" кВт·год, оборот "+fmt(net.net_throughput_kwh,3)+" кВт·год; покриття "+fmt(net.coverage_pct)+"%. Валовий оборот гілок "+fmt(net.gross_branch_throughput_kwh,3)+" кВт·год."
          +(net.equivalent_cycles_estimate==null?"":" Умовний еквівалент циклів за заданою ємністю "+fmt(net.equivalent_cycles_estimate,3)+".")
          +(daily?" На тих самих відрізках зустрічні потоки зменшують оборот на "+fmt(net.opposing_flow_turnover_kwh,3)+" кВт·год. Це не виміряні втрати.":
            " Нев’язка загального балансу "+fmt(net.balance_residual_kwh,3)+" кВт·год — не виміряні втрати.")
          +(net.source==="stored_daily_rollups"?" Збережені добові підсумки: "+net.available_days+" із "+net.elapsed_days+" діб; без підсумку "+net.missing_days+" діб. Відставання останньої межі від кінця звітного інтервалу "+fmt(Number(net.cutoff_lag_seconds)/60,1)+" хв.":"")
         :" Нетто-оцінка спільної АКБ недоступна; відсутні дані не замінено нулями.";
      out.replaceChildren(element("p","subtle",scopeNote+otherNote+netNote));
      const tiles=element("div","weather-stats");
      for(const [label,value,unit,note] of [["Заряд",s.charge_kwh,"кВт·год",""],["Розряд",s.discharge_kwh,"кВт·год",""],["Оборот",s.throughput_kwh,"кВт·год","Заряд + розряд"],["Розряд / заряд за період",s.discharge_to_charge_pct,"%","Не ККД: SOC на початку та в кінці може відрізнятися"],["Баланс лічильників",s.net_charge_kwh,"кВт·год","Заряд − розряд"],["Умовний еквівалент валового обороту",s.equivalent_full_cycles,"",data.capacity_kwh==null?"Потрібна корисна ємність":"Валовий оборот / (2 × задана ємність); не фізичні цикли спільної АКБ"]]){
        const tile=element("div","weather-stat");add(tile,element("small","",label),element("strong","",fmt(value)+(value==null?"":" "+unit)),element("small","subtle",note));tiles.appendChild(tile);
      }
      add(out,tiles,element("p","subtle",s.matched_intervals+" / "+s.expected_intervals+" узгоджених годин · "+s.exact_intervals+" точних · "+s.estimated_intervals+" оцінених · "+fmt(s.coverage_pct)+"% покриття. Пропуски не екстраполюються."),solarExportButton(data,"battery-analytics"));
      if(daily&&netAvailable){
        const v=net.comparison;
        if(v?.method==="battery_common_hours_v1"&&v.unit==="kWh"&&v.physical_verified===false&&v.same_snapshot===false){
          const panel=element("div","battery-common-hours"),stats=element("div","weather-stats");
          add(panel,element("h3","","Оборот АКБ за спільні години"),
            element("p","subtle","Враховано "+v.matched+" год. Точні межі лічильників — "+v.exact+", оцінені — "+v.estimated+". Виключено годин — "+v.excluded+". Потрібні чотири прирости та покриття обох гілок за всю годину."));
          const t=v.totals;
          const fields=["counter_charge","counter_discharge","gross_charge","gross_discharge","net_charge","net_discharge","counter_minus_gross","opposing_turnover"];
          if(v.matched>0&&t&&fields.every(k=>["string","number"].includes(typeof t[k])&&String(t[k]).trim()!==""&&Number.isFinite(Number(t[k])))){
            for(const [key,label,value] of [
              ["counter","Валовий оборот за лічильниками",Number(t.counter_charge)+Number(t.counter_discharge)],
              ["gross","Валовий оборот за потужністю",Number(t.gross_charge)+Number(t.gross_discharge)],
              ["net","Оборот спільної АКБ",Number(t.net_charge)+Number(t.net_discharge)],
              ["counter_minus_gross","Лічильники мінус валовий інтеграл",t.counter_minus_gross],
              ["opposing_turnover","Взаємне погашення потоків",t.opposing_turnover]]){
              const tile=element("div","weather-stat");tile.dataset.turnover=key;
              add(tile,element("small","",label),element("strong","",fmt(value,6)+" кВт·год"));stats.appendChild(tile);
            }
            add(panel,stats,element("p","subtle","Спільний оборот визначено після додавання потужностей зі знаком. Взаємне погашення потоків не є втратами. Часові межі однакові, знімки БД окремі."));
          }else panel.appendChild(element("p","subtle","Немає спільних повних годин для порівняння."));
          out.appendChild(panel);
        }
        const activity=element("div","weather-stats"),a=net.active_seconds;
        const hours=x=>x==null?null:Number(x)/3600;
        for(const [label,value,unit] of [["Заряд",hours(a.charge),"год"],["Розряд",hours(a.discharge),"год"],["Без обміну",hours(a.idle),"год"],["Без покриття",hours(net.excluded_seconds),"год"],["Середня потужність під час заряду",net.mean_active_charge_kw,"кВт"],["Середня потужність під час розряду",net.mean_active_discharge_kw,"кВт"],["Середня зі знаком за весь покритий час",net.mean_signed_kw,"кВт"]]){
          const tile=element("div","weather-stat");add(tile,element("small","",label),element("strong","",value==null?"—":fmt(value,3)+" "+unit));activity.appendChild(tile);
        }
        add(out,element("h3","","Спільна АКБ · оцінка за потужністю двох Deye"),activity);
      }
      if(data.operation){
        const o=data.operation,c=o.interval_counts,activity=element("div","weather-stats");
        for(const [label,value,unit] of [["Лише заряд",c.charge_only,"інтервалів"],["Лише розряд",c.discharge_only,"інтервалів"],["Заряд і розряд в одному вікні",c.both,"інтервалів"],["Нульовий оборот",c.idle,"інтервалів"],["Середня потужність заряду",o.mean_charge_kw,"кВт"],["Середня потужність розряду",o.mean_discharge_kw,"кВт"],["Середня інтенсивність обороту",o.mean_throughput_kw,"кВт"]]){
          const tile=element("div","weather-stat");add(tile,element("small","",label),element("strong","",fmt(value)+(value==null?"":" "+unit)));activity.appendChild(tile);
        }
        add(out,element("h3","","Режими роботи АКБ за лічильниками"),activity,element("p","subtle","Кількість інтервалів, не час роботи. Заряд і розряд у межах одного вікна не означають одночасні потоки. Середня потужність за всіма узгодженими вікнами, включно з нульовими. Виключено: відсутні/некоректні "+o.excluded.missing_or_invalid+", неузгоджені "+o.excluded.unaligned+"."));
      }
      const labels={battery_soc:["SOC","%"],battery_soh:["SOH · BMS","%"],battery_temperature:["Температура","°C"],battery_power:["Потужність (+ розряд / − заряд)","кВт"],battery_voltage:["Напруга","В"],battery_current:["Струм","А"]};
      const stats=element("div","weather-table-scroll"),table=element("table",""),head=element("thead",""),tr=element("tr",""),rows=element("tbody","");
      for(const h of ["Показник","Мін.","Середнє","Макс.","Коректні / усі записи"])tr.appendChild(element("th","",h));head.appendChild(tr);
      for(const [k,[label,unit]] of Object.entries(labels)){const r=s.statistics[k]||{samples:0,valid_samples:0},row=element("tr","");for(const v of [label+" · "+unit,fmt(r.min),fmt(r.mean),fmt(r.max),r.valid_samples+" / "+r.samples])row.appendChild(element("td","",v));rows.appendChild(row);}
      add(table,head,rows);stats.appendChild(table);
      add(out,element("h3","","SOC, SOH та температурний режим · Deye №1"),stats,element("p","subtle","Середні значення — за записами; середньозважені за часом доступні у звіті парних вимірів. SOH — лише придатний ненульовий запис Decoder, не оцінка залишкового ресурсу."));
      const buckets=data.buckets,first=Date.parse(buckets[0]?.start),last=Date.parse(buckets.at(-1)?.end);
      const series=(keys,values,metric)=>keys.map(([key,label,color],i)=>({key:metric,label,color,slot:i+1,dashed:i===1,points:buckets.map(b=>({observed_at_utc:b.start,value_decimal:values(b,key)}))}));
      const charts=[["Заряд і розряд","кВт·год",series([["charge_kwh","Заряд","#4788e6"],["discharge_kwh","Розряд","#199d8d"]],(b,k)=>b.energy?.[k]??null,"battery_power")],["Діапазон SOC · Deye №1","%",series([["min","Мінімум","#4788e6"],["max","Максимум","#199d8d"]],(b,k)=>b.statistics?.battery_soc?.[k]??null,"battery_soc")]];
      for(const [key,[label,unit]] of Object.entries(labels).filter(([key])=>key!=="battery_soc"))charts.push([label+" · діапазон записів · Deye №1",unit,series([["min","Мінімум","#4788e6"],["max","Максимум","#199d8d"],["mean","Середнє","#b78c36"]],(b,k)=>b.statistics?.[key]?.[k]??null,key)]);
      const available=charts.filter(([, ,lines])=>lines.some(l=>l.points.some(p=>p.value_decimal!=null)));
      if(available.length){
        const picker=settingsField(out,"Графік статистики АКБ","0","select",available.map(([label],i)=>[String(i),label]));
        const graph=element("div","battery-stat-plot");out.appendChild(graph);
        function draw(){const selected=available[Number(picker.value)];if(!selected)return;const [label,unit,lines]=selected;graph.replaceChildren(element("h3","",label),multiDeviceChart(lines,unit,first,last));}
        picker.addEventListener("change",draw);draw();
      }
    }catch(_){if(current(cycle)&&token===rev&&box.open)out.replaceChildren(createEmpty("Аналітика АКБ недоступна","Повторіть запит."));}
    finally{if(token===rev)run.disabled=false;}
  }
  run.onclick=refresh;box.addEventListener("toggle",()=>{if(box.open)refresh();else{rev++;run.disabled=false;}});
}

function renderTouSettings(cycle,host,reserveField){
  const section=element("details","product-analytics"),out=element("div","");
  section.appendChild(element("summary","","Time of Use та налаштування АКБ · архів"));
  const refresh=element("button","rv7-range","Зчитати налаштування");refresh.type="button";
  add(section,element("p","subtle","Останні підтверджені записи MySQL, не одночасний знімок. Годинник, активація TOU, доступність мережі та фізичні ліміти не підтверджені. Розклад не замінює вікна мережі."),refresh,out);host.appendChild(section);
  let rev=0,expiry;
  async function read(){
    clearTimeout(expiry);
    const opened=Date.now(),started=performance.now(),token=++rev;refresh.disabled=true;out.replaceChildren(element("p","subtle","Зчитування архіву…"));
    try{
      const d=await api("/battery/tou-settings");
      if(!current(cycle)||token!==rev||!section.open)return;
      if(d.method!=="tou-archive-v1"||d.control_commands!==false||d.schedule_verified!==false||d.grid_availability_verified!==false||d.physical_limits_verified!==false||!d.slots)throw Error("contract");
      const get=(slot,n,bms=false)=>d.slots[String(slot)]?.[bms?"bms":"settings"]?.["p3_"+String(n).padStart(4,"0")];
      const value=x=>x?.value==null?"—":x.value;
      const label=x=>x?.value==null?"—":x.value+(x.unit?" "+x.unit:"")+" · "+x.age_seconds+" с";
      const table=(headers,rows)=>{
        const wrap=element("div","weather-table-scroll"),t=element("table",""),head=element("thead",""),tr=element("tr",""),body=element("tbody","");
        for(const h of headers)tr.appendChild(element("th","",h));head.appendChild(tr);
        for(const cells of rows){const row=element("tr","");for(const cell of cells)row.appendChild(element("td","",String(cell)));body.appendChild(row);}
        add(t,head,body);wrap.appendChild(t);return wrap;
      };
      out.replaceChildren(element("p","subtle",d.schedule_values_match===true?"Збережені значення TOU обох інверторів збігаються.":d.schedule_values_match===false?"Збережені значення TOU відрізняються.":"Неповний розклад TOU."));
      for(const slot of [1,2]){
        const clock=d.slots[String(slot)]?.clock;
        const clockLabels={missing:"немає підтвердженого запису",invalid:"некоректний запис",archived:"архівний запис",matches_kyiv_at_capture:"збіг із Києвом у момент зчитування",differs_from_kyiv_at_capture:"розбіжність із Києвом у момент зчитування"};
        if(clock)out.appendChild(element("p","subtle","Годинник Deye №"+slot+": "+(clockLabels[clock.state]||"невідомо")+(clock.observation?" · "+clock.observation.value+" · вік "+clock.observation.age_seconds+" с":"")+(Number.isFinite(clock.offset_from_kyiv_seconds)?" · відхилення "+clock.offset_from_kyiv_seconds+" с":"")));
        const plain=x=>x?.value==null?"—":x.value+(x.unit?" "+x.unit:""),ages=[];
        const rows=[];for(let i=0;i<6;i++){const cells=[66+i,72+i,78+i,84+i,90+i].map(n=>get(slot,n));for(const c of cells)if(c&&Number.isFinite(Number(c.age_seconds)))ages.push(Number(c.age_seconds));rows.push([i+1,...cells.map(plain)]);}
        add(out,element("h3","","Deye №"+slot+" · TOU: "+label(get(slot,65))),table(["Програма","Час","Power","Напруга","SOC","Заряд"],rows),
          element("p","subtle",ages.length?"Вік записів програм: "+Math.min(...ages)+(Math.max(...ages)!==Math.min(...ages)?"–"+Math.max(...ages):"")+" с":"Записів програм немає"));
      }
      const specs=[[21,"Налаштована ємність"],[161,"Уточнена ємність (звіт)"],[27,"Макс. струм заряду"],[28,"Макс. струм розряду"],
        [33,"Shutdown SOC"],[34,"Restart SOC"],[35,"Low SOC"],[43,"Струм генератора"],[45,"Початок заряду Grid"],[46,"Струм Grid"]];
      const panel=table(["Параметр","Deye №1","Deye №2","Зіставлення записів"],specs.map(([n,l])=>{
        const pair=d.setting_pairs?.["p3_"+String(n).padStart(4,"0")];
        const diff=pair?.state==="different"&&pair.difference!=null&&Number.isFinite(Number(pair.difference));
        return [l+(pair?" · "+pair.address:""),label(get(1,n)),label(get(2,n)),
          diff?"№1 − №2 = "+pretty(Number(pair.difference),3)+" "+pair.unit:
          pair?.state==="equal"?"Збігаються":pair?.state==="invalid"?"Потребує перевірки":pair?"Неповні дані":"—"];
      }));
      panel.className+=" battery-setting-pairs";
      add(out,element("h3","","Налаштування та звіти · вік на час запиту"),panel,
        element("p","subtle","102 — ємність банку, задана в інверторі (при номінальних 51,2 В 600 А·год відповідають 30,72 кВт·год); 592 — уточнена ємність за звітом BMS. Різниця між ними не визначає SOH і не доводить помилку налаштування. Показники двох Deye не додаються. Час записів може відрізнятися."));
      add(out,element("h3","","Звіти BMS · Deye №1"),table(["Параметр","Значення · вік"],[[113,"Напруга заряду"],[114,"Напруга розряду"],[115,"Ліміт струму заряду (задає BMS)"],[116,"Ліміт струму розряду (задає BMS)"],[117,"SOC"],[118,"Напруга"],[119,"Струм (звіт)"],[120,"Макс. струм заряду (BMS)"],[121,"Макс. струм розряду (BMS)"]].map(([n,l])=>[l,label(get(1,n,true))])));
      out.appendChild(element("p","subtle","Значення струмів BMS є звітами регістрів. Не підсумовуються та не використовуються як перевірені фізичні ліміти."));
      add(out,element("h3","","Коди BMS · останній запис Deye №1"),
        table(["Регістр","Слово й позиції бітів від 0"],[["Alarm · 220",batteryCode(get(1,122,true))],["Fault · 221",batteryCode(get(1,123,true))]]),
        element("p","subtle","Коди наведено на час запису. Значення окремих бітів потребують підтвердженої карти BMS. Максимальні струми в налаштуваннях стосуються кожного інвертора окремо."));
      const candidate=d.scenario_reserve_candidate_pct,low=d.setting_pairs?.p3_0035;
      const allowed=Number.isInteger(candidate)&&candidate>=0&&candidate<=100&&low?.state==="equal"&&
        low.unit==="%"&&low.address===117&&Number.isInteger(low.oldest_seconds)&&low.oldest_seconds>=0&&
        [1,2].every(slot=>{const x=get(slot,35);return x?.unit==="%"&&x.numeric===true&&x.value!=null&&
          Number(x.value)===candidate&&x.fc===3&&x.words?.length===1&&x.words[0]===117&&
          Number.isInteger(x.age_seconds)&&x.age_seconds>=0&&x.age_seconds<=low.oldest_seconds;});
      if(allowed){
        const use=element("button","rv7-range","Підставити Low SOC "+candidate+"% як резерв сценарію");use.type="button";
        const remaining=()=>1000*(600-low.oldest_seconds)-Math.max(performance.now()-started,Date.now()-opened);
        function expire(){use.disabled=true;use.textContent="Оновіть застарілі дані Low SOC";}
        use.onclick=()=>{
          if(!current(cycle)||token!==rev||!section.open)return;
          if(remaining()<=0){expire();return;}
          reserveField.value=String(candidate);reserveField.dispatchEvent(new Event("input",{bubbles:true}));
        };
        if(remaining()<=0)expire();else expiry=setTimeout(expire,remaining());
        out.appendChild(use);
      }else out.appendChild(element("p","subtle","Резерв вводиться вручну. Для підстановки потрібні однакові підтверджені Low SOC обох Deye за останні 10 хв."));
    }catch(_){if(current(cycle)&&token===rev&&section.open)out.replaceChildren(createEmpty("Налаштування недоступні","Повторіть читання архіву."));}
    finally{if(token===rev)refresh.disabled=false;}
  }
  refresh.onclick=read;
  section.addEventListener("toggle",()=>{if(section.open)read();else{clearTimeout(expiry);rev++;refresh.disabled=false;}});
}

function renderNightPlan(cycle,host,passport,context){
  const box=element("details","product-analytics battery-night-plan"),tools=element("div","product-analytics-controls"),out=element("div","");
  const tomorrow=new Date(sharedDay(Date.now())+"T12:00:00Z");tomorrow.setUTCDate(tomorrow.getUTCDate()+1);
  const fields={date:settingsField(tools,"Дата планування",tomorrow.toISOString().slice(0,10),"date")};
  for(const [key,label,value,min,max,step] of [
    ["capacity_kwh","Ємність на шкалі SOC 0–100%, кВт·год","",.01,10000,.01],["initial_soc","SOC на початку заряджання, %","",0,100,1],
    ["reserve_soc","Резерв SOC, %","",0,100,1],["grid_charge_kw","Потужність мережі саме для заряду, кВт","",0,40,.01],
    ["charge_hours","Доступні години заряджання","",0,24,.25],["start_hour","Початок прогнозного періоду, год",6,0,23,1],
    ["charge_efficiency","Коефіцієнт заряду (0–1)",.95,.5,1,.01],["discharge_efficiency","Коефіцієнт розряду (0–1)",.95,.5,1,.01],
    ["load_factor","Множник резерву навантаження",1.2,1,3,.05],
    ["battery_charge_limit_kw","Ліміт заряду АКБ (DC), кВт","",0,40,.01],["battery_discharge_limit_kw","Ліміт розряду АКБ (DC), кВт","",0,40,.01],
    ["pv_dc_to_ac_efficiency","Коефіцієнт перетворення PV DC → AC",.95,.5,1,.01],["horizon_hours","Горизонт сценарію, год",24,1,48,1]
  ]){const f=settingsField(tools,label,String(value),"number");f.min=String(min);f.max=String(max);f.step=String(step);fields[key]=f;}
  context.bind("capacity",fields.capacity_kwh);context.bind("reserve",fields.reserve_soc);
  batteryPassportInput(tools,fields.capacity_kwh,passport);
  fields.history_days=settingsField(tools,"Глибина історії, діб","7","select",[["7","7"],["14","14"],["30","30"]]);
  fields.history_days.setAttribute("aria-label","Глибина історії, діб");
  fields.load_history_mode=settingsField(tools,"Джерело профілю споживання","counter","select",[["counter","Прирости лічильників · обидві гілки"],["common_rollup","Спільний профіль потужності · добові підсумки"]]);
  fields.load_history_mode.setAttribute("aria-label","Джерело профілю споживання");
  fields.pv_mode=settingsField(tools,"Сонячний сценарій","zero","select",[["zero","Без сонця · консервативний сценарій"],["manual","Ручний сценарій · рівномірна генерація"],["hourly","Ручний погодинний сценарій"],["cached","Збережений прогноз PV (якщо доступний)"]]);
  fields.pv_mode.setAttribute("aria-label","Сонячний сценарій");
  fields.tou_reference=settingsField(tools,"Порівняння з TOU","0","select",[["0","Без порівняння"],["1","Архівні SOC-завдання · лише порівняння"]]);
  fields.tou_reference.setAttribute("aria-label","Порівняння з TOU");
  const manual=element("div","product-analytics-controls");box.appendChild(element("summary","","План нічного заряджання АКБ"));
  const horizonNote=element("p","subtle","Початковий SOC — припущення до попереднього заряджання, не прогноз SOC на майбутню дату.");
  for(const [key,label,value,min,max,step] of [["manual_pv_kwh","Сценарна генерація AC за всі вікна горизонту, кВт·год","",0,10000,.01],["pv_first_hour","Початок генерації, год",8,0,23,1],["pv_last_hour","Кінець генерації, год",16,1,24,1]]){
    const f=settingsField(manual,label,String(value),"number");f.min=String(min);f.max=String(max);f.step=String(step);fields[key]=f;}
  manual.hidden=true;
  const hourly=element("div","product-analytics-controls");
  fields.grid_windows=settingsField(tools,"Вікна мережі (години від початку: 0-3:5,12-16:4)","","text");
  fields.grid_windows.maxLength=2048;
  fields.hourly_load=settingsField(tools,"Ручне навантаження, год:кВт·год (0:2,1:0)","","text");
  fields.hourly_load.maxLength=2048;
  fields.missing_load_kw=settingsField(tools,"Явне заміщення пропуску навантаження, кВт (необов'язково)","","number");
  fields.missing_load_kw.min="0";fields.missing_load_kw.max="40";fields.missing_load_kw.step=".01";
  fields.hourly_pv=settingsField(hourly,"PV AC, год:кВт·год (0:0,1:2, …)","","text");
  fields.hourly_pv.maxLength=2048;hourly.hidden=true;
  const run=element("button","rv7-range","Розрахувати план заряджання");run.type="button";
  add(box,element("p","subtle","Рекомендаційний сценарій site-plan-v1 на 1–48 послідовних годин. Споживання — медіана спільно покритих погодинних приростів лічильників або повних годин збереженого спільного профілю потужності за 7, 14 або 30 завершених діб (мінімум 3 для відповідної години). Для спільного профілю робочі й вихідні дні розділені. Це оцінки, не фізично підтверджений облік Офісу. Початковий SOC, ємність, резерв, доступна AC-потужність мережі та ліміти DC заряду/розряду задаються оператором. Споживання під час попереднього заряджання не моделюється; мережеве живлення не гарантовано. Вікна мережі задаються від початку горизонту, межа кінця не включається, потужність AC спільна для навантаження та заряду. Погодинний ручний PV: незадані години залишаються невідомими."),tools,horizonNote,manual,hourly,run,out);host.appendChild(box);
  renderTouSettings(cycle,box,fields.reserve_soc);
  let rev=0;
  const fmt=(v,n=2)=>v==null?"—":pretty(Number(v),n);
  const manualKeys=["manual_pv_kwh","pv_first_hour","pv_last_hour"];
  const optionalKeys=["grid_windows","hourly_load","missing_load_kw"];
  // Invalidate immediately on input, not on blur while the operator clicks Run.
  // A subsequent change event for the same values (including passport input)
  // must not shift layout or invalidate an already-started calculation.
  const fieldSignature=()=>JSON.stringify(Object.values(fields).map(f=>f.value));
  let inputSignature=fieldSignature();
  function invalidate(){
    const signature=fieldSignature();if(signature===inputSignature)return;
    inputSignature=signature;manual.hidden=fields.pv_mode.value!=="manual";hourly.hidden=fields.pv_mode.value!=="hourly";rev++;run.disabled=false;
    out.replaceChildren(element("p","subtle","Параметри змінено. Повторіть розрахунок."));
  }
  for(const f of Object.values(fields)){f.addEventListener("input",invalidate);f.addEventListener("change",invalidate);}
  box.addEventListener("toggle",()=>{if(!box.open){rev++;run.disabled=false;}});
  run.onclick=async()=>{
    if(!current(cycle)||!box.open)return;
    const query=new URLSearchParams();
    for(const [key,field] of Object.entries(fields)){
      if(manualKeys.includes(key)&&fields.pv_mode.value!=="manual")continue;
      if(key==="hourly_pv"&&fields.pv_mode.value!=="hourly")continue;
      if(optionalKeys.includes(key)&&!field.value.trim())continue;
      if(!field.value.trim()||field.validity?.valid===false){out.replaceChildren(createEmpty("Заповніть параметри","Необхідні явні характеристики АКБ та зарядного вікна."));return;}
      query.set(key,field.value);
    }
    inputSignature=fieldSignature();
    const token=++rev;run.disabled=true;out.replaceChildren(element("p","subtle","Розрахунок енергетичного сценарію…"));
    try{
      query.set("method","site-plan-v1");
      const data=await api("/battery/night-plan?"+query);
      if(!current(cycle)||token!==rev||!box.open||inputSignature!==fieldSignature())return;
      if(data.method!=="site-plan-v1"||data.counter_scope!==(query.get("load_history_mode")==="common_rollup"?"common_eight_stream_estimate":"branch_gross_sum_hypothesis")||data.aggregation_verified!==false||data.physical_limits_verified!==false||data.control_commands!==false||data.scenario_only!==true||!Array.isArray(data.hours)||data.hours.length!==Number(query.get("horizon_hours"))||data.history_days!==Number(query.get("history_days"))||!data.input_coverage){out.replaceChildren(createEmpty("План недоступний","Некоректний контракт серверного сценарію; старий алгоритм не підставляється."));return;}
      const coverage=data.input_coverage;
      if(!["history_hours","manual_load_hours","missing_load_hours","missing_pv_hours"].every(k=>Number.isInteger(coverage[k])&&coverage[k]>=0&&coverage[k]<=data.hours.length)||coverage.history_hours+coverage.manual_load_hours+coverage.missing_load_hours!==data.hours.length||(coverage.manual_load_hours>0&&!query.has("hourly_load")&&!query.has("missing_load_kw"))){out.replaceChildren(createEmpty("План недоступний","Некоректне покриття сценарію."));return;}
      const coverageText="Історія навантаження: "+coverage.history_hours+" / "+data.hours.length+" год · ручні години: "+coverage.manual_load_hours+" · пропуски навантаження: "+coverage.missing_load_hours+" · пропуски PV: "+coverage.missing_pv_hours+".";
      out.replaceChildren(element("p","subtle",coverageText));
      if(query.get("load_history_mode")==="common_rollup")out.appendChild(element("p","subtle","Джерело: спільний профіль потужності (повні години, робочі/вихідні окремо)."));
      const fd=data.forecast_input_diagnostics;
      if(query.get("pv_mode")==="cached"&&fd?.rows?.length){
        const names={not_configured:"прогноз не налаштовано",stale_or_unavailable:"кеш застарів або недоступний",unavailable:"прогноз недоступний",incompatible_power_scope:"несумісна модель PV",outside_forecast_window:"поза горизонтом прогнозу",missing_paired_prediction:"немає парного прогнозу"};
        const counts={};for(const h of fd.rows)if(h.state!=="available")counts[h.state]=(counts[h.state]||0)+1;
        if(Object.keys(counts).length)out.appendChild(element("p","subtle","PV: "+Object.entries(counts).map(([k,v])=>(names[k]||"невідомий стан")+" — "+v+" год").join(" · ")));
      }
      if(query.get("tou_reference")==="1"){
        const t=data.tou_reference;
        if(t?.state==="available"&&t.applied_to_plan===false&&t.schedule_verified===false&&t.grid_availability_verified===false&&Array.isArray(t.rows)){
          out.appendChild(element("p","subtle","TOU: архівні SOC-завдання лише для зіставлення, не змінюють розрахунок і не підтверджують режим інвертора."));
          const wrap=element("div","weather-table-scroll"),table=element("table",""),head=element("thead",""),tr=element("tr",""),body=element("tbody","");
          for(const label of ["Година · Київ","Програма","SOC TOU, %","SOC сценарію на кінець, %","Різниця, в.п."])tr.appendChild(element("th","",label));head.appendChild(tr);
          for(const h of t.rows){const row=element("tr","");for(const v of [time(h.start)+" — "+time(h.end),h.program??"—",fmt(h.reference_soc_pct),fmt(h.scenario_end_soc_pct),fmt(h.difference_pp)])row.appendChild(element("td","",String(v)));body.appendChild(row);}
          add(table,head,body);wrap.appendChild(table);out.appendChild(wrap);
        }else out.appendChild(element("p","subtle","TOU: порівняння недоступне — потрібні однакові повні актуальні архівні часи та SOC обох інверторів."));
      }
      if(!data.summary){
        const missing=(data.hours||[]).filter(h=>h.load_kwh==null||h.pv_kwh==null);
        out.appendChild(createEmpty("Недостатньо даних","Неузгоджені або відсутні години: "+missing.length+". Перевірте історію споживання та доступність прогнозу. Немає автоматичної заміни пропусків нулями."+(data.forecast_power_scope==="dc_pv_potential"?" Прогноз є оцінкою DC-потенціалу.":"")));return;
      }
      if(data.forecast_power_scope==="dc_pv_potential")add(out,element("p","subtle","Кешований прогноз — потенційна DC-генерація, не гарантована енергія для АКБ. Орієнтація: "+(data.forecast_orientation_state==="confirmed"?"підтверджена":"попередня")+". Для консервативної оцінки виберіть сценарій без сонця."));
      if(coverage.missing_load_hours||coverage.missing_pv_hours||data.hours.some(h=>!["joint_counter_history","common_rollup_history","explicit_manual_assumption","explicit_hourly_override"].includes(h.load_source)||h.load_kwh==null||h.pv_kwh==null)||!["feasible_scenario","grid_support_required"].includes(data.state)){out.appendChild(createEmpty("План недоступний","Неповні дані або некоректний стан сценарію."));return;}
      const s=data.summary,stats=element("div","weather-stats");
      const state=data.state==="feasible_scenario"?"Сценарій енергетично можливий":"Потрібна підтримка мережі або інший сценарій";
      add(out,element("h3","",state),element("p","subtle","Не команда керування. Задані оператором DC-ліміти та AC/DC коефіцієнти враховано; фактичні ліміти BMS, внутрішньогодинні піки, фізична ємність та доступність мережі не підтверджені. Резерв не гарантовано."));
      for(const [label,value,unit] of [["Мінімальний SOC на початок",s.minimum_start_soc,"%"],["Цільовий SOC у межах ємності",s.target_soc,"%"],["Досяжний SOC",s.achievable_start_soc,"%"],["Потрібна енергія нічного заряду",s.grid_charge_required_kwh,"кВт·год"],["Можливий заряд із мережі",s.grid_charge_possible_kwh,"кВт·год"],["Непокрите споживання (потреба підтримки)",s.grid_support_kwh,"кВт·год"],["Мережа в межах заданих вікон",s.horizon_grid_import_kwh,"кВт·год"],["Заряд із мережі в горизонті",s.horizon_grid_charge_kwh,"кВт·год"],["Споживання сценарію",s.load_kwh,"кВт·год"],["Генерація сценарію · AC-еквівалент",s.pv_ac_equivalent_kwh,"кВт·год"],["Надлишок PV",s.excess_pv_kwh,"кВт·год"],["SOC наприкінці горизонту",s.end_soc,"%"]]){
        const tile=element("div","weather-stat");add(tile,element("small","",label),element("strong","",fmt(value)+" "+unit));stats.appendChild(tile);}
      add(out,stats,element("p","subtle","Перевірка заданих обмежень: ємність — "+(s.capacity_feasible?"достатня":"недостатня")+"; зарядне вікно — "+(s.window_feasible?"достатнє":"недостатнє")+"; ліміт розряду — "+(s.power_feasible?"достатній":"недостатній")+". Перша потреба підтримки мережі: "+(s.first_grid_support_at?time(s.first_grid_support_at):"—")+"."),element("p","subtle","Сонце: "+({zero:"нульовий сценарій",manual:"рівномірний ручний сценарій",hourly:"погодинний ручний сценарій",cached:"кешований прогноз"}[data.parameters.pv_mode]||"—")+(data.forecast_updated_at_utc?" · "+time(data.forecast_updated_at_utc):"")),solarExportButton(data,"night-plan"));
      const b=data.hours,first=Date.parse(b[0]?.start),last=Date.parse(b.at(-1)?.end);
      if(b.length){
        const lines=[["end_soc","SOC наприкінці години","#199d8d"],["start_soc","SOC на початок години","#4788e6"],["required_start_soc","Необхідний SOC на початок","#bf841a"]].map(([key,label,color],i)=>({key:"battery_soc",label,color,slot:i+1,dashed:i===1,points:b.map(h=>({observed_at_utc:key==="end_soc"?h.end:h.start,value_decimal:h[key]}))}));
        add(out,element("h3","","Розрахункова траєкторія SOC"),multiDeviceChart(lines,"%",first,last));
        const wrap=element("div","weather-table-scroll"),table=element("table",""),head=element("thead",""),tr=element("tr",""),rows=element("tbody","");
        for(const label of ["Година · Київ","Діб історії","Навантаження, кВт·год","PV AC-екв., кВт·год","SOC наприкінці, %","Мережа (сценарій), кВт·год","Непокрите, кВт·год"])tr.appendChild(element("th","",label));head.appendChild(tr);
        for(const h of b){const row=element("tr","");for(const v of [time(h.start)+" — "+time(h.end),String(h.history_samples)+(["joint_counter_history","common_rollup_history"].includes(h.load_source)?"":" · вручну"),fmt(h.scenario_load_kwh),fmt(h.pv_ac_equivalent_kwh),fmt(h.end_soc),fmt(h.grid_import_kwh),fmt(h.grid_support_kwh)])row.appendChild(element("td","",v));rows.appendChild(row);}
        add(table,head,rows);wrap.appendChild(table);out.appendChild(wrap);
      }
    }catch(_){if(current(cycle)&&token===rev&&box.open)out.replaceChildren(createEmpty("План недоступний","Перевірте параметри та повторіть запит."));}
    finally{if(token===rev)run.disabled=false;}
  };
}
function renderBatteryEstimate(box,values,passport,context){
  const model=window.RakursV7Model;if(!model?.batteryEstimate)return;
  const section=element("details","product-analytics product-battery-estimate");
  section.appendChild(element("summary","","Оцінка залишкового часу та ємності"));
  const body=element("div",""),form=element("div","settings-fields");
  const capacity=settingsField(form,"Ємність на шкалі SOC 0–100%, кВт·год","","number");
  const reserve=settingsField(form,"Мінімальний SOC, %","","number");
  Object.assign(capacity,{min:".01",max:"10000",step:".01"});
  Object.assign(reserve,{min:"0",max:"100",step:"1"});
  const out=element("div","product-phase-grid"),note=element("p","subtle");
  context.bind("capacity",capacity);context.bind("reserve",reserve);
  let liveValues=values;
  function update(){
    clear(out);
    const data=model.batteryEstimate(currentBatteryReport(liveValues),capacity.value,reserve.value,context.snap);
    const text={charge:"Триває заряд",idle:"Нульова сумарна потужність",missing_pair:"Немає свіжого парного пакета",discharge:"Вкажіть ємність і резерв"};
    const duration=data.hours==null?text[data.state]:data.hours>0&&data.hours<.01?"< 0,01 год":pretty(data.hours,2)+" год";
    for(const [label,value] of [["Доступна енергія DC",data.energyKwh==null?"—":pretty(data.energyKwh,2)+" кВт·год"],["За поточного розряду",duration],["SOH (звіт BMS)",data.soh==null?"—":number(data.soh)+"%"]]){
      const card=element("div","product-phase-card");add(card,element("small","",label),element("strong","",value));out.appendChild(card);}
    section.dataset.batch=data.batch||"";
    note.textContent=(data.soc==null?"SOC недоступний. ":"SOC Deye №1 "+pretty(data.soc,2)+"%. ")+
      (data.batch?"Сума потужностей двох Deye "+pretty(data.powerKw,3)+" кВт. Оцінка до резерву за сталого розряду. ":"Для оцінки часу потрібні обидва Deye. ")+
      "Енергія на стороні АКБ. Втрати перетворення в AC не враховано.";
  }
  batteryPassportInput(form,capacity,passport,"input");
  for(const input of [capacity,reserve])input.addEventListener("input",update);
  add(body,note,form,out);section.appendChild(body);box.appendChild(section);update();
  section.addEventListener("toggle",()=>{if(section.open)update();});
  return next=>{liveValues=next;update();};
}
function renderTechnicalSummary(groups,values,host=main,estimateHost=null,passport=null,site=null,context=null,archive=null){
  const type=groups[0],isBattery=type==="battery";
  let phaseValues=values;
  if(!["pv","grid","load","inverter","battery"].includes(type))return;
  const read=key=>{const r=phaseValues[key];return r&&r.value_decimal!=null&&r.value_decimal!==""&&typeof r.value_decimal!=="boolean"&&Number.isFinite(Number(r.value_decimal))?r:null;};
  const show=key=>{const r=read(key);return r?(formatEquipmentValue(r.value_decimal,r.unit))+" "+(r.unit||""):"—";};
  if(type==="pv"){
    const box=element("section","product-analytics product-mppt");box.appendChild(element("h2","","Сонячні трекери MPPT"));
    const cards=element("div","product-comparison-grid");
    for(let n=1;n<=2;n++){const card=element("article","product-phase-card");card.appendChild(element("h3","","MPPT "+n));for(const [key,label] of [["power","Потужність"],["voltage","Напруга"],["current","Струм"]]){const row=element("div","product-phase-row");add(row,element("span","",label),element("strong","",show("pv"+n+"_"+key)));card.appendChild(row);}cards.appendChild(card);}
    add(box,cards);host.appendChild(box);return;
  }
  if(!isBattery){
    const prefix=type==="inverter"?"output":type,box=element("section","product-analytics phase-summary");
    const phaseKey=(n,suffix)=>type==="load"&&suffix==="power"?"load_consumption_l"+n+"_power":prefix+"_l"+n+"_"+suffix;
    const sourceSlot=["grid","load"].includes(type)?1:state.selectedSlotNo;
    const heading=element("h2","","Три фази");heading.title="Локальні фазні вимірювання · Deye №"+sourceSlot;
    box.appendChild(heading);box.dataset.sourceSlot=String(sourceSlot);
    const phaseSubtitle="Локальні фазні вимірювання · Deye №"+sourceSlot,phaseSubtitleEl=element("p","subtle",phaseSubtitle);
    box.appendChild(phaseSubtitleEl);
    const grid=element("div","product-phase-grid"),phaseRows=new Map();
    for(let n=1;n<=3;n++){
      const card=element("article","product-phase-card");card.dataset.phase=String(n);card.appendChild(element("h3","","L"+n));
      const fields=[[prefix+"_l"+n+"_voltage","Напруга"],[phaseKey(n,"power"),type==="grid"?"Потужність Grid":type==="load"?"Потужність Load Consumption":"Потужність"],[type==="grid"?"ct"+n+"_current":prefix+"_l"+n+"_current",type==="grid"?"Струм внутрішнього CT":"Струм"]];
      if(type==="grid")fields.push(["ct"+n+"_power","Потужність внутрішнього CT"],["external_ct"+n+"_power","Потужність зовнішнього CT"]);
      for(const [key,label] of fields){
        const row=element("div","product-phase-row"),value=element("strong","","—");
        add(row,element("span","",label),value);phaseRows.set(key,{row,value});
        if(type==="grid"&&key.startsWith("ct"))row.appendChild(element("small","subtle","CT"));
        card.appendChild(row);
      }grid.appendChild(card);
    }box.appendChild(grid);
    const deviation=element("p","subtle"),phaseCharts=element("div","product-phase-charts"),diagnostics=element("div","subtle phase-diagnostics");
    // The current grid state stays visible; only the source reconciliation is collapsed.
    const liveHost=element("div","phase-live-state");
    const reconciliation=element("details","phase-reconciliation"),reconciliationTitle=element("summary","","Звірка джерел");
    add(reconciliation,reconciliationTitle,diagnostics);
    // p3_0211 is bound to load_power in the commissioned profile; values here are the local /latest records, not sharedLiveReports.
    const totalKey=type==="grid"?null:type==="load"?"load_power":"output_power";
    const phaseKeys=[1,2,3].map(n=>phaseKey(n,"power"));
    const evidenceLabel=p=>p.state==="incomplete"?"Підтверджені записи: "+p.count+"/"+p.expected:p.state==="unaligned"?"Різні часові мітки":p.state==="stale"?"Неактуальні записи":"Дані доступні";
    add(box,deviation,phaseCharts,liveHost,reconciliation);
    let phaseExpiry;
    function paintPhase(next,siteReport=null){
    phaseValues=next;
    for(const [key,{row,value}] of phaseRows){const r=read(key);value.textContent=show(key);row.title=r?.observed_at_utc?time(r.observed_at_utc)+" · "+storedQuality(r):"Немає запису";
      const previous=row.querySelector?.(".voltage-delta");if(previous)previous.remove();
      if(r&&/_voltage$/.test(key)&&["В","V"].includes(r.unit)){const dv=Number(r.value_decimal)-230;const d=element("small","subtle voltage-delta",(dv>=0?"+":"−")+pretty(Math.abs(dv),1)+" В від 230");d.title="Відхилення від номіналу 230 В; орієнтир 207–253 В";row.appendChild(d);}}
    deviation.hidden=true;deviation.textContent="";
    const voltages=phaseEvidence(next,[1,2,3].map(n=>prefix+"_l"+n+"_voltage"),"В");
    if(voltages.state==="available"){
      const vals=voltages.values,avg=vals.reduce((s,v)=>s+v,0)/3;
      if(avg>0){deviation.hidden=false;deviation.textContent="Максимальне відхилення фазної напруги від середньої: "+number(100*Math.max(...vals.map(v=>Math.abs(v-avg)))/avg)+"% · відхилення від 230 В: "+vals.map((v,i)=>"L"+(i+1)+" "+(v>=230?"+":"−")+pretty(Math.abs(v-230),1)+" В").join(", ")+" · орієнтир 207–253 В (230 В ±10 %); миттєве значення не є висновком про відповідність стандарту";}
    }
    phaseCharts.replaceChildren();
    for(const [suffix,label] of [["voltage","Напруга, В"],["power","Потужність, кВт"]]){
      const entries=[1,2,3].map(n=>({name:"L"+n,r:read(phaseKey(n,suffix))}));
      if(entries.some(x=>x.r))phaseCharts.appendChild(technicalBars(label,entries,["#3b82f6","#e6a23c","#22a879"]));
    }
    phaseCharts.hidden=!phaseCharts.childElementCount;
    phaseSubtitleEl.textContent=phaseSubtitle;
    diagnostics.replaceChildren();
    if(context){
      root.clearTimeout(phaseExpiry);
      const paired=root.RakursV7Model.siteDiagnostics(context.snap);
      diagnostics.dataset.batch=paired?.batch||"";
      const kw=v=>v==null?"—":pretty(v,3)+" кВт";
      const line=(key,text)=>{const row=element("p","",text);row.dataset.siteMetric=key;diagnostics.appendChild(row);};
      if(!paired)line("missing","Спільна оцінка недоступна. Потрібен свіжий пакет обох Deye.");
      else{
        const remaining=Date.parse(paired.at)+120001-Date.now();
        phaseExpiry=root.setTimeout(()=>{if(box.isConnected)paintPhase(next,siteReport);},Math.max(1,remaining));
        if(type==="load"){
          const o=paired.office;
          // The page KPI is the sum of both inverters, so the phase picture must show the same sum, not only Deye №1.
          if(o&&Array.isArray(o.phases)&&o.phases.length===3){
            phaseCharts.appendChild(technicalBars("Офіс · сума обох Deye, кВт",o.phases.map((v,i)=>({name:"L"+(i+1),r:Number.isFinite(v)?{value_decimal:v,unit:"кВт"}:null})),["#3b82f6","#e6a23c","#22a879"]));
            phaseCharts.hidden=false;
            phaseSubtitleEl.textContent=phaseSubtitle+" · сума обох Deye — на графіку «Офіс» нижче";
          }
          line("office",o?"Офіс · оцінка за двома Deye · "+o.phases.map((v,i)=>"L"+(i+1)+" "+kw(v)).join(" · ")+
            " · звіт "+kw(o.total)+" · сума фаз мінус звіт "+kw(o.residual):"Офіс · бракує фазних показів спільного пакета.");
        }else{
          line("grid","Мережа · сума гілок "+kw(paired.gridKw)+" · зовнішні CT №1 "+kw(paired.ctKw)+" · Генератор · Deye №1 "+kw(paired.genKw));
          line("balance","Різниця надходжень і витрат з генератором · за гілками "+kw(paired.nativeResidual)+
            " · за зовнішніми CT №1 "+kw(paired.ctResidual)+". Це дві окремі оцінки. Фізичні втрати не підтверджено.");
        }
      }
    }
    const matrix=sitePhaseMatrix(siteReport,type);
    // Local Load remains independent of the paired snapshot. Equal source
    // timestamps prove temporal alignment, not a shared physical frame ID.
    const residual=type==="grid"?matrix.find(r=>r.slot===sourceSlot&&r.name==="grid"):phaseResidual(next,phaseKeys,totalKey);
    diagnostics.dataset.phaseResidualState=residual.state;
    diagnostics.appendChild(element("p","",(type==="load"?"Локальний контроль ΣL1–L3 за однаковою міткою (не доказ спільного кадру): ":"Локальний контроль ΣL1–L3: ")+(residual.state==="available"?"сума "+number(residual.sum)+" кВт · звіт "+number(residual.total)+" кВт · різниця "+number(residual.residual)+" кВт · "+time(residual.at):evidenceLabel(residual))));
    if(type==="load"||type==="grid"){
      const labels={load_consumption:"Load Consumption",output:"Output",ups:"UPS",grid:"Grid",
        internal_ct:"Внутрішні CT",external_ct:"Зовнішні CT"};
      for(const r of matrix){
        // MASTER canonical Load is separate from the independent local report.
        // MASTER UPS and grid/CT groups are already shown below.
        if(r.slot===1&&(type==="load"?r.name==="ups":true))continue;
        const row=element("p","","Deye №"+r.slot+" · "+labels[r.name]+" · "+
          (r.state==="available"?"Σ "+pretty(r.sum,3)+" кВт · звіт "+pretty(r.total,3)+" кВт · сума фаз мінус звіт "+pretty(r.residual,3)+" кВт · "+time(r.at):evidenceLabel(r)));
        row.dataset.phaseBranch=String(r.slot);row.dataset.phaseGroup=r.name;row.dataset.phaseState=r.state;
        if(r.state==="available"){row.dataset.phaseSum=String(r.sum);row.dataset.phaseTotal=String(r.total);row.dataset.phaseResidual=String(r.residual);row.dataset.phaseAt=r.at;}
        diagnostics.appendChild(row);
      }
      if(type==="load")diagnostics.appendChild(element("p","subtle","Output, UPS та Load Consumption — окремі межі звіту; їх не додаємо одна до одної."));
    }
    if(type==="load"){
      const p=phaseEvidence(next,phaseKeys,"кВт"),deviation=p.state==="available"?phaseMagnitudeDeviation(p.values):null;
      diagnostics.appendChild(element("p","","Нерівномірність модулів фазної потужності Load Consumption: "+(deviation!==null?number(deviation)+"% · "+time(p.at):p.state==="available"?"не визначається при нульовому навантаженні":evidenceLabel(p))));
      const ups=sitePhaseEvidence(siteReport,sourceSlot,"ups");
      diagnostics.appendChild(element("p","","UPS — окремий звіт, не додається до Load Consumption: "+(ups.state==="available"?"Σ "+number(ups.sum)+" кВт · звіт "+number(ups.total)+" кВт · різниця "+number(ups.residual)+" кВт · "+time(ups.at):evidenceLabel(ups))));
      diagnostics.appendChild(element("p","","Окремий струм Load Consumption не підтверджений; струм виходу та CT не підставляються."));
    }
    if(type==="grid"){
      const internal=sitePhaseEvidence(siteReport,sourceSlot,"internal_ct"),external=sitePhaseEvidence(siteReport,sourceSlot,"external_ct");
      for(const [label,p] of [["Внутрішні CT",internal],["Зовнішні CT · Deye №1",external]])diagnostics.appendChild(element("p","",label+": "+(p.state==="available"?"Σ "+number(p.sum)+" кВт · звіт "+number(p.total)+" кВт · різниця "+number(p.residual)+" кВт · "+time(p.at):evidenceLabel(p))));
      for(const [label,key] of [["Струм внутрішніх CT","internal_ct_current"],["Струм зовнішніх CT · Deye №1","external_ct_current"]]){
        const p=siteCurrentEvidence(siteReport,sourceSlot,key);
        diagnostics.appendChild(element("p","",label+": "+(p.state==="available"?p.values.map((v,i)=>"L"+(i+1)+" "+number(v)+" А").join(" · ")+" · "+time(p.at):evidenceLabel(p))));
      }
      const master=siteReport?.state==="available"?siteReport.devices?.find(d=>d.slot===sourceSlot):null;
      const obs=liveGridWindow(context?.snap?master?.grid_observation:null,Date.now());
      const indicator=element("p","grid-live-window");
      const unknown=()=>{indicator.dataset.state="unknown";indicator.textContent="Поточна мережа · Deye №1 · немає актуального узгодженого кадру напруги й частоти.";};
      if(!obs)unknown();
      else{
        indicator.dataset.state=obs.state;
        indicator.textContent="Поточна мережа · Deye №1 · "+gridWindowLabels[obs.state]+" · "+
          obs.volts.map(v=>pretty(Number(v),1)).join(" / ")+" В · "+pretty(Number(obs.hz),2)+" Гц · "+time(obs.at)+" · кадр "+obs.frame_id;
        root.setTimeout(()=>{if(indicator.isConnected)unknown();},Math.max(1,120001+Date.parse(obs.at)-Date.now()));
      }
      liveHost.replaceChildren(indicator,element("p","subtle","Оцінка за напругою та частотою на клемах. Нуль активної потужності сам по собі не підтверджує відключення."));
      const signed=master?.groups?.external_ct;
      if(external.state==="available"&&signed?.phase_positive_w!=null&&signed.phase_negative_magnitude_w!=null)diagnostics.appendChild(element("p","","Зовнішні CT · додатна складова "+pretty(Number(signed.phase_positive_w)/1000,3)+" кВт · модуль від’ємної "+pretty(Number(signed.phase_negative_magnitude_w)/1000,3)+" кВт; фізичний знак не підтверджено."));
      const mixed=external.state==="available"&&external.values.some(v=>v>0)&&external.values.some(v=>v<0);
      diagnostics.dataset.externalCtState=external.state;
      diagnostics.dataset.externalCtMixedSigns=String(mixed);
      if(mixed)diagnostics.appendChild(element("p","","Зовнішні CT: різні знаки фаз. Це не доводить неправильне чергування фаз чи напрямок трансформаторів струму."));
      diagnostics.appendChild(element("p","","Zero Export To CT: знаки та фізичний напрямок не підтверджені; виконання режиму не визначається за одним знімком. Знак вимірювань не змінюється."));
    }
    }
    paintPhase(values,site);host.appendChild(box);return {keys:[...phaseRows.keys(),...(totalKey?[totalKey]:[])],paint:paintPhase};
  }
  const box=element("section","product-analytics bms-summary");
  add(box,element("h2","","Діагностика BMS"),element("p","subtle","CAN BMS підключено лише до Deye №1. Актуальні звіти до 120 с; SOC і температура інвертора наведені окремо від BMS. Звіти BMS не підтверджують стан кожного модуля. Старі записи наведено окремо."));
  const overview=element("div","product-phase-grid"),cards=new Map();
  for(const [key,label] of [["battery_soc","SOC"],["battery_soh","SOH"],["battery_temperature","Температура АКБ"],["battery_voltage","Напруга АКБ"],["bms_soc","SOC BMS"],["bms_temperature","Температура BMS"],["bms_voltage","Напруга BMS"],["bms_charge_voltage","Напруга заряджання BMS"],["bms_charge_current","Ліміт заряджання BMS"],["bms_discharge_current","Ліміт розряджання BMS"],["bms_current","Струм BMS · останній звіт"],["bms_max_charge_current","Ліміт BMS · макс. заряджання"],["bms_max_discharge_current","Ліміт BMS · макс. розряджання"]]){
    const card=element("div","product-phase-card");cards.set(key,{card,label});overview.appendChild(card);
  }
  const limitsNote=element("p","subtle"),comparison=element("div","bms-comparison");
  function paintCurrent(next){
    const live=currentBatteryReport(next);
    for(const [key,{card,label}] of cards){
    const value=live[key];card.replaceChildren();
    add(card,element("small","",label),element("strong","",value?number(value.value_decimal)+" "+value.unit:"—"),
      element("small","subtle",value?time(value.observed_at_utc):"Немає актуального звіту"));
    if((key==="battery_soc"||key==="battery_soh"||key==="bms_soc")&&value&&value.unit==="%"&&Number(value.value_decimal)>=0&&Number(value.value_decimal)<=100){
      const gauge=element("div","product-bms-gauge"),fill=element("span","");
      gauge.setAttribute("role","meter");gauge.setAttribute("aria-label",label);gauge.setAttribute("aria-valuemin","0");gauge.setAttribute("aria-valuemax","100");gauge.setAttribute("aria-valuenow",String(Number(value.value_decimal)));
      fill.style.width=Number(value.value_decimal)+"%";gauge.appendChild(fill);card.appendChild(gauge);
    }
    }
    comparison.replaceChildren(element("h3","","Порівняння звітів інвертора та BMS"));
    for(const r of bmsComparison(next)){
      const label=({soc:"SOC",voltage:"Напруга",temperature:"Температура"})[r.key];
      const fmt=v=>v==null?"—":pretty(Number(v),3)+" "+r.unit;
      const row=element("div","product-phase-row");row.dataset.comparison=r.key;row.dataset.state=r.state;
      add(row,element("span","",label+" · Deye №1 "+fmt(r.inverter)+" · BMS "+fmt(r.bms)),element("strong","",r.state==="aligned"?"Δ BMS − Deye: "+fmt(r.delta)+(r.dt_seconds>0?" · Δt "+pretty(r.dt_seconds,1)+" с":""):r.state==="different_time"?"Різні часові мітки · Δt "+pretty(r.dt_seconds,1)+" с":"Немає актуальної пари"));
      if(r.inverter_at||r.bms_at)row.appendChild(element("small","subtle","Deye: "+(r.inverter_at?time(r.inverter_at):"—")+" · BMS: "+(r.bms_at?time(r.bms_at):"—")));
      comparison.appendChild(row);
    }
    comparison.appendChild(element("p","subtle","Різниця лише для однакової мітки з придатними звітами. Це не калібрування і не діагноз. Напруга заряджання BMS — окремий звіт, не виміряна напруга клем."));
  }
  function paintLimits(){
    const b=root.RakursV7Model.batteryEvidence(context.snap);
    const fmt=(x,unit)=>x==null?"—":pretty(x,3)+" "+unit;
    limitsNote.textContent="BMS · оцінка U × I з одного кадру MASTER. Заряд "+fmt(b.charge,"кВт")+" · розряд "+fmt(b.discharge,"кВт")+
      ". Сума струмів Deye "+fmt(b.current,"А")+" · звіт BMS "+fmt(b.bmsCurrent,"А")+
      (b.residuals?". Різниця P − U × I для №1 і №2 "+b.residuals.map(x=>fmt(x,"Вт")).join(" та "):"")+
      ". Напрям струму BMS потребує підтвердження. Оцінки не застосовуються до керування.";
  }
  paintCurrent(values);paintLimits();add(box,overview,limitsNote,comparison);
  const modules=element("div","product-bms-modules");
  modules.dataset.state=!archive?"unavailable":archive.groups.length?"available":archive.observed?"excluded":"empty";
  const rejected=archive?archive.observed-Object.keys(archive.values).length:0;
  if(archive&&Number.isInteger(archive.catalog_count)&&Number.isInteger(archive.without_sample)){
    const inv=element("p","subtle bms-catalog-inventory","Параметри груп BMS у MySQL: "+archive.catalog_count+" · з останнім записом: "+archive.observed+" · придатні: "+Object.keys(archive.values).length+" · без запису: "+archive.without_sample+" · виключені: "+rejected+". Кількість фізичних модулів онлайн невідома.");
    inv.dataset.catalog=String(archive.catalog_count);inv.dataset.observed=String(archive.observed);inv.dataset.valid=String(Object.keys(archive.values).length);modules.appendChild(inv);
  }
  if(rejected)modules.appendChild(element("p","subtle","Виключено останніх записів після перевірки якості, часу, одиниць і значень: "+rejected+"."));
  for(let n=1;n<=20;n++){
    const prefix="bms_"+n+"_",fields=["voltage","current","temperature","soh","cycles","capacity","min_cell_voltage","max_cell_voltage","alarm","fault"];
    if(!fields.some(k=>read(prefix+k))&&!Object.keys(values).some(k=>k.startsWith(prefix+"cell_")&&read(k)))continue;
    const card=element("details","product-bms-module"),min=read(prefix+"min_cell_voltage"),max=read(prefix+"max_cell_voltage");
    card.dataset.group=String(n);
    add(card,element("summary","","Група BMS "+n+" · "+show(prefix+"voltage")+" · "+show(prefix+"temperature")),
      element("p","subtle","Архів Deye №1. Фізичну відповідність групи окремій АКБ не встановлено."));
    const lo=cellMillivolts(min),hi=cellMillivolts(max);
    if(lo!==null&&hi!==null&&min.observed_at_utc===max.observed_at_utc&&hi>=lo)
      add(card,element("strong","product-bms-delta","Δ комірок: "+number(hi-lo)+" мВ"));
    for(const [key,label] of [["voltage","Напруга"],["temperature","Температура"],["current","Струм"],["capacity","Ємність"],["soh","SOH"],["cycles","Цикли"],["min_cell_voltage","Мін. комірка"],["max_cell_voltage","Макс. комірка"],["alarm","Код попередження"],["fault","Код помилки"]]){
      const row=element("div","product-phase-row"),record=read(prefix+key);
      row.dataset.metric=key;
      add(row,element("span","",label),element("strong","",show(prefix+key)));
      if(record)row.appendChild(element("small","subtle",(record.observed_at_utc?time(record.observed_at_utc):"Час відсутній")+" · "+storedQuality(record)));
      card.appendChild(row);
    }
    const cells=Object.keys(values).filter(k=>new RegExp("^"+prefix+"cell_[1-9][0-9]?_voltage$").test(k)).map(k=>({name:k.slice(prefix.length+5,-8),r:read(k)})).filter(x=>x.r).sort((a,b)=>Number(a.name)-Number(b.name));
    if(cells.length){
      const latest=cells.map(x=>x.r.observed_at_utc).sort((a,b)=>stampOrder(a).localeCompare(stampOrder(b))).at(-1);
      const aligned=cells.filter(x=>x.r.observed_at_utc===latest&&cellMillivolts(x.r)!==null)
        .map(x=>({name:x.name,r:{unit:"мВ",value_decimal:cellMillivolts(x.r)}}));
      if(aligned.length)card.appendChild(technicalBars("Напруги комірок · "+time(latest),aligned));
      if(aligned.length!==cells.length)card.appendChild(element("p","subtle","Різночасові записи комірок не об’єднуються."));
    }
    modules.appendChild(card);
  }
  const count=modules.querySelectorAll(".product-bms-module").length;
  if(!count)modules.appendChild(element("p","subtle",!archive?"Немає підтвердженого джерела даних груп BMS.":
    archive.observed?"Немає придатних записів груп BMS.":"У MySQL немає записів груп BMS для Deye №1."));
  const inventory=passport?.state==="configured"?passport.profile:null;
  if(inventory&&Number.isInteger(inventory.module_count)&&inventory.module_count>0){
    add(box,element("p","subtle","За фото: "+inventory.module_count+" модулів "+inventory.manufacturer+" "+inventory.model+". Групи каталогу не прив’язані до окремих АКБ."));
  }
  const moduleList=element("details","product-bms-records");
  moduleList.appendChild(element("summary","","Архівні записи груп BMS · "+(archive?count:"недоступні")));
  moduleList.appendChild(modules);box.appendChild(moduleList);
  const temperatures=Array.from({length:20},(_,i)=>({name:"BMS "+(i+1),r:read("bms_"+(i+1)+"_temperature")})).filter(x=>x.r);
  if(temperatures.length){
    const grid=element("div","bms-temperature-grid");
    for(const {name,r} of temperatures){
      const cell=element("div","bms-temperature-cell");
      add(cell,element("small","",name),element("strong","",show("bms_"+name.split(" ")[1]+"_temperature")),element("small","subtle",r.observed_at_utc?time(r.observed_at_utc):"Час відсутній"));
      grid.appendChild(cell);
    }
    add(moduleList,element("h3","","Температури груп BMS"),element("p","subtle","Архівні значення · час кожного запису наведено окремо. Колір не є діагнозом перегріву."),grid);
  }
  const refreshEstimate=renderBatteryEstimate(estimateHost||box,values,passport,context);
  host.appendChild(box);
  let expiry;
  function paint(next){
    root.clearTimeout(expiry);
    paintCurrent(next);paintLimits();refreshEstimate?.(next);
    const now=Date.now();
    const deadlines=[context.snap?.paired_snapshot?.first_at,...Object.values(next).map(r=>r?.observed_at_utc)]
      .map(stamp=>Date.parse(stamp)+120001).filter(at=>at>now&&at<=now+120001);
    if(deadlines.length)expiry=root.setTimeout(()=>{if(box.isConnected)paint(next);},Math.min(...deadlines)-now);
  }
  paint(values);
  return {keys:[...cards.keys()],paint};
}
function renderEquipmentHistory(groups,items,known,cycle,sharedDevice,host=main,anchor=null,installedMppt=null){
  const localSlot=Number(state.selectedSlotNo);
  const preferred={pv:["pv_power","pv1_power","pv2_power","pv1_voltage","pv2_voltage","pv1_current","pv2_current"],battery:["battery_soc","battery_soh","battery_power","battery_voltage","battery_temperature","bms_soc","bms_voltage","bms_temperature","bms_current","bms_charge_voltage","bms_charge_current","bms_discharge_current","bms_max_charge_current","bms_max_discharge_current"],grid:["grid_power","grid_frequency","grid_l1_voltage","grid_l2_voltage","grid_l3_voltage","grid_l1_power","grid_l2_power","grid_l3_power","ct1_power","ct2_power","ct3_power","external_ct1_power","external_ct2_power","external_ct3_power","ct1_current","ct2_current","ct3_current"],load:["load_power","load_consumption_l1_power","load_consumption_l2_power","load_consumption_l3_power","load_l1_voltage","load_l2_voltage","load_l3_voltage"],inverter:["inverter_temperature","output_power","output_l1_voltage","output_l2_voltage","output_l3_voltage","output_frequency","output_l1_power","output_l2_power","output_l3_power","output_l1_current","output_l2_current","output_l3_current","generator_total_hours","generator_day_hours"],generator:["generator_total_hours","generator_day_hours"]};
  const eligible=item=>{if(!item||!known.has(item.key)||item.key.startsWith("generator_")||CURRENT_GRID_REPORTS.has(item.key)||/^bms_\d+_/.test(item.key))return false;const tracker=/^pv([12])_(power|voltage|current)$/.exec(item.key);return !tracker||!installedMppt||installedMppt.has(localSlot+"-"+tracker[1]);};
  const options=(preferred[groups[0]]||[]).map(key=>items.find(i=>i.key===key)).filter(eligible);
  for(const item of items)if(eligible(item)&&String(item.unit||"").trim()&&!options.some(o=>o.key===item.key))options.push(item);
  if(!options.length)return;
  const panel=element("details","product-analytics product-equipment-history");
  panel.appendChild(element("summary","","Динаміка параметрів"));
  const localHistory=key=>!!sharedDevice&&["grid","load"].includes(groups[0])&&equipmentSourcePolicy(key,true)==="reference_local";
  const historyLabel=i=>i.label+(localHistory(i.key)?" · Deye №1":"");
  const localDevice=sharedDevice||(["inverter","pv"].includes(groups[0])?state.selectedDeviceKey||document.getElementById("device-select")?.value||null:null);
  const select=element("select","");select.setAttribute("aria-label","Показник обладнання");
  for(const i of options){const opt=element("option","",historyLabel(i));opt.value=i.key;select.appendChild(opt);}select.value=options[0].key;
  const period=element("select","");period.setAttribute("aria-label","Період обладнання");
  for(const [v,label] of [[24,"Останні 24 години"],[72,"Останні 3 доби"],[168,"Останні 7 діб"]]){
    const opt=element("option","",label);opt.value=String(v);period.appendChild(opt);
  }
  const custom=element("option","","Спільний інтервал");custom.value="custom";period.appendChild(custom);
  const activeRange=()=>ranges.analysis||ranges.overview;
  const inherited=activeRange();
  custom.disabled=!inherited;
  // A rolling local graph must not silently inherit an old overview date.
  // The shared/pinned interval is still available explicitly, including for both common nodes.
  period.value=inherited&&!["inverter","pv"].includes(groups[0])?"custom":"24";
  const controls=element("div","product-analytics-controls equipment-history-controls"),body=element("div","equipment-history-body");
  const reload=element("button","rv7-range","Оновити графік");reload.type="button";
  const info=element("p","subtle equipment-history-source");info.setAttribute("aria-live","polite");
  add(controls,select,period,reload);add(panel,controls,info,body);host.appendChild(panel);
  let revision=0,lastRequest=null;
  function empty(title,note,latest=false){
    body.replaceChildren(createEmpty(title,note));
    if(latest){const button=element("button","rv7-range","Останні 24 години");button.type="button";
      button.onclick=()=>{period.value="24";refresh();};body.appendChild(button);}
  }
  async function refresh(){
    if(!panel.open||!current(cycle))return;
    const token=++revision,key=select.value,metric=options.find(x=>x.key===key);
    const common=["battery_power","grid_power","load_power"].includes(key)&&["battery","grid","load"].includes(groups[0]);
    const shared=period.value==="custom",active=shared?activeRange():null;
    const hours=Number(period.value),range=active||(common&&Number.isFinite(anchor)?{start:anchor-hours*3600000,end:anchor}:null);
    const source=common?"Спільний вузол · обидва Deye":localDevice?"Deye №"+(sharedDevice?1:localSlot):"Обладнання";
    panel.dataset.historyState="loading";panel.dataset.historyPoints="0";panel.dataset.historyKey=key;panel.dataset.historyMode=shared?"shared":"latest";
    info.textContent=source+" · "+(shared?"Спільний інтервал":"Останні записи архіву");
    body.replaceChildren(element("p","subtle","Читання історії…"));reload.disabled=true;
    const stillCurrent=()=>current(cycle)&&token===revision&&panel.open&&panel.isConnected;
    try{
      if(shared&&!active)throw Error("Shared range unavailable");
      let r;
      if(common){
        if(!range)throw Error("Common archive time unavailable");
        r=root.RakursV7Model.commonHistoryRows(await readSystemHistory(range,()=>!stillCurrent()),key);
      }else{
        const path=(active?"/history/range?key="+encodeURIComponent(key)+"&"+rangeQuery(active):
          "/history?key="+encodeURIComponent(key)+"&hours="+hours+"&anchor=latest")+
          "&resolution=auto"+(localDevice?"&device="+encodeURIComponent(localDevice):"");
        r=await api(path);
        if(r.device_key&&localDevice&&r.device_key!==localDevice)throw Error("History source mismatch");
      }
      if(!stillCurrent())return;
      const received=Date.parse(r.start),receivedEnd=Date.parse(r.end);
      const window=range||(Number.isFinite(received)&&Number.isFinite(receivedEnd)&&receivedEnd>received?{start:received,end:receivedEnd}:null);
      const resolution=r.resolution||"unknown",stats=equipmentHistorySummary(r.points,resolution,window);
      const unit=common?"кВт":r.signal?.unit||metric?.unit||"";
      const label=metric?historyLabel(metric):key;
      const details=window?" · "+time(new Date(window.start).toISOString())+" — "+time(new Date(window.end).toISOString()):"";
      info.textContent=source+details+" · "+(resolution==="extrema"?"Фактичні межі / піки":resolution==="common_bucket_mean"?"Інтервальні оцінки":resolution==="raw"?"Первинні записи":"Архівні записи")+" · Точок: "+stats.count;
      panel.dataset.historyState=stats.count?"available":"empty";
      panel.dataset.historyPoints=String(stats.count);panel.dataset.historyResolution=resolution;
      if(!stats.count){empty("За цей період немає придатних записів","Перевірте джерело, дату або виберіть інший період. Нульові вимірювання не є пропусками.",shared);return;}
      const summary=element("div","equipment-history-stats");
      const fmt=v=>v===null?"—":formatEquipmentValue(v,unit)+(unit?" "+unit:"");
      const descriptors=[["Мінімум",stats.min],["Максимум",stats.max]];
      if(stats.mean!==null)descriptors.push(["Середнє за записами",stats.mean]);
      for(const [name,v] of descriptors){const tile=element("div","product-phase-card");add(tile,element("small","",name),element("strong","",fmt(v)));summary.appendChild(tile);}
      // A single timestamp also receives a visible point. Nulls remain gaps.
      const domain={key,label,...(window||{}),...(common?{maxGap:300000}:r.history_source==="verified_modbus_fields"&&resolution==="raw"?{maxGap:120000}:{})};
      body.replaceChildren(summary,interactiveChart(stats.points,unit,domain));
      if(r.history_source==="verified_modbus_fields")body.appendChild(element("p","subtle","Архів підтверджених звітів Modbus · чинна ревізія декодера"+(key==="bms_current"?" · напрямок струму не підтверджено":"")+"."));
    }catch(_error){
      if(stillCurrent()){panel.dataset.historyState="error";panel.dataset.historyPoints="0";empty("Історія недоступна","Повторіть запит або змініть часовий інтервал.",shared);}
    }finally{if(token===revision)reload.disabled=false;}
  }
  panel.addEventListener("toggle",()=>{if(panel.open){if(!lastRequest)refresh();lastRequest=null;}else{revision++;reload.disabled=false;lastRequest=null;}});
  select.addEventListener("change",refresh);period.addEventListener("change",refresh);reload.onclick=refresh;
  if(groups[0]==="inverter")panel.open=true;
  return {panel,can:key=>options.some(o=>o.key===key),show:key=>{
    if(!options.some(o=>o.key===key))return;
    select.value=key;if(!panel.open){lastRequest=true;panel.open=true;}refresh();
    panel.scrollIntoView({block:"start",behavior:"auto"});select.focus({preventScroll:true});
  }};
}
function renderInverterLossesPanel(host,initialData,slot){
  if(![1,2].includes(slot))return null;
  const box=element("section","product-analytics inverter-losses-summary");
  box.hidden=true;box.dataset.slot=String(slot);
  host.appendChild(box);
  function paint(diagData){
    const L=diagData?.derived_losses;
    if(!L||![L.p3_0195,L.p3_0142,L.p3_0143].some(x=>x?.state==="available")){box.hidden=true;return;}
    const grid=element("div","weather-stats");
    const addCard=(key,label,val,note)=>{
      const card=element("div","weather-stat");card.dataset.lossKey=key;
      add(card,element("small","",label),element("strong","",val),element("small","subtle",note));
      grid.appendChild(card);
    };
    addCard("p3_0195","Розрахункові втрати · p3_0195",
      L.p3_0195?.state==="available"?pretty(Number(L.p3_0195.value),1)+" Вт":"—",
      L.p3_0195?.state==="available"?"Розрахунок: АКБ + PV − вихід інвертора"+(L.p3_0195.observed_at_utc?" · "+time(L.p3_0195.observed_at_utc):""):"Немає запису");
    addCard("p3_0142","Добові втрати · p3_0142",
      L.p3_0142?.state==="available"?pretty(Number(L.p3_0142.value),2)+" кВт·год":"—",
      L.p3_0142?.state==="available"?(L.p3_0142.source==="total_counter_delta_from_midnight"?"Приріст балансу загальних лічильників від 00:00":"Декодер (баланс доби 514–536)")+(L.p3_0142.observed_at_utc?" · "+time(L.p3_0142.observed_at_utc):""):"Немає запису");
    if(L.p3_0143?.state==="available"){
      const pct=L.p3_0143.loss_pct_with_generator!=null?" ("+pretty(Number(L.p3_0143.loss_pct_with_generator),2)+"%)":"";
      const noGen=Number(L.p3_0143.generator_kwh)>0?" · без ген.: "+pretty(Number(L.p3_0143.without_generator_kwh),2)+" кВт·год":"";
      addCard("p3_0143","Сумарні втрати · p3_0143 (розрахунок)",
        pretty(Number(L.p3_0143.with_generator_kwh),2)+" кВт·год"+pct,
        "З 7 лічильників; використовувати прирости"+noGen);
    }else{
      addCard("p3_0143","Сумарні втрати · p3_0143","—","Неповний набір лічильників");
    }
    box.replaceChildren(element("h2","","Втрати інвертора · Deye №"+slot),grid,
      element("p","subtle","p3_0195 — розрахункові втрати (АКБ + PV − вихід інвертора), не окремий вимір; добові втрати — приріст (PV + імпорт + розряд + генератор) − (навантаження + експорт + заряд) загальних лічильників від 00:00, бо добові регістри Deye №2 скидаються; p3_0143 обчислено на рівні читання (нуль старту й генератор не підтверджені)."));
    box.hidden=false;
  }
  paint(initialData);
  return paint;
}
function renderBatteryCyclesSummary(host,_devices,passport){
  const p=passport?.state==="configured"?passport.profile:null;
  const dc=passport?.derived_cycles?.method==="battery_passport_cycles_v1"?passport.derived_cycles:null;
  const nom=p&&Number.isFinite(Number(p.nominal_kwh))&&Number(p.nominal_kwh)>0?Number(p.nominal_kwh):null;
  if(!nom||!dc)return;
  const s1=dc.slots?.["1"],s2=dc.slots?.["2"];
  const d1Today=s1?.p3_0130?.state==="available"?s1.p3_0130:null;
  const d2Today=s2?.p3_0130?.state==="available"?s2.p3_0130:null;
  const d1Tot=s1?.p3_0131?.state==="available"?s1.p3_0131:null;
  const d2Tot=s2?.p3_0131?.state==="available"?s2.p3_0131:null;
  if(!d1Today&&!d2Today&&!d1Tot&&!d2Tot)return;
  const box=element("section","product-analytics battery-cycles-summary");
  const grid=element("div","weather-stats");
  const addCard=(key,label,val,note)=>{
    const card=element("div","weather-stat");card.dataset.cycleKey=key;
    add(card,element("small","",label),element("strong","",val),element("small","subtle",note));
    grid.appendChild(card);
  };
  addCard("p3_0158","Паспортна база · p3_0158",pretty(nom,2)+" кВт·год",
    (p.module_count||"")+" × "+(p.model||"АКБ")+" ("+pretty(Number(p.nominal_voltage_v),1)+" В × "+pretty(Number(p.nominal_ah_if_parallel),0)+" А·год · 90% DoD: "+pretty(Number(p.nominal_window_kwh_at_recommended_dod),2)+" кВт·год)");
  if(dc.shared_today?.state==="available"){
    const st=dc.shared_today;
    addCard("shared_today","Добові цикли банку · D1 + D2",pretty(Number(st.cycles),3)+" циклів",
      "Заряд від 00:00 (приріст загальних лічильників): "+pretty(Number(st.charge_kwh),2)+" кВт·год (D1 "+pretty(Number(st.d1_charge_kwh),2)+" + D2 "+pretty(Number(st.d2_charge_kwh),2)+") ÷ "+pretty(nom,2));
  }else if(d1Today||d2Today){
    const only=d1Today||d2Today,slot=d1Today?1:2;
    addCard("p3_0130","Добові цикли · Deye №"+slot,pretty(Number(only.cycles),3)+" циклів",
      "Заряд від 00:00 "+pretty(Number(only.charge_kwh),2)+" ÷ "+pretty(nom,2)+" кВт·год (частка одного Deye)");
  }
  if(d1Tot){
    addCard("p3_0131_d1","Накопич. цикли · Deye №1",pretty(Number(d1Tot.cycles),2)+" циклів",
      "Заряд "+pretty(Number(d1Tot.charge_kwh),1)+" ÷ "+pretty(nom,2)+" кВт·год (окремо від D2)");
  }
  if(d2Tot){
    addCard("p3_0131_d2","Накопич. цикли · Deye №2",pretty(Number(d2Tot.cycles),2)+" циклів",
      "Заряд "+pretty(Number(d2Tot.charge_kwh),1)+" ÷ "+pretty(nom,2)+" кВт·год (інша дата введення)");
  }
  add(box,element("h2","","Цикли АКБ · орієнтир за паспортом (p3_0130–p3_0131)"),grid,
    element("p","subtle","Розрахунок за паспортною базою "+pretty(nom,2)+" кВт·год (фактична ємність не вимірюється). Добові заряди двох Deye підсумовуються для спільного банку; накопичувальні цикли D1 і D2 подано окремо через різні дати введення."));
  host.appendChild(box);
}

function renderGeneratorOverview(host,values){
  const box=element("section","product-analytics inverter-generator-overview"),grid=element("div","inverter-generator-grid");
  add(box,element("h2","","Генератор"),grid);host.appendChild(box);
  const specs=[["generator_power","Поточна потужність","Deye №1"],["generator_energy_today","Енергія за добу","Сума обох Deye"],
    ["generator_energy_total","Накопичена енергія","Сума обох Deye"],["generator_total_hours","Загальне напрацювання","Сума обох Deye"]];
  const tiles=specs.map(([key,label,source])=>{
    const tile=element("div","product-phase-card");tile.dataset.generatorKey=key;
    const value=element("strong","","—"),note=element("small","subtle","");
    add(tile,element("small","",label),value,element("small","subtle",source),note);grid.appendChild(tile);return {key,tile,value,note};
  });
  function paint(next){
    for(const {key,tile,value,note} of tiles){
      const r=next?.[key],freshness=equipmentFreshness(r);tile.dataset.freshness=freshness;
      value.textContent=r&&r.value_decimal!=null?formatEquipmentValue(r.value_decimal,r.unit)+" "+r.unit:"—";
      note.textContent=r?storedQuality(r)+(freshness==="stale"?" · Неактуальний запис":""):"Немає підтвердженого запису";
    }
  }
  paint(values);return paint;
}
function renderGeneratorHistory(cycle,host){
  const metrics=[["generator_power","Загальна потужність"],["generator_l1_power","Потужність L1"],["generator_l2_power","Потужність L2"],["generator_l3_power","Потужність L3"],["generator_l1_voltage","Напруга L1"],["generator_l2_voltage","Напруга L2"],["generator_l3_voltage","Напруга L3"],["generator_energy_today","Енергія за добу"],["generator_energy_total","Накопичена енергія"],["generator_status","Біт стану генератора"],["generator_total_hours","Лічильник загального напрацювання"],["generator_day_hours","Лічильник добового напрацювання"]];
  const panel=element("details","product-analytics equipment-generator-history"),controls=element("div","product-analytics-controls"),body=element("div","");
  panel.dataset.genHistory="true";
  const select=element("select",""),period=element("select","");
  select.setAttribute("aria-label","Показник генератора");period.setAttribute("aria-label","Період генератора");
  for(const [key,label] of metrics){const opt=element("option","",label);opt.value=key;select.appendChild(opt);}
  for(const [key,label] of [["1","1 година"],["6","6 годин"],["24","24 години"],["25","25 годин"],["shared","Спільний інтервал"]]){const opt=element("option","",label);opt.value=key;period.appendChild(opt);}
  const activeRange=ranges.analysis||ranges.overview;
  period.querySelector('option[value="shared"]').disabled=!(activeRange&&activeRange.end>activeRange.start&&activeRange.end-activeRange.start<=25*3600000);
  period.value="24";
  add(controls,select,period);add(panel,element("summary","","Історія генератора"),element("p","subtle","Поточні параметри — Deye №1; лічильники енергії та напрацювання — сума обох Deye (лише за наявності двох підтверджених записів). Останні записи в інтервалі до 5 хв; не середнє та не повний архів. Біт генератора не підтверджує роботу двигуна, напрямок потужності не підтверджено."),controls,body);host.appendChild(panel);
  let revision=0;
  async function refresh(){
    if(!panel.open)return;
    const token=++revision,key=select.value,range=period.value==="shared"?(ranges.analysis||ranges.overview):null;
    const end=Math.min(Date.now(),range?.end??Date.now()),start=period.value==="shared"?range?.start:end-Number(period.value)*3600000;
    if(!Number.isFinite(start)||!Number.isFinite(end)||end<=start||end-start>25*3600000){body.textContent="Виберіть інтервал до 25 годин.";return;}
    body.textContent="Читання історії генератора…";
    try{
      const data=await api("/parallel/gen-history?key="+encodeURIComponent(key)+"&start="+encodeURIComponent(new Date(start).toISOString())+"&end="+encodeURIComponent(new Date(end).toISOString()));
      if(!current(cycle)||token!==revision||!panel.open)return;
      body.replaceChildren();
      if(!data.devices?.length||!data.buckets?.length){body.appendChild(createEmpty("Історія генератора недоступна","Немає підтверджених даних або перевищено бюджет вибірки."));return;}
      const A=productCharts(),coords=new Map(data.buckets.map(b=>[A?.canonical(b.coordinate)||b.coordinate,b]));
      const inspector=element("div","solar-trackers");
      function inspect(stamp){
        const b=coords.get(A?.canonical(stamp)||stamp);
        inspector.replaceChildren(element("strong","solar-frame-time",b?"Інтервал · "+time(b.start)+" — "+time(b.end):"Виберіть інтервал"));
        if(!b)return;
        const total=element("article","product-phase-card"),v=b.value;
        const isSum=data.source_policy==="sum_counters";
        add(total,element("h4","",isSum?"Сума Deye №1 + №2":"Генератор · Deye №1"),element("strong","",v?.value_decimal!=null?formatEquipmentValue(v.value_decimal,data.unit)+" "+data.unit:"—"));
        if(!isSum)add(total,element("small","subtle",v?.sample_at_utc?"Вимірювання · "+time(v.sample_at_utc):"Немає підтвердженого запису"));
        inspector.appendChild(total);
        for(const d of (isSum?data.devices:[])){
          const r=b.reports[String(d.slot)],card=element("article","product-phase-card");
          add(card,element("h4","","Deye №"+d.slot),element("strong","",r?.value_decimal!=null?formatEquipmentValue(r.value_decimal,data.unit)+" "+data.unit:"—"),element("small","subtle",r?.sample_at_utc?"Вимірювання · "+time(r.sample_at_utc):"Немає підтвердженого запису"));inspector.appendChild(card);
        }
      }
      const initial=data.buckets.filter(b=>b.value?.state==="recorded").at(-1)?.coordinate||null;
      const summed=data.source_policy==="sum_counters",label=(summed?"Сума Deye №1 + №2":"Генератор · Deye №1")+" · "+(metrics.find(x=>x[0]===key)?.[1]||key);
      const lines=[{label,key,device_key:summed?"":"deye_inverter_1",color:"#4788e6",points:data.buckets.map(b=>{const r=b.value;return {observed_at_utc:b.coordinate,interval_start_utc:b.start,interval_end_utc:b.end,sample_at_utc:r?.sample_at_utc||null,sample_times_utc:r?.sample_times_utc||[],value_decimal:r?.value_decimal??null,quality:r?.state==="recorded"?"good":"missing",source_kind:summed?"gen_interval_sum":"gen_interval_sample",unit:data.unit};})}];
      inspect(initial);add(body,inspector,element("p","subtle",lines.map(l=>l.label+": "+l.points.filter(p=>p.value_decimal!=null).length+"/"+l.points.length).join(" · ")));
      const graph=makeProductChart({lines,unit:data.unit,start,end,initialStamp:initial,preserveEmptySelection:true,zoom:true,sync:true,onSelect:inspect,onLinkedSelect:inspect,maxGap:301000});
      body.appendChild(graph||createEmpty("Немає вимірювань","Виберіть інший період."));
    }catch(_error){if(current(cycle)&&token===revision)body.replaceChildren(createEmpty("Історія генератора недоступна","Повторіть запит."));}
  }
  select.addEventListener("change",refresh);period.addEventListener("change",refresh);panel.addEventListener("toggle",()=>{if(panel.open)refresh();else revision++;});
  return {can:key=>metrics.some(([k])=>k===key),show:key=>{if(!metrics.some(([k])=>k===key))return;select.value=key;if(!panel.open)panel.open=true;else refresh();panel.scrollIntoView({block:"start"});select.focus({preventScroll:true});}};
}
function storedQuality(record){
  if(!record||(record.value_decimal==null||record.value_decimal==="")&&!(record.metadata_report&&record.raw_value))return "Немає запису";
  if(record.day_delta_from_total)return "Приріст лічильників Deye №1 + №2 від 00:00";
  if(record.day_from_total)return "Приріст загального лічильника від 00:00";
  if(record.gen_counter_sum)return "Сума лічильників Deye №1 + №2";
  if(record.master_pair_report)return "Звіт MASTER · узгоджений пакет";
  if(record.paired_estimate)return "Узгоджена сума звітів · не підтверджений підсумок";
  if(record.last_accepted_report)return (record.signal_key==="bms_current"||record.source_field==="p3_0119"?"Останній прийнятий звіт · напрямок не підтверджено":"Останній прийнятий звіт BMS")+(record.freshness_state&&record.freshness_state!=="online"?" · не актуальний":"");
  if(record.diagnostic_report)return "Архівний звіт · не фізичний стан";
  if(record.metadata_report)return "Фізичний звіт · код/значення";
  if(["generated","simulated","demo","synthetic"].includes(record.quality))return "Запис не з обладнання";
  if(record.report_only)return "Звіт · не системна сума";
  return record.quality==="good"?"Вимірювання":record.quality==="valid"?"Валідний запис":record.quality?"Якість: "+record.quality:"Якість не вказана";
}
// On-demand, per-field archive evidence. Never use these reports to drive live
// grid, relay, BMS health or power flow decisions.
function renderDeviceDiagnostics(host,cycle,scope,slot,onUpdate=null,cached=null){
  const box=element("details","product-analytics device-diagnostics"),out=element("div","");
  box.dataset.scope=scope;box.dataset.slot=String(slot);
  const button=element("button","more-button",cached?"Оновити діагностику":"Прочитати діагностику");button.type="button";
  add(box,element("summary","",scope==="bms"?"Коди спільної BMS · Deye №1":"Інженерна діагностика Modbus · Deye №"+slot),
    element("p","subtle","Останні підтверджені архівні записи; не одночасний знімок. Словник станів — довідковий, фізичний стан і семантика прошивки не підтверджені."),
    button,out);
  host.appendChild(box);
  const labels={p3_0001:"Тип",p3_0002:"Адреса за регістром",p3_0003:"Версія протоколу",p3_0004:"Серійний номер",
    p3_0005:"MCU Board Version",p3_0006:"AFCI Version",p3_0007:"MCU Version",p3_0008:"Control Board Firmware",
    p3_0009:"Communication Board Firmware",p3_0010:"Номінальна потужність",p3_0011:"Кількість MPPT за регістром",
    p3_0012:"Кількість фаз",p3_0122:"Battery Alarm",p3_0123:"Battery Fault",p3_0124:"Battery BMS Other Symbol",
    p3_0125:"Battery BMS Type",p3_0146:"Робочий стан",p3_0147:"Вимикач за профілем",p3_0148:"Маска реле",
    p3_0149:"Grid · біт 2",p3_0150:"Generator · біт 3",p3_0151:"Маска Alarm",p3_0152:"Маска Fault"};
  const keys=Object.keys(labels).filter(k=>(k>="p3_0122"&&k<="p3_0125")===(scope==="bms"));
  const reference={Standby:"Очікування","Self-test":"Самоперевірка",Normal:"Нормальна робота",Alarm:"Попередження",Fault:"Несправність"};
  const states={fresh:"Актуальний запис",archived:"Застарілий запис",missing:"Немає запису",unverified:"Непідтверджений запис",
    ambiguous:"Неоднозначний запис",binding_mismatch:"Невідповідна прив’язка",invalid_timestamp:"Некоректний час",invalid_value:"Некоректне значення"};
  let rev=0;
  function reset(){rev++;button.disabled=false;out.textContent="Прочитайте архівні параметри.";}
  reset();
  box.addEventListener("toggle",()=>{if(!box.open)reset();else if(cached){const data=cached();if(diagnosticEnvelope(data,scope,slot))paint(data);else button.onclick();}});
  button.onclick=async()=>{
    const token=++rev;button.disabled=true;out.textContent="Читання MySQL…";
    let data=null;
    try{data=await api("/device/diagnostics?scope="+scope+"&device=deye_inverter_"+slot);}catch(_error){}
    if(!current(cycle)||token!==rev||!box.isConnected)return;
    button.disabled=false;
    onUpdate?.(data);paint(data);
  };
  function paint(data){
    if(!diagnosticEnvelope(data,scope,slot)){
      out.textContent="Діагностика недоступна або не відповідає контракту джерела.";return;
    }
    const list=element("div","metric-list");
    for(const key of keys){
      const r=data.fields?.[key],row=element("article","metric"),info=element("div","metric-info"),val=element("div","metric-reading");
      row.dataset.diagnosticKey=key;
      const age=r?.age_seconds,limit=r?.age_limit_seconds;
      const valid=diagnosticField(r,key,scope);
      row.dataset.state=valid?r.state:(states[r?.state]&&r.state!=="fresh"&&r.state!=="archived"?r.state:"missing");
      add(info,element("strong","",labels[key]),element("small","",key+(Array.isArray(r?.addresses)?" · FC03 · "+r.addresses.join(", "):"")),
        element("small","stored-quality",states[row.dataset.state]));
      if(valid){
        row.dataset.value=r.value;row.dataset.frameId=String(r.frame_id);
        add(info,element("time","subtle metric-timestamp",time(r.observed_at_utc)+" · кадр "+r.frame_id),
          element("small","subtle","Вік на момент читання: "+age+" с · межа "+limit+" с"));
        const rated=key==="p3_0010"&&r.unit==="W"&&Number.isFinite(Number(r.value))&&Number(r.value)>0;
        const value=element("span","number",rated?formatEquipmentValue(Number(r.value)/1000,"кВт")+" кВт":r.value+(r.unit==="W"?" Вт":""));
        if(rated)value.title=r.value+" Вт · первинний запис";val.appendChild(value);
        if(r.kind==="mask")add(val,element("small","","Установлені біти: "+(r.active_bits.length?r.active_bits.join(", "):"немає у цьому звіті")));
        if(r.kind==="state")add(val,element("small","",r.reference&&Object.hasOwn(reference,r.reference)?"Довідково: "+reference[r.reference]:"Невідомий код"));
        if(key==="p3_0002")add(val,element("small","","Транспортний Unit ID: "+data.transport_unit_id));
      }else add(val,element("span","number unknown","—"));
      add(row,info,val);list.appendChild(row);
    }
    out.replaceChildren(list,element("p","subtle",scope==="bms"?"Коди лише від MASTER. Нульовий код не є доказом відсутності несправностей.":"Нульова маска означає відсутність установлених бітів у цьому записі, а не гарантію справності. Кількість MPPT за регістром не означає кількість підключених трекерів."));
  };
}

async function renderGroup(groups, title, cycle) {
  addStatusMessage();
  const items = extendItems(groupItems(groups),groups);
  const solar=groups[0]==="pv";
  section(solar||["battery","grid","load"].includes(groups[0])?title:title + " · Deye №" + state.selectedSlotNo,
    solar?"Два інвертори · архів генерації та сонячний ресурс":"Параметри: "+items.length+" · останні збережені показники");
  if (!items.length) {
    main.appendChild(createEmpty("Каталог недоступний", "Не вдалося прочитати реєстр."));
    return;
  }
  const battery=groups[0]==="battery",inverter=groups[0]==="inverter";
  const context=battery?{bind:batteryPreferences(),bindDay:batteryDayPreferences(),snap:null}:["grid","load"].includes(groups[0])?{snap:null}:null;
  const panes=solar?solarWorkspace():battery?batteryWorkspace():null,technical=panes?.technical||main;
  let installedMppt=null;
  if(solar){
    const host=element("section","product-analytics solar-analysis"),track=element("section","product-analytics product-mppt");
    panes.overview.appendChild(host);technical.appendChild(track);
    const devices=await fetchParallelDevices(cycle).catch(()=>[]);
    if(!current(cycle))return;
    const archiveDay=()=>latestEnergyDay(devices);
    renderEnergyHeatmap(cycle,panes.overview,"pv",devices);
    const profileRead=api("/weather/pv-profile").catch(()=>null);
    renderSolarAnalysis(cycle,host,track,devices,profileRead).catch(()=>{if(current(cycle))host.textContent="Сонячна аналітика недоступна.";});
    const weatherContext=weatherArchiveContext(archiveDay);
    renderWeatherStatus(cycle,panes.weather);renderSolarForecast(cycle,panes.weather);renderIndependentPvForecast(cycle,panes.weather);renderWeatherHistory(cycle,panes.weather,archiveDay,weatherContext);
    renderCamsAnalysis(cycle,panes.resource,archiveDay,weatherContext);
    const profile=await profileRead;
    if(!current(cycle))return;
    installedMppt=root.RakursV7Model?.installedMppt(profile?.topology)||null;
    renderPvTopology(panes.overview,profile);
    renderPoaScenario(cycle,panes.optimize,profile,archiveDay);
  }
  let sharedDevice=null,loadCounterDevices=null,firstEquipmentPanel=null,batteryPassport=null,liveReports={},sharedAnchor=null,projectedValues=null,projectedSlot=null,siteReport=null;
  const sharedRoute=["battery","grid","load"].includes(groups[0]);
  if(["battery","grid","load"].includes(groups[0])){
    const grid=groups[0]==="grid",load=groups[0]==="load";
    const host=element("section","product-analytics "+(load?"load-profile":grid?"grid-day":"battery-history"));
    (battery?panes.overview:main).appendChild(host);
    if(!battery)firstEquipmentPanel=host;
    const devices=await fetchParallelDevices(cycle,true,grid||load||battery).catch(()=>[]);
    if(!current(cycle))return;
    siteReport=devices.find(d=>Number(d.slot_no)===1)?.site_measurement??null;
    loadCounterDevices=groups[0]==="load"?devices:null;
    liveReports=sharedLiveReports(devices,state.status?.collector_active===true,Date.now(),root.RakursV7Model,context);
    const reference=sharedReferenceDevice(devices);
    sharedDevice=reference?.device_key||null;
    if(battery&&reference&&!reference.telemetry_error&&Number(reference.slot_no)===1){projectedValues=reference.values;projectedSlot=1;}
    const dates=devices.flatMap(d=>Object.values(d.values||{}).map(v=>Date.parse(v.observed_at_utc))).filter(Number.isFinite);sharedAnchor=dates.length?Math.max(...dates):null;
    renderEnergyHeatmap(cycle,battery?panes.energy:main,load?"load":grid?"import":"charge",devices);
    if(battery){
      batteryPassport=await api("/battery/profile").catch(()=>null);
      if(!current(cycle))return;
      renderPairedBatteryDay(cycle,panes.energy,context);
      renderBatteryCyclesSummary(panes.energy,devices,batteryPassport);
      renderBatteryAnalytics(cycle,panes.energy,devices,batteryPassport,context);
      renderNightPlan(cycle,panes.planning,batteryPassport,context);
      renderBmsReportHistory(cycle,panes.bms,sharedDevice,context);
      if(sharedDevice==="deye_inverter_1")renderDeviceDiagnostics(panes.bms,cycle,"bms",1);
    }
    (load?renderLoadProfile:grid?renderGridDay:renderBatteryHistory)(host,cycle,sharedDevice?[...devices].sort((a,b)=>a.slot_no-b.slot_no):[],liveReports).catch(()=>{if(current(cycle))host.textContent="Історія недоступна.";});
  }
  let genValues=null;
  if(groups.includes("generator")){
    const devices=await fetchParallelDevices(cycle,true).catch(()=>[]);
    if(!current(cycle))return;
    genValues=generatorCatalog(devices);
  }
  const inverterSlot=Number(state.selectedSlotNo);
  // The inverter page renders one block per Deye: pin every read to this block's device, never to the shared selection.
  const pinnedDevice=inverter&&[1,2].includes(inverterSlot)?(state.selectedDeviceKey||"deye_inverter_"+inverterSlot):null;
  const diagnosticRead=()=>inverter&&[1,2].includes(inverterSlot)?
    api("/device/diagnostics?scope=inverter&device=deye_inverter_"+inverterSlot).catch(()=>null):Promise.resolve(null);
  const diagnosticPending=diagnosticRead();
  let diagnosticData=null,diagnosticCatalog={values:{},states:{}},lastDiagnosticRead=0;
  const known = verifiedKeys();
  const keys = items.filter(i => !(battery&&/^bms_\d+_/.test(i.key))&&!(inverter&&i.key.startsWith("generator_"))&&(known.has(i.key)||(inverter&&INVERTER_LOSSES.has(i.key))||(battery&&i.key==="bms_current")||(groups[0]==="grid"&&CURRENT_GRID_REPORTS.has(i.key)))).map(i => i.key);
  // Limit simultaneous reads to three requests, preserving successful
  // chunks even if a different request fails. Never start another wave
  // after the operator leaves this route.
  const values = {};
  const suffix=sharedDevice?"&device="+encodeURIComponent(sharedDevice):pinnedDevice?"&device="+encodeURIComponent(pinnedDevice):"";
  const requests=[],checkedKeys=new Set();
  for(let i=0;(!sharedRoute||sharedDevice)&&i<keys.length;i+=24){const batch=keys.slice(i,i+24);requests.push({kind:"latest",keys:batch,path:"/latest?keys="+batch.join(",")+suffix});}
  if(battery&&sharedDevice)requests.unshift({kind:"cells",path:"/bms/cells?scope=modules-v1&device="+encodeURIComponent(sharedDevice)});
  let latestFailed=false,cellsFailed=false,archive=null;
  for(let i=0;i<requests.length;i+=3){
    if(!current(cycle))return;
    const wave=requests.slice(i,i+3);
    const results=await Promise.allSettled(wave.map(r=>api(r.path)));
    if(!current(cycle))return;
    results.forEach((result,j)=>{
      const cells=wave[j].kind==="cells";
      if(result.status==="fulfilled"){
        if(cells){archive=moduleArchive(result.value,sharedDevice);cellsFailed=!archive;}
        else {Object.assign(values,result.value.values||{});for(const key of wave[j].keys||[])checkedKeys.add(key);}
      }else if(cells)cellsFailed=true;
      else latestFailed=true;
    });
  }
  // No fallback to generic /latest, including on partial or failed reads.
  if(battery)for(const k of Object.keys(values))if(/^bms_\d+_/.test(k))delete values[k];
  if(archive)Object.assign(values,archive.values);
  if(projectedValues)mergeProjectedReports(values,projectedValues,groups,projectedSlot);
  if(genValues){for(const key of Object.keys(projectedMetrics))if(key.startsWith("generator_"))delete values[key];Object.assign(values,genValues);}
  if(loadCounterDevices){for(const key of LOAD_COUNTERS)delete values[key];Object.assign(values,await readLoadCounters(loadCounterDevices));if(!current(cycle))return;}
  if(latestFailed)message("Частина показників недоступна","Останні значення з MySQL не вдалося отримати повністю.",true);
  if(cellsFailed)message("Комірки АКБ","Покоміркові записи недоступні.",true);
  diagnosticData=await diagnosticPending;
  if (!current(cycle)) return;
  if(inverter){diagnosticCatalog=inverterDiagnosticCatalog(diagnosticData,inverterSlot);lastDiagnosticRead=Date.now();}
  const catalogRecord=(key,record)=>{
    if(!inverter)return record;
    if(INVERTER_LOSSES.has(key)){
      const units=key==="power_losses"?["кВт","kW"]:["кВт·год","кВт⋅год","kWh"];
      return record?.register_verified===true&&record.ingest_source==="rakurs_verified_decoder"&&
        record.quality==="good"&&units.includes(record.unit)&&record.value_decimal!=null&&record.value_decimal!==""&&typeof record.value_decimal!=="boolean"&&Number.isFinite(Number(record.value_decimal))&&Number(record.value_decimal)>=0?record:undefined;
    }
    if(!Object.hasOwn(INVERTER_DIAGNOSTICS,key))return record;
    if(diagnosticCatalog.values[key])return diagnosticCatalog.values[key];
    // Preserve a separately verified numeric rated/count report when it
    // exists; never use arbitrary legacy codes as physical diagnostics.
    return ["inverter_power_rated","inverter_mppts","inverter_phases"].includes(key)&&record?.register_verified===true&&
      record.ingest_source==="rakurs_verified_decoder"&&record.quality==="good"&&record.value_decimal!=null?record:undefined;
  };
  const controls = element("div", "catalog-controls equipment-catalog-controls");
  const search = element("input", "search-field");
  search.type = "search";
  search.setAttribute("aria-label", "Пошук показника");
  search.placeholder = "Знайти показник за назвою або ключем…";
  const count = element("span", "catalog-count");
  controls.appendChild(search);
  const metricGroup=element("select","");
  metricGroup.setAttribute("aria-label","Група показників обладнання");
  const groupTitles={battery:"Акумулятор",bms:"BMS",inverter:"Інвертор",output:"Вихід AC",generator:"Генератор",pv:"Сонячна генерація",grid:"Мережа",load:"Навантаження"};
  const groupTitle=g=>groupTitles[g]||(g.startsWith("bms_module_")?"Група BMS "+g.slice(11):g);
  const itemGroups=new Map();
  for(const g of groups)for(const metric of extendItems(groupItems([g]),[g]))if(!itemGroups.has(metric.key))itemGroups.set(metric.key,g);
  if(groups.length>1){
    const all=element("option","","Усі групи");all.value="";metricGroup.appendChild(all);
    for(const g of groups){if(![...itemGroups.values()].includes(g))continue;const option=element("option","",groupTitle(g));option.value=g;metricGroup.appendChild(option);}
    controls.appendChild(metricGroup);
  }
  const availability=element("select",""),mode=element("select",""),catalogStats=element("p","subtle battery-catalog-coverage");
  const availabilityNames={recorded:"Актуальний запис",stale:"Архівний / застарілий",missing:"Немає запису у відповіді",excluded:"Виключено за якістю / форматом",not_checked:"Не перевірено / не повернуто"};
  if(battery||inverter){availability.setAttribute("aria-label",inverter?"Доступність параметрів інвертора":"Доступність параметрів АКБ");for(const [v,label] of [["","Усі стани"],...Object.entries(availabilityNames)]){const o=element("option","",label);o.value=v;availability.appendChild(o);}controls.appendChild(availability);
    mode.setAttribute("aria-label",inverter?"Режим каталогу інвертора":"Режим каталогу АКБ");
    for(const [v,label] of [["all","Інженерний · усі параметри"],["operational","Експлуатаційний · актуальні"]]){const o=element("option","",label);o.value=v;mode.appendChild(o);}controls.appendChild(mode);}
  controls.appendChild(count);
  if(inverter||groups.includes("output"))controls.appendChild(element("p","subtle inverter-sign-note","Вихід AC зі знаком «−» означає, що інвертор бере енергію з мережі на власні потреби й заряд АКБ (уночі це звично). Струми фаз включають реактивну складову, тому не дорівнюють P/U."));


  const preferred={pv:["pv_power","pv_energy_today"],battery:["battery_soc","battery_power","battery_voltage","battery_current"],grid:["grid_power","grid_voltage","grid_frequency","grid_power_factor"],load:["load_power","load_energy_today","load_frequency","load_energy_total"],inverter:["inverter_temperature","output_power","output_frequency","inverter_power_rated"]};
  const priority=(preferred[groups[0]]||[]).map(key=>items.find(item=>item.key===key)).filter(Boolean);
  const highlight=priority.length?priority:items.filter(item=>values[item.key]?.value_decimal!=null).slice(0,3);
  const liveTiles=new Map();
  const pairedHighlight=key=>equipmentSourcePolicy(key,sharedRoute)==="system_pair";
  const localSource=sharedRoute?"Deye №1":"Deye №"+state.selectedSlotNo;
  function sourceLabel(key,record){
    if(record?.diagnostic_report)return "Архів · Deye №"+record.source_slot+" · "+record.source_field;
    const policy=equipmentSourcePolicy(key,sharedRoute);
    if(policy==="system_pair")return record?storedQuality(record):"Немає узгодженого пакета";
    if(policy==="sum_counters")return "Лічильники обох Deye";
    if(policy==="master_gen")return "Генератор · Deye №1";
    if(/^bms_\d+_/.test(key))return "Архів груп BMS · Deye №1";
    if(policy==="master_bms")return "BMS · Deye №1";
    if(/^ct[123]_/.test(key))return "Внутрішній CT · "+localSource;
    if(/^external_ct[123]_/.test(key))return "Зовнішній CT · "+localSource;
    if(CURRENT_GRID_REPORTS.has(key))return "Локальний звіт "+localSource+" · фізичний стан не підтверджено";
    return "Локальний звіт · "+localSource;
  }
  function sourceTime(record){
    if(record?.coordinate_at_utc)return time(record.coordinate_at_utc);
    if(record?.gen_counter_sum)return record.sample_times_utc.map((t,i)=>"Deye №"+(i+1)+": "+time(t)).join(" · ");
    return record?.observed_at_utc?time(record.observed_at_utc):"Час відсутній";
  }
  // A12: one short quality badge (full wording in the tooltip and for screen readers) and short
  // Kyiv times; the full timestamps stay in the tooltip.
  const hiddenText=text=>{const span=element("span","",text);Object.assign(span.style,{position:"absolute",width:"1px",height:"1px",overflow:"hidden",clip:"rect(0 0 0 0)",whiteSpace:"nowrap"});return span;};
  function qualityBadge(text,freshness){
    const [head,...rest]=String(text).split(" · ");
    const badge=element("small","stored-quality quality-badge",head);
    badge.dataset.freshness=freshness||"";badge.title=text;
    if(rest.length)badge.appendChild(hiddenText(" · "+rest.join(" · ")));
    return badge;
  }
  function shortTime(value){
    const t=Date.parse(value);if(!Number.isFinite(t))return "—";
    const day=d=>new Intl.DateTimeFormat("uk-UA",{timeZone:"Europe/Kyiv",day:"2-digit",month:"2-digit"}).format(d);
    const clock=new Intl.DateTimeFormat("uk-UA",{timeZone:"Europe/Kyiv",hour:"2-digit",minute:"2-digit",second:"2-digit"}).format(t);
    return day(t)===day(Date.now())?clock:day(t)+" "+clock;
  }
  function highlightTimes(record){
    if(record?.coordinate_at_utc)return {short:"Пакет "+shortTime(record.coordinate_at_utc),full:"Координата: "+time(record.coordinate_at_utc)+" · "+record.sample_times_utc.map((t,i)=>"Deye №"+(i+1)+": "+time(t)).join(" · ")};
    if(record?.gen_counter_sum)return {short:"№1 "+shortTime(record.sample_times_utc[0])+" · №2 "+shortTime(record.sample_times_utc[1]),full:record.sample_times_utc.map((t,i)=>"Deye №"+(i+1)+": "+time(t)).join(" · ")};
    return record?.observed_at_utc?{short:shortTime(record.observed_at_utc),full:time(record.observed_at_utc)}:null;
  }
  // The first load can arrive before any complete pair exists; that is a
  // wait, not a missing pair. Once a pair was seen, a gap is reported as such.
  const seenPairedHighlight=new Set();
  function paintHighlight(metric,tile,record){
    if(pairedHighlight(metric.key)&&record?.value_decimal!=null)seenPairedHighlight.add(metric.key);
    const value=record?.value_decimal,valid=value!=null&&value!==""&&typeof value!=="boolean"&&Number.isFinite(Number(value));
    const observed=record?.observed_at_utc,stamp=Date.parse(observed);
    const freshness=equipmentFreshness(record);
    const stale=freshness==="stale";
    tile.replaceChildren();tile.dataset.sourcePolicy=equipmentSourcePolicy(metric.key,sharedRoute);tile.dataset.freshness=freshness;
    if(!pairedHighlight(metric.key))tile.title=sourceLabel(metric.key,record);
    const absent=pairedHighlight(metric.key)?(seenPairedHighlight.has(metric.key)?"Немає узгодженого пакета":"Очікування узгодженого пакета…"):"Немає запису";
    const times=highlightTimes(record)||{short:absent,full:absent},stamp_=element("time","metric-timestamp",times.short);
    stamp_.title=times.full;if(record?.observed_at_utc||record?.coordinate_at_utc)stamp_.dateTime=record.coordinate_at_utc||record.observed_at_utc;
    // With the grid gone Deye reports 0 Hz and PF 0; a number there reads as
    // a measurement. Voltage at or below 30 V is the site's "no grid" window.
    const gridVolts=Number(values.grid_voltage?.value_decimal);
    const gridAbsent=valid&&Number(value)===0&&(metric.key==="grid_frequency"||
      (metric.key==="grid_power_factor"&&Number.isFinite(gridVolts)&&gridVolts<=30));
    add(tile,element("small","",metric.label),
      element("strong","",gridAbsent?"Мережа відсутня":valid&&metric.key==="grid_power_factor"&&record.unit==="%"?"cos φ "+pretty(Math.abs(Number(value))/100,3)+(Number(value)<0?" · знак звіту −":""):valid?formatEquipmentValue(value,record.unit)+" "+(record.unit||""):"—"),
      stamp_,
      qualityBadge(storedQuality(record)+(stale?" · Неактуальний запис":freshness==="excluded"?" · Не підтверджено як актуальне":""),freshness));
  }
  if(highlight.length){
    const overview=element("section","product-metric-summary");
    for(const metric of highlight){
      const record=catalogRecord(metric.key,pairedHighlight(metric.key)?liveReports[metric.key]:values[metric.key]);
      const tile=element("div","product-metric-highlight");
      paintHighlight(metric,tile,record);liveTiles.set(metric.key,{metric,tile});
      overview.appendChild(tile);
    }
    if(solar)overview.setAttribute("aria-label","Останні показники Deye №"+state.selectedSlotNo);
    if(battery)panes.overview.prepend(overview);else if(firstEquipmentPanel)main.insertBefore(overview,firstEquipmentPanel);else technical.appendChild(overview);
  }
  let identityPaint=null;
  if(inverter){
    const identity=element("section","product-analytics equipment-identity");
    const head=element("div","equipment-section-head"),title=element("h2","","Ідентифікація та стан"),link=element("a","rv7-range","Порівняти обидва Deye");
    link.href="#/parallel";add(head,title,link);
    const tiles=element("div","equipment-identity-grid"),note=element("p","subtle");
    add(identity,head,tiles,note);technical.appendChild(identity);
    identityPaint=()=>{
      tiles.replaceChildren();
      for(const [key,label] of [["inverter_type","Тип"],["inverter_serial","Серійний номер"],["inverter_status","Код стану"],["inverter_alarm","Маска Alarm"],["inverter_fault","Маска Fault"]]){
        const r=diagnosticCatalog.values[key],tile=element("div","product-phase-card");
        const freshness=equipmentFreshness(r);tile.dataset.freshness=freshness;
        add(tile,element("small","",label),element("strong","",r?.raw_value||"—"),
          element("small","subtle",(freshness==="stale"?DIAGNOSTIC_STATES.archived:DIAGNOSTIC_STATES[diagnosticCatalog.states[key]])||DIAGNOSTIC_STATES.not_checked));tiles.appendChild(tile);
      }
      const fresh=Object.values(diagnosticCatalog.values).filter(v=>equipmentFreshness(v)==="recorded").length,count=Object.keys(INVERTER_DIAGNOSTICS).length;
      note.textContent="Актуальні архівні звіти: "+fresh+"/"+count+". Коди не підтверджують фізичний стан або справність.";
      identity.dataset.fresh=String(fresh);identity.dataset.total=String(count);
    };identityPaint();
  }
  const summaryLive=!solar?renderTechnicalSummary(groups,values,battery?panes.bms:main,battery?panes.planning:null,batteryPassport,siteReport,context,archive):null;
  const generatorPaint=inverter&&groups.includes("generator")?renderGeneratorOverview(technical,genValues):null;
  const lossesPaint=inverter?renderInverterLossesPanel(technical,diagnosticData,inverterSlot):null;
  const generatorHistory=groups.includes("generator")?renderGeneratorHistory(cycle,technical):null;
  if(solar)technical.appendChild(element("h2","","Останні параметри · Deye №"+state.selectedSlotNo));
  const historyKnown=new Set(known);
  if(battery)for(const [key,r] of Object.entries(values))if(r?.value_decimal!=null&&r.value_decimal!==""&&typeof r.value_decimal!=="boolean"&&Number.isFinite(Number(r.value_decimal))&&["good","valid"].includes(r.quality))historyKnown.add(key);
  if(projectedValues){
    if(projectedSlot===1&&battery){historyKnown.add("bms_current");historyKnown.add("bms_temperature");}
    if(groups.includes("generator")){historyKnown.add("generator_total_hours");historyKnown.add("generator_day_hours");}
  }
  const historyController=(!sharedRoute||sharedDevice)?renderEquipmentHistory(groups,items,historyKnown,cycle,sharedDevice,technical,sharedAnchor,installedMppt):null;
  const catalogueHost=inverter?element("details","product-analytics equipment-catalog-details"):technical;
  const catalogueSummary=inverter?element("summary","","Повний каталог параметрів"):null;
  if(inverter){
    catalogueHost.appendChild(catalogueSummary);technical.appendChild(catalogueHost);
    const note=element("p","subtle","Паспорт і коди — архівні звіти, не підтвердження фізичного стану. Втрати без підтвердженого виміру не замінюються нев’язкою.");
    catalogueHost.appendChild(note);
  }
  const evidenceToggle=element("button","rv7-range equipment-evidence-toggle","Технічні подробиці");
  evidenceToggle.type="button";evidenceToggle.setAttribute("aria-pressed",String(!inverter));
  if(inverter)controls.appendChild(evidenceToggle);
  catalogueHost.appendChild(controls);
  if(battery||inverter)catalogueHost.appendChild(catalogStats);
  const list = element("div", "metric-list product-metric-catalog");
  if(inverter){list.dataset.evidence="compact";evidenceToggle.onclick=()=>{const full=list.dataset.evidence!=="full";list.dataset.evidence=full?"full":"compact";evidenceToggle.setAttribute("aria-pressed",String(full));};}
  const entries = [];
  function paintCatalog(metric,row,record){
    const supplied=record;record=catalogRecord(metric.key,record);
    row.replaceChildren();row.dataset.sourcePolicy=equipmentSourcePolicy(metric.key,sharedRoute);row.dataset.signalKey=metric.key;
    if(inverter&&Object.hasOwn(INVERTER_DIAGNOSTICS,metric.key))row.dataset.diagnosticState=diagnosticCatalog.states[metric.key]||"not_checked";
    const numericValue = record && record.value_decimal != null && record.value_decimal !== "" && typeof record.value_decimal!=="boolean" && Number.isFinite(Number(record.value_decimal));
    const textValue = record?.metadata_report===true&&typeof record.raw_value==="string"&&record.raw_value.length>0;
    const hasValue=numericValue||textValue;
    const diagnosticKey=inverter&&Object.hasOwn(INVERTER_DIAGNOSTICS,metric.key);
    const checked=checkedKeys.has(metric.key)||(diagnosticKey&&diagnosticCatalog.states[metric.key]!=="not_checked");
    const freshness=equipmentFreshness(record,checked);row.dataset.freshness=freshness;
    const info = element("div", "metric-info");
    const safeLabel=({bms_current:"BMS — струм (останній прийнятий звіт)",bms_charge_current:"BMS — ліміт струму заряджання",bms_discharge_current:"BMS — ліміт струму розряджання"})[metric.key]||metric.label;
    add(info, element("strong", "", safeLabel),
      element("small", inverter?"inverter-metric-key equipment-metric-evidence":"", metric.key),
      element("time","subtle metric-timestamp",sourceTime(record)),
      element("small","stored-quality equipment-metric-source",sourceLabel(metric.key,record)+(pairedHighlight(metric.key)?"":" · "+storedQuality(record))));
    const val = element("div", "metric-reading");
    add(val, element("span", "number" + (hasValue ? "" : " unknown"),
        numericValue ? formatEquipmentValue(record.value_decimal,record.unit) : textValue ? record.raw_value : "—"),
      element("small", "", hasValue ? record.unit || "" : diagnosticKey?DIAGNOSTIC_STATES[diagnosticCatalog.states[metric.key]]||"Архів не перевірено":
        inverter&&INVERTER_LOSSES.has(metric.key)?"Метод вимірювання втрат не підтверджено":"Немає значення"));
    row.title=sourceLabel(metric.key,record)+(hasValue?" · "+sourceTime(record):" · Немає значення");
    if(freshness==="stale")info.appendChild(element("small","subtle","Неактуальний запис"));else if(freshness==="excluded"&&hasValue)info.appendChild(element("small","subtle","Не підтверджено як актуальне"));
    if(battery||inverter){const k=metric.key,module=battery&&/^bms_\d+_/.test(k);
      row.dataset.availability=module?moduleCatalogState(archive,k,record):batteryCatalogState(record,checked);
      if(inverter&&!record&&((diagnosticKey&&["unverified","ambiguous","binding_mismatch","invalid_timestamp","invalid_value"].includes(diagnosticCatalog.states[k]))||
         INVERTER_LOSSES.has(k)&&supplied))row.dataset.availability="excluded";
      info.appendChild(element("small",inverter?"inverter-availability":"subtle",availabilityNames[row.dataset.availability]));}
    const decodedMessages=inverterDiagnosticMessages(metric.key,record);
    if(decodedMessages){
      const decodeBox=element("details","equipment-error-decode"),first=decodedMessages[0];
      const empty=decodedMessages.length===1&&!first?.detail&&first?.title?.startsWith("Активних ");
      decodeBox.appendChild(element("summary","",empty?first.title:
        "Розшифрування · "+decodedMessages.length+" активн. "+(metric.key==="inverter_alarm"?"попередж.":"помил.")));
      if(!empty)for(const item of decodedMessages){
        const line=element("p","subtle");line.textContent=item.title+(item.detail?" · "+item.detail:"");decodeBox.appendChild(line);
      }
      info.appendChild(decodeBox);
    }
    const controller=historyController?.can(metric.key)?historyController:generatorHistory?.can(metric.key)?generatorHistory:null;
    if(controller){const chartButton=element("button","equipment-metric-graph rv7-range","Графік");
      chartButton.type="button";chartButton.setAttribute("aria-label","Графік · "+safeLabel);chartButton.onclick=()=>controller.show(metric.key);val.appendChild(chartButton);}
    add(row, info, val);
  }
  for(const metric of items){
    const row=element("article","metric");paintCatalog(metric,row,pairedHighlight(metric.key)?liveReports[metric.key]:values[metric.key]);
    entries.push({row,metric,group:itemGroups.get(metric.key),text:(metric.label+" "+metric.key).toLocaleLowerCase("uk")});
    list.appendChild(row);
  }
  catalogueHost.appendChild(list);
  const missingBox=element("details","product-analytics equipment-missing-group"),missingTitle=element("summary","","Не надходять (0)"),missingList=element("div","metric-list equipment-missing-list");
  add(missingBox,missingTitle,element("p","subtle","Параметри без жодного запису в архіві: пристрій їх не віддає або правило не введено. Вони не впливають на розрахунки."),missingList);
  missingBox.hidden=true;
  // A12: the Office load page only; other catalogs keep their filters.
  const groupMissing=groups[0]==="load"&&!(battery||inverter);
  if(groupMissing)catalogueHost.appendChild(missingBox);
  const recordedEntry=e=>{const r=values[e.metric.key];return (!!r&&(r.value_decimal!=null&&r.value_decimal!==""||r.metadata_report===true&&!!r.raw_value))||(pairedHighlight(e.metric.key)&&!!liveReports[e.metric.key]);};
  const pager=element("div","engineering-pagination");
  const prev=element("button","more-button","Назад"),next=element("button","more-button","Далі"),pageLabel=element("span","subtle");
  prev.type=next.type="button";pageLabel.setAttribute("aria-live","polite");
  add(pager,prev,pageLabel,next);catalogueHost.appendChild(pager);
  let page=0;
  function draw(){
    const q=search.value.trim().toLocaleLowerCase("uk");
    let missing=[];
    if(groupMissing){
      missing=entries.filter(e=>!recordedEntry(e));
      const gone=new Set(missing);
      for(const e of entries){if(gone.has(e)!==!!e.inMissing){(gone.has(e)?missingList:list).appendChild(e.row);e.inMissing=gone.has(e);}}
      for(const e of missing)e.row.hidden=false;
      missingTitle.textContent="Не надходять ("+missing.length+")";missingBox.hidden=!missing.length;missingBox.dataset.count=String(missing.length);
    }
    const absent=new Set(missing);
    const matches=entries.filter(e=>!absent.has(e)&&e.text.includes(q)&&(!metricGroup.value||e.group===metricGroup.value)&&(!(battery||inverter)||!availability.value||e.row.dataset.availability===availability.value)&&(!(battery||inverter)||mode.value!=="operational"||e.row.dataset.availability==="recorded"));
    if(battery||inverter){const counts=Object.fromEntries(Object.keys(availabilityNames).map(k=>[k,entries.filter(e=>e.row.dataset.availability===k).length]));catalogStats.textContent="Покриття каталогу · "+items.length+" параметрів: "+Object.entries(counts).map(([k,n])=>availabilityNames[k]+" "+n).join(" · ")+". Остання доступна вибірка, не кількість модулів онлайн.";for(const [k,n] of Object.entries(counts))catalogStats.dataset[k]=String(n);catalogStats.dataset.total=String(items.length);if(catalogueSummary)catalogueSummary.textContent="Повний каталог параметрів · "+counts.recorded+"/"+items.length+" актуальних";}
    const size=40,pages=Math.max(1,Math.ceil(matches.length/size));
    page=Math.max(0,Math.min(pages-1,page));
    const first=page*size,end=Math.min(first+size,matches.length),shown=new Set(matches.slice(first,end));
    for(const entry of entries)if(!absent.has(entry))entry.row.hidden=!shown.has(entry);
    const unrecorded=(battery||inverter||groupMissing)?0:entries.filter(e=>{const r=values[e.metric.key];return !r||r.value_decimal==null||r.value_decimal==="";}).length;
    count.textContent="Знайдено "+matches.length+" із "+(items.length-missing.length)+(missing.length?" · не надходять: "+missing.length:unrecorded?" · без запису: "+unrecorded:"");
    pageLabel.textContent=matches.length?(first+1)+"–"+end+" · Сторінка "+(page+1)+"/"+pages:"Немає збігів";
    prev.disabled=page===0;next.disabled=page+1>=pages;pager.hidden=pages===1;
  }
  function filter(){page=0;draw();}
  prev.addEventListener("click",()=>{if(!prev.disabled){page--;draw();}});
  next.addEventListener("click",()=>{if(!next.disabled){page++;draw();}});
  search.addEventListener("input",filter);metricGroup.addEventListener("change",filter);if(battery||inverter){availability.addEventListener("change",filter);mode.addEventListener("change",()=>{availability.value="";availability.disabled=mode.value==="operational";filter();});}
  filter();
  function repaintDiagnostics(data){
    if(!inverter||!current(cycle)||!list.isConnected)return;
    diagnosticData=data;diagnosticCatalog=inverterDiagnosticCatalog(data,inverterSlot);lastDiagnosticRead=Date.now();lossesPaint?.(data);
    for(const {metric,row} of entries)if(Object.hasOwn(INVERTER_DIAGNOSTICS,metric.key))paintCatalog(metric,row,values[metric.key]);
    for(const [key,{metric,tile}] of liveTiles)if(Object.hasOwn(INVERTER_DIAGNOSTICS,key))paintHighlight(metric,tile,catalogRecord(key,values[key]));
    identityPaint?.();draw();
  }
  if(inverter&&[1,2].includes(inverterSlot))renderDeviceDiagnostics(catalogueHost,cycle,"inverter",inverterSlot,repaintDiagnostics,()=>diagnosticData);
  // Refresh live summaries and only the currently visible catalog page.
  // Keep historical MPPT cursor, archived cells, graphs and pagination intact.
  async function liveTick(){
    if(!current(cycle)||!list.isConnected)return;
    try{
      if(!document.hidden){
        let next={},paired={},nextSite=null;
        const visible=(!panes||!technical.hidden)?entries.filter(e=>!e.row.hidden&&!e.group?.startsWith("bms_module_")&&!/^bms_\d+_/.test(e.metric.key)):[];
        const wantsGen=!!generatorPaint||visible.some(e=>e.metric.key.startsWith("generator_"));
        const localKeys=[...new Set([...liveTiles.keys()].filter(k=>!pairedHighlight(k)).concat(summaryLive?.keys||[],visible.map(e=>e.metric.key)).filter(k=>(!pairedHighlight(k)||summaryLive?.keys.includes(k))&&(known.has(k)||(inverter&&INVERTER_LOSSES.has(k))||(battery&&k==="bms_current")||(groups[0]==="grid"&&CURRENT_GRID_REPORTS.has(k)))&&!(groups.includes("generator")&&k.startsWith("generator_"))))];
        const requested=new Set();
        async function readLatest(suffix){
          for(let i=0;i<localKeys.length;i+=24){
            if(!current(cycle)||!list.isConnected)return;
            const keys=localKeys.slice(i,i+24);
            try{const result=(await api("/latest?keys="+keys.join(",")+suffix)).values||{};for(const k of keys){requested.add(k);checkedKeys.add(k);if(Object.hasOwn(result,k))next[k]=result[k];}}catch(_error){for(const k of keys){requested.add(k);checkedKeys.delete(k);}}
          }
        }
        if(sharedRoute){
          const [pair,status]=await Promise.allSettled([fetchParallelDevices(cycle,true,["grid","load","battery"].includes(groups[0])),api("/status")]);
          if(!current(cycle)||!list.isConnected)return;
          const devices=pair.status==="fulfilled"&&Array.isArray(pair.value)?pair.value:[];
          paired=sharedLiveReports(devices,status.status==="fulfilled"&&status.value?.collector_active===true,Date.now(),root.RakursV7Model,context);
          const reference=sharedReferenceDevice(devices);
          nextSite=reference?.device_key===sharedDevice?reference.site_measurement??null:null;
          if(groups[0]==="load"){for(const key of LOAD_COUNTERS)requested.add(key);}
          // Keep source identity: never read a different inverter for a shared node.
          if(reference&&!reference.telemetry_error&&reference.device_key===sharedDevice&&localKeys.length){
            await readLatest("&device="+encodeURIComponent(sharedDevice));
          }
          if(battery&&reference&&!reference.telemetry_error&&reference.device_key===sharedDevice)mergeProjectedReports(next,reference.values,groups,1);
          if(groups[0]==="load"){
            for(const key of LOAD_COUNTERS)delete next[key];
            Object.assign(next,await readLoadCounters(devices));
            if(!current(cycle)||!list.isConnected)return;
          }
        }else{
          if(localKeys.length)await readLatest(pinnedDevice?"&device="+encodeURIComponent(pinnedDevice):"");
          if(wantsGen&&groups.includes("generator")){const devices=await fetchParallelDevices(cycle,true).catch(()=>[]);Object.assign(next,generatorCatalog(devices));}
        }
        if(!current(cycle)||!list.isConnected)return;
        if(inverter){
          for(const k of requested){if(Object.hasOwn(next,k))values[k]=next[k];else delete values[k];}
          if(Date.now()-lastDiagnosticRead>=120000){const d=await diagnosticRead();if(!current(cycle)||!list.isConnected)return;repaintDiagnostics(d);}
        }
        for(const [key,{metric,tile}] of liveTiles)paintHighlight(metric,tile,catalogRecord(key,pairedHighlight(key)?paired[key]:next[key]));
        summaryLive?.paint(next,nextSite);generatorPaint?.(next);
        for(const e of visible){const k=e.metric.key;if(e.row.hidden||technical.hidden)continue;if(pairedHighlight(k)){paintCatalog(e.metric,e.row,paired[k]);continue;}if(requested.has(k)||Object.hasOwn(next,k)||(sharedRoute&&localKeys.includes(k))||(battery&&projectedMetrics[k])||(wantsGen&&k.startsWith("generator_")))paintCatalog(e.metric,e.row,next[k]);}
        if(inverter)identityPaint?.();
        if(battery||inverter)draw();
      }
    }catch(_error){
      if(current(cycle)&&list.isConnected){for(const {metric,tile} of liveTiles.values())paintHighlight(metric,tile,null);if(context)context.snap=null;summaryLive?.paint({});}
    }finally{
      if(current(cycle)&&list.isConnected)root.setTimeout(liveTick,30000);
    }
  }
  if((liveTiles.size||summaryLive||entries.length)&&current(cycle)&&typeof root.setTimeout==="function")root.setTimeout(liveTick,30000);
}
    return Object.freeze({renderGroup:(cycle,groups,title)=>renderGroup(groups,title,cycle)});
  }
  root.RakursEquipmentRoutes=Object.freeze({create,inverterDiagnosticMessages,moduleArchive,cellMillivolts,stampOrder,currentBatteryReport,equipmentFreshness,batteryCatalogState,moduleCatalogState,bmsComparison,sharedLiveReports,sharedReferenceDevice,mergeProjectedReports,extendItems,generatorCatalog,inverterDiagnosticCatalog,equipmentHistorySummary,equipmentSourcePolicy,phaseEvidence,phaseResidual,sitePhaseEvidence,sitePhaseMatrix,siteCurrentEvidence,phaseMagnitudeDeviation});
})(window);


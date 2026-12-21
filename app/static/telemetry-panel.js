/* Routine telemetry + first-run health + diagnostics export panel.
   External file like simple-mode.js: inline code in a src script never
   runs, and CI requires exactly one inline script in index.html.
   Pure render helpers are exposed on window.__monkeybotTelemetryPanel so
   tests can execute them in Node without a browser. */
(function(){
 const byId=function(id){return typeof document!=='undefined'?document.getElementById(id):null};
 const B=function(){return (typeof window!=='undefined'&&window.__monkeybotBridge)||{}};
 const esc=function(v){return String(v==null?'':v).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;').replaceAll("'","&#39;")};

 /* Human labels: raw snake_case keys/codes are for logs and diagnostics,
    not the front door. Raw values stay available in title attributes. */
 const ROUTINE_LABELS={daily_login:'Daily Login',daily_login_rewards:'Daily Login Rewards',
  base_rewards:'Base Rewards',collect_resources:'Collect Resources',
  daily_quest:'Daily Quest',quest_rewards:'Quest Rewards',
  scan_characters:'Scan Characters',gather_resources:'Gather Resources',
  train_ants:'Train Ants',shield:'Shield',alliance_tasks:'Alliance Tasks',
  event_center_sweep:'Event Center Sweep'};
 const FAILURE_LABELS={unknown:'No clear reason recorded',
  routine_reported_failure:'Routine reported a failure',
  lease_expired:'Run lost its slot (timed out)',
  ocr_miss:"Couldn't read the screen",popup_blocked:'Blocked by a popup',
  wait_timeout:'Waited too long for the screen',
  unverified_transition:"Screen didn't change as expected",
  routine_deadline:'Took too long, stopped safely',
  routine_cancelled:'Stopped',stopped:'Stopped',
  adb_timeout:'Emulator connection timed out',
  adb_error:'Emulator connection problem',
  guardian_block:'Held back to protect resources',
  safety_monetization:'Blocked to protect diamonds',
  safety_block:'Blocked for safety',
  entitlement_blocked:'Not included in current membership',
  unknown_routine:'Unknown routine',routine_disabled:'Turned off for this nest',
  unsupported_routine:'Not supported yet',threat_detected:'Stopped: threat detected',
  reserve_floor:'Held back: reserves too low',network_guard:'Network check blocked it',
  character_switch_failed:"Couldn't switch character",
  commander_plan_unavailable:'Plan was unavailable',
  phase_deferral_expired:'Waited too long for its turn',
  poison_task:'Isolated after repeated failures',
  scheduler_item_isolated:'Isolated after repeated failures',
  slot_paused:'Nest paused'};
 const OUTCOME_LABELS={success:'✅ Success',already_done:'✅ Already done',
  already_done_no_claimable:'✅ Already done — nothing to claim',
  transient_failure:"⚠️ Didn't finish (can retry)",
  permanent_failure:"⛔ Failed (needs attention)",timeout:'⚠️ Timed out',
  safety_block:'🛡️ Blocked for safety',stopped:'Stopped',unknown:'—'};
 function titleCase(key){
  return String(key||'').split('_').filter(Boolean).map(function(w){
   const up={adb:'ADB',ocr:'OCR',vip:'VIP',svip:'SVIP',id:'ID'}[w.toLowerCase()];
   return up||(w.charAt(0).toUpperCase()+w.slice(1));
  }).join(' ')||'—';
 }
 function humanizeRoutine(key){return ROUTINE_LABELS[key]||titleCase(key)}
 function humanizeFailure(code){return FAILURE_LABELS[code]||titleCase(code)}
 function humanizeOutcome(outcome){
  if(!outcome)return '—';
  return OUTCOME_LABELS[outcome]||titleCase(outcome);
 }
 function summaryText(routines,health){
  const rows=Array.isArray(routines)?routines:[];
  let runs=0,weighted=0;
  rows.forEach(function(r){
   const w=(r.windows&&r.windows['7d'])||{};
   const n=(r.runs_7d!==undefined?r.runs_7d:w.runs)||0;
   const rate=(r.success_rate_7d!==undefined?r.success_rate_7d:w.success_rate);
   if(n&&rate!==null&&rate!==undefined&&Number.isFinite(Number(rate))){
    runs+=n;weighted+=n*Number(rate);
   }
  });
  const parts=[];
  if(!rows.length||!runs)parts.push('No runs recorded yet');
  else parts.push(rows.length+(rows.length===1?' routine':' routines')+' tracked · '+
   Math.round(weighted/runs*100)+'% success (7d, '+runs+' runs)');
  const checks=(health&&Array.isArray(health.checks))?health.checks:[];
  const fails=checks.filter(function(c){return c.status==='fail'}).length;
  const warns=checks.filter(function(c){return c.status==='warn'}).length;
  if(fails)parts.push('⛔ '+fails+' health '+(fails===1?'problem':'problems'));
  else if(warns)parts.push('⚠️ '+warns+' health '+(warns===1?'warning':'warnings'));
  else if(checks.length)parts.push('✅ Health OK');
  return parts.join(' · ');
 }
 function fmtDuration(ms){
  if(ms===null||ms===undefined||!Number.isFinite(Number(ms)))return '—';
  const s=Math.round(Number(ms)/1000);
  if(s<60)return s+'s';
  return Math.floor(s/60)+'m '+String(s%60).padStart(2,'0')+'s';
 }
 function fmtRate(rate){
  if(rate===null||rate===undefined||!Number.isFinite(Number(rate)))return 'Needs first runs';
  return (Math.round(Number(rate)*1000)/10)+'%';
 }
 function topFailures(breakdown){
  const entries=Object.entries(breakdown||{}).sort(function(a,b){return b[1]-a[1]}).slice(0,3);
  if(!entries.length)return '—';
  return entries.map(function(e){
   return '<span title="Code: '+esc(e[0])+'">'+esc(humanizeFailure(e[0]))+
    ' ×'+esc(e[1])+'</span>';
  }).join(', ');
 }
 function telemetryRowsHtml(routines){
  const rows=Array.isArray(routines)?routines:[];
  if(!rows.length){
   return '<tr><td colspan="6" class="small">No routine runs recorded yet. '+
    'Run a preset once and per-routine success, failure codes, popups and '+
    'durations will appear here.</td></tr>';
  }
  return rows.map(function(r){
   const w=(r.windows&&r.windows['7d'])||{};
   const runs=(r.runs_7d!==undefined?r.runs_7d:w.runs)||0;
   const rate=(r.success_rate_7d!==undefined?r.success_rate_7d:w.success_rate);
   const popups=r.popup_count_30d||0;
   const popupText=popups?popups+' seen · '+fmtRate(r.popup_survival_rate_30d)+' survived':'—';
   const early=runs>0&&runs<5&&rate!==null&&rate!==undefined;
   const rateText=esc(fmtRate(rate))+(early?' so far':'')+
    ' <span class="small">('+runs+(runs===1?' run':' runs')+', 7d'+
    (early?' — too early to judge':'')+')</span>';
   return '<tr><th scope="row" title="'+esc(r.routine_key)+'">'+
    esc(humanizeRoutine(r.routine_key))+'</th>'+
    '<td>'+rateText+'</td>'+
    '<td>'+topFailures(r.failure_code_breakdown_30d)+'</td>'+
    '<td>'+esc(popupText)+'</td>'+
    '<td>'+esc(fmtDuration(r.median_duration_ms))+' <span class="small">median · p95 '+
     esc(fmtDuration(r.p95_duration_ms))+'</span></td>'+
    '<td>'+esc(humanizeOutcome(r.last_outcome))+
    (r.last_failure_code?' <span class="small" title="Code: '+
     esc(r.last_failure_code)+'">('+esc(humanizeFailure(r.last_failure_code))+
     ')</span>':'')+'</td></tr>';
  }).join('');
 }
 function healthRowsHtml(health){
  const checks=(health&&Array.isArray(health.checks))?health.checks:[];
  if(!checks.length){
   return '<li class="small">Health check has not run yet.</li>';
  }
  const icon={ok:'✅',warn:'⚠️',fail:'⛔'};
  return checks.map(function(c){
   return '<li data-health-status="'+esc(c.status)+'"><span aria-hidden="true">'+
    (icon[c.status]||'•')+'</span> <strong>'+esc(c.label)+':</strong> '+
    '<span class="sr-only">'+esc(c.status)+'. </span>'+esc(c.detail)+
    (c.action?' <em>'+esc(c.action)+'</em>':'')+'</li>';
  }).join('');
 }
 function errorHtml(message){
  return '<tr><td colspan="6" class="small" role="alert">Could not load '+
   'telemetry: '+esc(message||'unknown error')+
   '. Your routines are unaffected — try Refresh.</td></tr>';
 }
 let busy=false;
 async function refresh(){
  const body=byId('telemetryRows'),status=byId('telemetryStatus'),
        healthList=byId('firstRunHealthList'),summary=byId('telemetrySummary');
  if(busy||!body||!B().token||typeof B().api!=='function')return;
  busy=true;
  if(status)status.textContent='Checking…';
  try{
   const results=await Promise.allSettled([
    B().api('/api/telemetry/routines'),
    B().api('/api/health/first-run')
   ]);
   if(results[0].status==='fulfilled'){
    const data=results[0].value;
    body.innerHTML=telemetryRowsHtml(Array.isArray(data)?data:(data.routines||[]));
   }else{
    body.innerHTML=errorHtml(results[0].reason&&results[0].reason.message);
   }
   if(healthList){
    healthList.innerHTML=results[1].status==='fulfilled'
     ?healthRowsHtml(results[1].value)
     :'<li class="small" role="alert">Health check unavailable: '+
       esc(results[1].reason&&results[1].reason.message)+'</li>';
   }
   if(summary){
    const routines=results[0].status==='fulfilled'
     ?(Array.isArray(results[0].value)?results[0].value:(results[0].value.routines||[])):[];
    summary.textContent=results[0].status==='fulfilled'||results[1].status==='fulfilled'
     ?summaryText(routines,results[1].status==='fulfilled'?results[1].value:null)
     :'Could not load — open Details to retry';
   }
   if(status)status.textContent='Updated '+new Date().toLocaleTimeString();
  }finally{busy=false}
 }
 async function exportDiagnostics(){
  const btn=byId('exportDiagnostics'),status=byId('telemetryStatus');
  if(!B().token||typeof B().api!=='function')return;
  if(btn)btn.disabled=true;
  try{
   const suffix=B().selectedInstanceId
    ?'?instance_id='+encodeURIComponent(B().selectedInstanceId):'';
   const payload=await B().api('/api/diagnostics/export'+suffix);
   const blob=new Blob([JSON.stringify(payload,null,2)],{type:'application/json'});
   const url=URL.createObjectURL(blob);
   const a=document.createElement('a');
   a.href=url;a.download='monkeybot-diagnostics.json';
   document.body.appendChild(a);a.click();a.remove();
   setTimeout(function(){URL.revokeObjectURL(url)},1000);
   if(status)status.textContent='Diagnostics downloaded — secrets are scrubbed; safe to share for help.';
  }catch(e){
   if(status)status.textContent='Diagnostics export failed: '+e.message;
  }finally{if(btn)btn.disabled=false}
 }
 function bind(){
  const refreshBtn=byId('telemetryRefresh');
  if(refreshBtn&&!refreshBtn.dataset.bound){
   refreshBtn.dataset.bound='1';refreshBtn.addEventListener('click',refresh);
  }
  const exportBtn=byId('exportDiagnostics');
  if(exportBtn&&!exportBtn.dataset.bound){
   exportBtn.dataset.bound='1';exportBtn.addEventListener('click',exportDiagnostics);
  }
 }
 if(typeof document!=='undefined'){
  bind();
  refresh();
  setInterval(function(){
   const shell=byId('appShell');
   if(shell&&shell.classList.contains('hidden'))return;
   if(typeof document!=='undefined'&&document.hidden)return;
   refresh();
  },60000);
 }
 const api={fmtDuration:fmtDuration,fmtRate:fmtRate,topFailures:topFailures,
  humanizeRoutine:humanizeRoutine,humanizeFailure:humanizeFailure,
  humanizeOutcome:humanizeOutcome,summaryText:summaryText,
  telemetryRowsHtml:telemetryRowsHtml,healthRowsHtml:healthRowsHtml,
  errorHtml:errorHtml,refresh:refresh,exportDiagnostics:exportDiagnostics};
 if(typeof window!=='undefined')window.__monkeybotTelemetryPanel=api;
 if(typeof module!=='undefined'&&module.exports)module.exports=api;
})();

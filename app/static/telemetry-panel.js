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
  train_ants:'Train Ants',deep_tally_scan:'Deep Tally Scan',shield:'Shield',alliance_tasks:'Alliance Tasks',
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
   runs+(runs===1?' run':' runs')+' this week · tap Show results for the numbers');
  const checks=(health&&Array.isArray(health.checks))?health.checks:[];
  const fails=checks.filter(function(c){return c.status==='fail'}).length;
  const warns=checks.filter(function(c){return c.status==='warn'}).length;
  const firstBad=checks.find(function(c){return c.status!=='ok'});
  const badDetail=firstBad?(' — '+(firstBad.label||firstBad.id)+': '+
   String(firstBad.detail||'').trim()+
   (firstBad.action?' '+String(firstBad.action).trim():'')):'';
  if(fails)parts.push('⛔ '+fails+' health '+(fails===1?'problem':'problems')+badDetail);
  else if(warns)parts.push('⚠️ '+warns+' health '+(warns===1?'warning':'warnings')+badDetail);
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

 /* --- Top page (approved preview): compact KPI cards, pure-SVG donut,
    per-routine mini bars best-first, health chips. Presentation only:
    same /api/telemetry/routines + /api/health/first-run payloads, and
    the full table/health list/diagnostics stay in collapsed Details.
    No raw snake_case keys/codes anywhere in this default view. --- */
 function routineWindow(r){
  const w=(r&&r.windows&&r.windows['7d'])||{};
  const runs=Number(r&&r.runs_7d!==undefined?r.runs_7d:w.runs)||0;
  const rate=(r&&r.success_rate_7d!==undefined?r.success_rate_7d:w.success_rate);
  let successes=(w.successes!==undefined&&w.successes!==null)?Number(w.successes):null;
  if(successes===null||!Number.isFinite(successes)){
   successes=(runs&&rate!==null&&rate!==undefined&&Number.isFinite(Number(rate)))
    ?Math.round(Number(rate)*runs):0;
  }
  return {runs:runs,successes:Math.max(0,Math.min(runs,successes)),
   rate:(rate===null||rate===undefined||!Number.isFinite(Number(rate)))
    ?null:Number(rate)};
 }
 function topPageStats(routines,health){
  const rows=Array.isArray(routines)?routines:[];
  let runs=0,successes=0;
  rows.forEach(function(r){const w=routineWindow(r);runs+=w.runs;successes+=w.successes});
  const checks=(health&&Array.isArray(health.checks))?health.checks:[];
  const warns=checks.filter(function(c){return c.status==='warn'}).length;
  const fails=checks.filter(function(c){return c.status==='fail'}).length;
  return {routinesTracked:rows.length,runs7d:runs,successes7d:successes,
   successPct:runs?Math.round(successes/runs*100):null,
   healthWarnings:warns+fails,healthProblems:fails,checks:checks};
 }
 function fmtInt(n){return Number(n||0).toLocaleString('en-US')}
 function kpiHtml(stats){
  const warnCheck=stats.checks.find(function(c){return c.status!=='ok'});
  const warnLabel=stats.healthWarnings
   ?'Health '+(stats.healthProblems?'problem':'warning')+
    (stats.healthWarnings===1&&warnCheck?' · '+chipLabel(warnCheck).split(' ')[0].toLowerCase():'s')
   :'Health warnings';
  const card=function(value,label,cls){
   return '<div class="tp-kpi'+(cls?' '+cls:'')+'"><div class="tp-kpi-n">'+
    esc(value)+'</div><div class="tp-kpi-l">'+esc(label)+'</div></div>';
  };
  return '<div class="tp-kpis">'+
   card(fmtInt(stats.routinesTracked),'Routines tracked')+
   card(fmtInt(stats.runs7d),'Runs · last 7 days')+
   card(fmtInt(stats.successes7d),'Successful runs')+
   card(stats.healthWarnings?stats.healthWarnings+' ⚠':'0',warnLabel,
    stats.healthWarnings?'tp-warn':'')+'</div>';
 }
 function donutHtml(stats){
  const pct=stats.successPct===null?0:stats.successPct;
  const tone=!stats.runs7d?'tp-arc-none':pct>=80?'tp-arc-good':pct>0?'tp-arc-mid':'tp-arc-low';
  const big=stats.successPct===null?'—':pct+'%';
  const note=!stats.runs7d?'No runs recorded yet — run a preset once and proof appears here.'
   :(stats.runs7d<50?'Too early to judge most routines — small sample.'
    :'Measured from real runs on this PC.');
  return '<div class="tp-donutwrap">'+
   '<div class="tp-donutbox"><svg class="tp-donut" viewBox="0 0 100 100" role="img" aria-label="'+
   esc(stats.successPct===null?'No success rate yet':pct+' percent success')+'">'+
   '<circle class="tp-track" cx="50" cy="50" r="42" pathLength="100"/>'+
   '<circle class="tp-arc '+tone+'" cx="50" cy="50" r="42" pathLength="100" '+
   'stroke-dasharray="'+pct+' '+(100-pct)+'"/></svg>'+
   '<div class="tp-donut-center">'+esc(big)+'</div></div>'+
   '<div><div class="tp-big">'+esc(big)+'</div><div class="tp-muted">success · 7 days<br>'+
   esc(fmtInt(stats.successes7d))+' of '+esc(fmtInt(stats.runs7d))+' runs finished<br><br>'+
   esc(note)+'</div></div></div>';
 }
 function routineBarsHtml(routines){
  const rows=(Array.isArray(routines)?routines:[]).map(function(r){
   const w=routineWindow(r);
   return {label:humanizeRoutine(r.routine_key),runs:w.runs,rate:w.rate};
  }).sort(function(a,b){
   const ra=a.rate===null?-1:a.rate,rb=b.rate===null?-1:b.rate;
   return rb-ra||b.runs-a.runs||a.label.localeCompare(b.label);
  });
  if(!rows.length)return '<p class="tp-muted">No routine runs recorded yet.</p>';
  /* Preview showed 8 routines; live can track far more. Cap the bars so
     expanding results never becomes a page of its own -- the full table
     in Details below still lists every routine. */
  const shown=rows.slice(0,8),hidden=rows.length-shown.length;
  return shown.map(function(r){
   const pct=r.rate===null?null:Math.round(r.rate*100);
   const width=pct===null||!r.runs?0:Math.max(pct,2);
   const tone=pct===null?'':pct>=80?'tp-good':pct>0?'tp-mid':'tp-low';
   return '<div class="tp-routine"><div>'+esc(r.label)+'</div>'+
    '<div class="tp-bar" role="img" aria-label="'+esc(r.label)+' '+
    esc(pct===null?'needs first runs':pct+' percent')+'"><i class="'+tone+
    '" style="width:'+width+'%"></i></div>'+
    '<div class="tp-pct">'+esc(pct===null?'—':pct+'%')+'<small>'+
    esc(fmtInt(r.runs))+(r.runs===1?' run':' runs')+'</small></div></div>';
  }).join('')+(hidden?'<p class="tp-muted">+ '+hidden+' more routine'+
   (hidden===1?'':'s')+' in Details below.</p>':'');
 }
 function chipLabel(check){
  const detail=String((check&&check.detail)||'');
  if(check.id==='database')return 'Database';
  if(check.id==='adb')return 'ADB';
  if(check.id==='ocr')return check.status==='ok'?'OCR ready':'OCR';
  if(check.id==='emulator'){
   const m=detail.match(/(\d+)\s+of\s+(\d+)/);
   return m?'Emulator '+m[1]+'/'+m[2]:'Emulator';
  }
  if(check.id==='ram'){
   const nums=detail.match(/[\d,]+(?=\s*MB)/g)||[];
   if(nums.length>=2)return 'Memory '+fmtInt(nums[0].replaceAll(',',''))+
    ' / '+fmtInt(nums[1].replaceAll(',',''))+' MB';
   if(nums.length===1)return 'Memory '+fmtInt(nums[0].replaceAll(',',''))+' MB';
   return 'Memory';
  }
  return titleCase(check.id||check.label||'Check');
 }
 function healthChipsHtml(health){
  const checks=(health&&Array.isArray(health.checks))?health.checks:[];
  if(!checks.length)return '<span class="tp-chip">Health check has not run yet</span>';
  const icon={ok:'✓',warn:'⚠',fail:'⛔'};
  return checks.map(function(c){
   const title=[c.detail,c.action].filter(Boolean).join(' ');
   return '<span class="tp-chip tp-chip-'+esc(c.status||'warn')+'" title="'+
    esc(title)+'">'+esc(icon[c.status]||'•')+' '+esc(chipLabel(c))+'</span>';
  }).join('');
 }
 function healthGuidanceHtml(health){
  const checks=(health&&Array.isArray(health.checks))?health.checks:[];
  const bad=checks.filter(function(c){return c.status!=='ok'&&c.action});
  if(!bad.length)return '';
  return '<p class="tp-note">⚠ '+bad.map(function(c){
   return '<strong>'+esc(c.label||c.id)+':</strong> '+esc(c.detail||'')+
    (c.action?' <em>'+esc(c.action)+'</em>':'')}).join(' ')+
   ' Shield protection is never gated.</p>';
 }
 function topPageHtml(routines,health){
  const stats=topPageStats(routines,health);
  return kpiHtml(stats)+'<div class="tp-grid">'+
   '<section class="tp-card"><div class="tp-eyebrow">Proof, not promises</div>'+
   donutHtml(stats)+'<div class="tp-health">'+healthChipsHtml(health)+'</div>'+
   healthGuidanceHtml(health)+'</section>'+
   '<section class="tp-card"><div class="tp-eyebrow">Per-routine results · 7 days</div>'+
   routineBarsHtml(routines)+'</section></div>';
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
  if(busy||!body||typeof B().api!=='function')return;
  if(!B().token){
   // Never leave the chip on "Checking…" forever: without a session the
   // results cannot load, and that is a sign-in state, not a loading one.
   if(summary)summary.textContent='Sign in to load routine results';
   if(status)status.textContent='Waiting for sign-in';
   return;
  }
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
   const topPage=byId('telemetryTopPage');
   if(topPage){
    const routines=results[0].status==='fulfilled'
     ?(Array.isArray(results[0].value)?results[0].value:(results[0].value.routines||[])):[];
    topPage.innerHTML=(results[0].status==='fulfilled'||results[1].status==='fulfilled')
     ?topPageHtml(routines,results[1].status==='fulfilled'?results[1].value:null)
     :'<p class="tp-muted" role="alert">Could not load results — your routines are unaffected. Open Details to retry.</p>';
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
  const panel=byId('telemetryPanel'),toggle=byId('telemetryToggle');
  if(panel&&toggle&&!panel.dataset.toggleBound){
   panel.dataset.toggleBound='1';
   const sync=function(){toggle.textContent=panel.open?'Hide results \u25b4':'Show results \u25be'};
   panel.addEventListener('toggle',sync);sync();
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
  errorHtml:errorHtml,topPageStats:topPageStats,kpiHtml:kpiHtml,
  donutHtml:donutHtml,routineBarsHtml:routineBarsHtml,chipLabel:chipLabel,
  healthChipsHtml:healthChipsHtml,healthGuidanceHtml:healthGuidanceHtml,
  topPageHtml:topPageHtml,refresh:refresh,exportDiagnostics:exportDiagnostics};
 if(typeof window!=='undefined')window.__monkeybotTelemetryPanel=api;
 if(typeof module!=='undefined'&&module.exports)module.exports=api;
})();

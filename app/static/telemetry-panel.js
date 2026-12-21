/* Routine telemetry + first-run health + diagnostics export panel.
   External file like simple-mode.js: inline code in a src script never
   runs, and CI requires exactly one inline script in index.html.
   Pure render helpers are exposed on window.__monkeybotTelemetryPanel so
   tests can execute them in Node without a browser. */
(function(){
 const byId=function(id){return typeof document!=='undefined'?document.getElementById(id):null};
 const B=function(){return (typeof window!=='undefined'&&window.__monkeybotBridge)||{}};
 const esc=function(v){return String(v==null?'':v).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;').replaceAll("'","&#39;")};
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
  return entries.map(function(e){return e[0]+' ×'+e[1]}).join(', ');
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
   const last=r.last_outcome?String(r.last_outcome).replaceAll('_',' '):'—';
   return '<tr><th scope="row">'+esc(r.routine_key)+'</th>'+
    '<td>'+esc(fmtRate(rate))+' <span class="small">('+runs+' runs, 7d)</span></td>'+
    '<td>'+esc(topFailures(r.failure_code_breakdown_30d))+'</td>'+
    '<td>'+esc(popupText)+'</td>'+
    '<td>'+esc(fmtDuration(r.median_duration_ms))+' <span class="small">median · p95 '+
     esc(fmtDuration(r.p95_duration_ms))+'</span></td>'+
    '<td>'+esc(last)+(r.last_failure_code?' <span class="small">('+esc(r.last_failure_code)+')</span>':'')+'</td></tr>';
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
        healthList=byId('firstRunHealthList');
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
  telemetryRowsHtml:telemetryRowsHtml,healthRowsHtml:healthRowsHtml,
  errorHtml:errorHtml,refresh:refresh,exportDiagnostics:exportDiagnostics};
 if(typeof window!=='undefined')window.__monkeybotTelemetryPanel=api;
 if(typeof module!=='undefined'&&module.exports)module.exports=api;
})();

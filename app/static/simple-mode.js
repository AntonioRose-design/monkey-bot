/* Simple Mode + onboarding. External file: inline code in a src script never
   runs (PR #155 bug), and CI requires exactly one inline script in index.html. */
(function(){
 const MODE_KEY='monkeybot.uiMode',SKIP_KEY='monkeybot.onboardingSkipped',PRESET_KEY='monkeybot.simplePreset';
 const store={get:function(k){try{return localStorage.getItem(k)}catch(e){return null}},set:function(k,v){try{localStorage.setItem(k,v)}catch(e){}}};
 const byId=function(id){return document.getElementById(id)};
 const esc=function(v){return String(v==null?'':v).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;').replaceAll("'","&#39;")};
 const B=function(){return window.__monkeybotBridge||{}};
 let userChoseMode=!!store.get(MODE_KEY);let defaultLatched=false;
 let simpleStats=null,statsBusy=false;
 function scannedCount(){const fleet=new Set((B().instances||[]).map(function(i){return i.id}));return Object.entries(B().characterRosterByInstance||{}).reduce(function(n,e){return n+(fleet.has(e[0])?((e[1]&&e[1].length)||0):0)},0)}
 function enabledCount(){const pr=B().profile;return pr&&pr.routines?pr.routines.filter(function(r){return r.enabled}).length:0}
 function runningCount(){return (B().instances||[]).filter(function(i){return typeof B().isRunning==='function'?B().isRunning(i):String(i.status||'').toLowerCase()==='running'}).length}
 function decideDefault(){
  if(userChoseMode)return store.get(MODE_KEY)==='simple';
  // New install: no scanned characters and no routines enabled yet -> Simple.
  // Existing configured users keep the Advanced deck they know.
  return scannedCount()===0&&enabledCount()===0;
 }
 function applyMode(simple){
  document.body.classList.toggle('simple-mode',!!simple);
  const btn=byId('uiModeToggle');
  if(btn){btn.textContent=simple?'Advanced Mode':'Simple Mode';btn.setAttribute('aria-pressed',simple?'true':'false')}
  renderSimple();
 }
 function setMode(simple){userChoseMode=true;store.set(MODE_KEY,simple?'simple':'advanced');applyMode(simple)}
 async function refreshStats(){
  if(statsBusy||!B().token||typeof B().api!=='function')return;statsBusy=true;
  try{const data=await B().api('/api/telemetry/routines');const rows=Array.isArray(data)?data:(data.routines||[]);
   let runs=0,ok=0;rows.forEach(function(r){const w=r.windows&&r.windows['7d']?r.windows['7d']:r;const n=w.runs_7d||w.runs||0;const rate=w.success_rate_7d!==undefined?w.success_rate_7d:w.success_rate;if(n&&rate!==null&&rate!==undefined){runs+=n;ok+=rate*n}});
   simpleStats=runs?Math.round(1000*ok/runs)/10:null;
  }catch(e){simpleStats=null}finally{statsBusy=false}
 }
 function step(done,title,body,actionLabel,action){
  return '<div class="onboard-step'+(done?' done':'')+'"><span class="step-state">'+(done?'✓':'○')+'</span><h3>'+esc(title)+'</h3><p>'+esc(body)+'</p>'+(done?'<span class="small">Done</span>':actionLabel?'<button type="button" class="primary" data-onboard="'+action+'">'+esc(actionLabel)+'</button>':'<span class="small">Use Start below</span>')+'</div>';
 }
 function renderSimple(){try{renderSimpleInner()}catch(e){if(window.console)console.warn('Simple Mode render',e)}}
 function renderSimpleInner(){
  if(!document.body.classList.contains('simple-mode'))return;
  const running=runningCount(),on=enabledCount(),scanned=scannedCount();
  const profile=B().profile,rotationStatus=B().rotationStatus;const selected=(B().instances||[]).find(function(i){return i.id===B().selectedInstanceId});
  byId('simpleRunning').textContent=running;
  byId('simpleBotActive').textContent=byId('fleetBots')?byId('fleetBots').textContent:'—';
  byId('simpleRoutinesOn').textContent=profile?on+' / '+profile.routines.length:'—';
  byId('simpleSuccess').textContent=simpleStats===null?'Needs first runs':simpleStats+'%';
  byId('simpleNest').textContent=selected?(selected.name||selected.label||'Selected nest'):'None yet';
  byId('simpleHeadline').textContent=rotationStatus&&rotationStatus.active?'MonkeyBot is running':(running?'Ready — '+running+' emulator'+(running===1?'':'s')+' running':'Connect an emulator to begin');
  const skipped=store.get(SKIP_KEY)==='true';
  const presetChosen=!!store.get(PRESET_KEY);
  const allDone=running>0&&scanned>0&&presetChosen&&on>0;
  byId('onboardingCard').style.display=(skipped||allDone)?'none':'';
  byId('onboardingSteps').innerHTML=
   step(running>0,'1. Connect emulator',running?running+' running.':'Launch LDPlayer or connect a device, then scan the host.','Scan host','scan')+
   step(scanned>0,'2. Scan Characters',scanned?scanned+' characters discovered.':'Run Scan Characters to discover characters on the selected nest.','Scan Characters','characters')+
   step(presetChosen,'3. Pick a preset',presetChosen?'Preset applied. Change it any time below.':'Daily Farm is the safe starting point.','Use Daily Farm','preset')+
   step(on>0,'4. Routines on',on?on+' routines enabled.':'A preset turns on recommended routines for you.','Use Daily Farm','preset')+
   step(!!(rotationStatus&&rotationStatus.active),'5. Start','Press the big Start button below and watch the live mirror. Pause or stop any time.','','');
  document.querySelectorAll('[data-simple-preset]').forEach(function(b){b.setAttribute('aria-pressed',b.dataset.simplePreset===store.get(PRESET_KEY)?'true':'false')});
  // Friendlier status language in simple mode
  document.querySelectorAll('[data-routine-status]').forEach(function(pill){
   if(pill.textContent.trim()==='Not tested')pill.textContent='Needs first run';
  });
 }
 async function applySimplePreset(presetId){
  if(!B().profile||!B().selectedInstanceId||typeof B().api!=='function'){byId('simpleStatus').textContent='Select a running nest first, then pick a preset.';return}
  try{
   B().profile=await B().api('/api/routines/presets/apply',{method:'POST',body:JSON.stringify({instance_id:B().selectedInstanceId,preset_id:presetId})});
   store.set(PRESET_KEY,presetId);
   if(typeof B().renderRoutines==='function')B().renderRoutines();
   byId('simpleStatus').textContent='Preset applied. Press Start when ready.';
  }catch(e){byId('simpleStatus').textContent='Preset failed: '+e.message}
  renderSimple();
 }
 function bind(){
  const btn=byId('uiModeToggle');if(btn&&!btn.dataset.bound){btn.dataset.bound='1';btn.addEventListener('click',function(){setMode(!document.body.classList.contains('simple-mode'))})}
  const skip=byId('onboardingSkip');if(skip)skip.addEventListener('click',function(){store.set(SKIP_KEY,'true');renderSimple()});
  document.querySelectorAll('[data-simple-preset]').forEach(function(b){b.addEventListener('click',function(){applySimplePreset(b.dataset.simplePreset)})});
  (byId('simpleStart')||{addEventListener:function(){}}).addEventListener('click',function(){const t=byId('startRotation');if(t)t.click()});
  (byId('simplePause')||{addEventListener:function(){}}).addEventListener('click',function(){const t=byId('pauseRotation');if(t)t.click()});
  (byId('simpleStop')||{addEventListener:function(){}}).addEventListener('click',function(){const t=byId('stopRotation');if(t)t.click()});
  (byId('onboardingSteps')||{addEventListener:function(){}}).addEventListener('click',function(ev){
   const b=ev.target.closest('[data-onboard]');if(!b)return;const a=b.dataset.onboard;
   if(a==='scan'){const t=byId('scanFleet');if(t)t.click()}
   else if(a==='characters'){const t=byId('scanAllCharacters');if(t)t.click()}
   else if(a==='preset'){applySimplePreset('standard_daily_farm')}
   else if(a==='start'){const t=byId('startRotation');if(t)t.click()}
  });
 }
 bind();
 const readyAtLoad=!!B().profile||(B().instances||[]).length>0;
 if(readyAtLoad&&!userChoseMode)defaultLatched=true;
 applyMode(userChoseMode||readyAtLoad?decideDefault():true);
 setInterval(function(){
  const shell=byId('appShell');if(shell&&shell.classList.contains('hidden'))return;
  if(userChoseMode||defaultLatched){renderSimple();return}
  const ready=!!B().profile||(B().instances||[]).length>0;
  if(ready){defaultLatched=true;applyMode(decideDefault())}else renderSimple();
 },3000);
 setInterval(refreshStats,30000);refreshStats();
 window.__monkeybotSimpleMode={setMode:setMode,render:renderSimple};
})();

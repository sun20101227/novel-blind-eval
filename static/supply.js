App.mount(ctx=>{
  const { $, api, document, header, poll, pollStatus, toast, signal, on }=ctx;
  if(typeof LongTasks!=='undefined')LongTasks.setup(ctx);
  header(location.pathname);
  if(typeof WorkspaceInventory!=='undefined')WorkspaceInventory.setup(ctx);
  if(typeof RecoveryDiagnostics!=='undefined')RecoveryDiagnostics.mount({$,api,document,poll,pollStatus,on,signal});
  const main=$('[data-studio]');let catalogue=null,overview=null,batches=[],scheduleData=null,busy=false,jobData=[],visibleJobs=20,previewSignature=null,limitsData={};
  const states={running:'执行中',finished:'已完成',failed:'需要处理',interrupted:'已中断',paused:'已暂停',waiting:'等待处理',satisfied:'目标已检查',cancelled:'已取消'};
  const when=s=>s?new Date(s).toLocaleString():'—';
  const dialog=document.createElement('dialog');dialog.className='auto-dialog';dialog.setAttribute('aria-labelledby','autoTitle');main.append(dialog);
  const sync=document.createElement('p');sync.className='meta';sync.setAttribute('role','status');$('#jobs').before(sync);
  const more=document.createElement('button');more.className='ghost';more.textContent='显示更多任务';more.hidden=true;$('#jobs').after(more);
  const stepLimits=new Map();
  const limitNumber=value=>Number.isFinite(Number(value))?Number(value).toLocaleString():'—';
  const jobEvents=j=>(j.events||[]).slice(-4).map(e=>`<p class="meta">${esc(e.timestamp||'')} · ${esc(e.operation||'事件')}${e.stage?' · 阶段 '+esc(e.stage):''}${e.error_id?' · 错误 '+esc(e.error_id):''}</p>`).join('');
  function renderLimits(){
    const el=$('#orchestrationLimits');if(!el)return;
    const paused=limitsData.paused||limitsData.draining;
    const pool=limitsData.background||{};
    el.className='meta'+(paused?' note warn':'');
    el.textContent=paused
      ? '后台任务已暂停：新模型调用不会启动，已保存步骤可恢复。'
      : `后台任务运行中 · 并发 ${limitNumber(limitsData.llm_concurrency)} · 任务 ${limitNumber(limitsData.background_max_jobs)} · 排队 ${limitNumber(limitsData.background_queue_limit)} · 当前 ${limitNumber(pool.active)}/${limitNumber(pool.workers)}`;
    if(limitsData.background_max_tokens)el.textContent+=` · 单任务 token 上限 ${limitNumber(limitsData.background_max_tokens)}`;
  }
  const stepsHTML=j=>{const count=stepLimits.get(String(j.id))||100;return j.steps.slice(0,count).map(s=>`<p class="meta">情境 ${s.premise_id} · ${esc(s.stage)} · ${when(s.created_at)}</p>`).join('')+(j.steps.length>count?`<button class="ghost" data-more-steps="${j.id}">显示更多步骤（${count}/${j.steps.length}）</button>`:'');};
  on(more,'click',()=>{visibleJobs+=20;renderJobs();});
  on($('#jobs'),'toggle',e=>{const d=e.target;if(d.matches?.('details[data-job-detail]')&&d.open){const job=jobData.find(j=>String(j.id)===d.dataset.jobDetail);if(job)d.querySelector('[data-steps]').innerHTML=stepsHTML(job);}},{capture:true});
  on($('#jobs'),'click',e=>{const b=e.target.closest('[data-more-steps]');if(!b)return;const id=b.dataset.moreSteps;stepLimits.set(id,(stepLimits.get(id)||100)+100);const job=jobData.find(j=>String(j.id)===id);if(job)b.closest('[data-steps]').innerHTML=stepsHTML(job);});
  function renderJobs(){
    const expanded=new Set([...main.querySelectorAll('details[data-job-detail][open]')].map(d=>d.dataset.jobDetail));
    App.motion.patch($('#jobs'),jobData.slice(0,visibleJobs).map(j=>`<article class="job-row" data-motion-key="job-${j.id}"><div class="job-title"><h3>任务 #${j.id} · ${esc(j.scheme_name||'小说导入')}${j.model?' · '+esc(j.model):''}</h3><span class="pill">${states[j.status]||esc(j.status)}</span></div><p class="meta">完成 ${j.done}/${j.total} · 未完成 ${j.failed} · 请求 ${j.calls||0} 次 · 已报告 token ${j.tokens||0}${limitsData.background_max_tokens?` / ${limitNumber(limitsData.background_max_tokens)}`:''}${j.usage_unknown?'（部分用量未知）':''}</p>${j.model_version||j.prompt_version?`<p class="meta">模型版本 ${esc(j.model_version||'legacy')} · 提示词版本 ${esc(j.prompt_version||'未记录')}</p>`:''}${Object.keys(j.failures||{}).length?`<p class="meta">${Object.entries(j.failures).map(([k,n])=>esc(({truncated:'截断',blocked:'拦截',empty:'空回复',uncertain:'结果未确认',failed:'服务错误'}[k]||k)+' '+n)).join(' · ')}</p>`:''}<p class="status">${esc(j.message||'')}</p>${j.events?.length?`<details><summary>最近事件（${j.events.length}）</summary>${jobEvents(j)}</details>`:''}${typeof RecoveryDiagnostics!=='undefined'?RecoveryDiagnostics.render(j):''}${j.live?.text?`<details data-key="live" open><summary>${esc(j.live.stage||'实时预览')} · 尚未确认保存</summary><pre class="job-output" data-motion-live>${esc(j.live.text)}</pre></details>`:''}${j.steps?.length?`<details data-job-detail="${j.id}" ${expanded.has(String(j.id))?'open':''}><summary>已保存 ${j.steps.length} 个步骤（可恢复）</summary><div data-steps>${expanded.has(String(j.id))?stepsHTML(j):''}</div></details>`:''}<div class="studio-actions">${j.status==='running'?`<button class="ghost" data-cancel-job="${j.id}">取消本轮</button>`:j.status!=='finished'?`<button class="ghost" data-resume-job="${j.id}">确认并恢复</button>`:''}</div></article>`).join('')||'<p class="empty-state">还没有任务。从“全自动写小说”创建第一轮供稿。</p>');
    more.hidden=jobData.length<=visibleJobs;
  }
  async function loadTasks(){
    const renderSchedules=schedules=>{
      if(signal.aborted||dialog.open||busy)return;
      scheduleData=schedules;
      App.motion.patch($('#schedules'),schedules.schedules.map(s=>`<article class="job-row" data-motion-key="schedule-${s.id}"><div class="job-title"><h3>${esc(s.name)}</h3><span class="pill">${s.enabled?'已启用':'已暂停'}</span></div><p class="meta">${s.spec.start}—${s.spec.end} · UTC${s.spec.utc_offset>=0?'+':''}${s.spec.utc_offset/60} · 每情境每方案 ${s.spec.samples} 篇 · 窗口上限 ${s.spec.call_limit} 次</p><p class="meta">${s.next_window?(s.next_window.active?'当前窗口':'下次开始')+'：'+when(s.next_window.start):'启用后按设定时段运行'}</p><div class="studio-actions"><button class="ghost" data-toggle-schedule="${s.id}" data-enabled="${!s.enabled}">${s.enabled?'暂停':'启用'}</button><button class="ghost" data-edit-schedule="${s.id}">编辑计划</button></div></article>`).join('')||'<p class="empty-state">尚未启用自动计划。你可以先立即生成一次。</p>');
      if($('#windows'))App.motion.patch($('#windows'),schedules.runs.map(r=>`<div class="job-row" data-motion-key="window-${r.id}"><strong>${r.manual?'立即运行':'计划窗口'} · ${when(r.window_start)}</strong><p class="meta">${states[r.status]||esc(r.status)} · ${r.calls} 次请求</p><p>${esc(r.message||'')}</p>${r.status!=='cancelled'?`<button class="ghost" data-cancel-window="${r.id}">取消本轮</button>`:''}</div>`).join('')||'<p class="meta">运行后显示每轮调用量与状态。</p>');
    };
    const loadJobs=api('/api/admin/jobs').then(tasks=>{
      if(signal.aborted||dialog.open||busy)return;
      jobData=tasks.jobs;limitsData=tasks.limits||{};renderLimits();renderJobs();
    });
    const loadSchedule=api('/api/admin/generation-schedules').then(renderSchedules);
    const results=await Promise.allSettled([loadJobs,loadSchedule]);
    const failed=results.find(result=>result.status==='rejected');
    if(failed)throw failed.reason;
  }
  async function open(schedule=null){
    [catalogue,overview,{batches}]=await Promise.all([api('/api/admin/model-groups'),api('/api/admin/overview'),api('/api/admin/batches')]);
    const s=schedule?.spec||{scope:'ordinary',samples:1,call_limit:100,utc_offset:480,weekdays:[0,1,2,3,4,5,6],variant_ids:[],profile_ids:[],premise_ids:[]};
    previewSignature=null;
    dialog.dataset.scheduleId=schedule?.id||'';
    dialog.innerHTML=`<form method="dialog"><button class="ghost dialog-close">关闭</button></form><h2 id="autoTitle">设置补缺与定时供稿</h2><p class="meta">为已有情境补足文章，达到目标后停止。若要根据读者反馈改写提示词，请使用<a href="/automation">文本学习与迭代</a>。</p><ol class="workflow-steps"><li>范围</li><li>模型</li><li>数量与预算</li><li>预览</li><li>启用</li></ol><div data-unsaved><label class="f"><span>计划名称</span><input type="text" id="autoName" maxlength="80" value="${esc(schedule?.name||'自动盲测供稿')}"></label><h3>1 · 选择任务范围</h3><label class="f"><span>内容范围</span><select id="autoScope">${[['ordinary','全部普通情境（自动纳入新增情境）'],['selected','指定普通情境'],['batch','指定实验的当前阶段']].map(([k,n])=>`<option value="${k}" ${s.scope===k?'selected':''}>${n}</option>`).join('')}</select></label><label class="f" data-for-scope="batch"><span>实验批次</span><select id="autoBatch">${batches.filter(b=>b.status!=='revealed').map(b=>`<option value="${b.id}" ${s.batch_id===b.id?'selected':''}>${esc(b.name)} · ${esc(b.experiment_type)}</option>`).join('')}</select><small>方案与阶段由实验固定，计划不会自动冻结候选或开放留出集。</small></label>
      <fieldset data-ordinary><legend>已审核写法／方案</legend><div class="choice-list">${overview.variants.filter(v=>v.kind==='prompt'&&v.status==='approved'&&v.workflow!=='reviewed').map(v=>`<label><input type="checkbox" data-variant value="${v.id}" ${s.variant_ids.includes(v.id)?'checked':''}>${esc(v.name)}</label>`).join('')||'<p>请先在内容管理添加写法。</p>'}</div></fieldset>
      <fieldset data-ordinary><legend>2 · 选择模型（可多选）</legend><p class="meta">选中模型与写法逐一组合。编辑已有方案时可不选，继续使用方案原有模型。</p><div class="choice-list">${catalogue.profiles.filter(p=>p.available).map(p=>`<label><input type="checkbox" data-profile value="${p.id}" ${s.profile_ids.includes(p.id)?'checked':''}>${esc(p.name)} · ${esc(catalogue.groups.find(g=>g.id===p.group_id)?.name||'')}</label>`).join('')||'<a href="/settings#model">先到模型服务添加分组并选择模型</a>'}</div></fieldset>
      <fieldset data-for-scope="selected"><legend>指定情境</legend><div class="choice-list">${overview.premises.filter(p=>p.active).map(p=>`<label><input type="checkbox" data-premise value="${p.id}" ${s.premise_ids.includes(p.id)?'checked':''}>${esc(p.text)}</label>`).join('')}</div></fieldset>
      <h3>3 · 数量与预算上限</h3><p class="meta">只补未完成部分；预算包括重试，耗尽后暂停。补缺不会重复生成已经达标的文章。</p><div class="settings-grid"><label class="f"><span>每情境每方案目标篇数</span><input id="autoSamples" type="number" min="1" max="5" value="${s.samples}"></label><label class="f"><span>每窗口调用上限（含重试）</span><input id="autoLimit" type="number" min="1" max="10000" value="${s.call_limit}"></label></div>
      <details ${schedule?'open':''}><summary>计划生成：设置运行窗口</summary><p class="meta">按固定时差运行。结束后停止新步骤，当前步骤保存后等待下个时段；过期窗口不补跑。</p><div class="settings-grid"><label class="f"><span>开始时间</span><input id="autoStart" type="time" value="${s.start||''}"></label><label class="f"><span>结束时间（可跨午夜）</span><input id="autoEnd" type="time" value="${s.end||''}"></label><label class="f"><span>UTC 时差（小时）</span><input id="autoOffset" type="number" step="0.25" min="-12" max="14" value="${s.utc_offset/60}"></label></div><div class="auto-days">${['一','二','三','四','五','六','日'].map((d,i)=>`<label><input type="checkbox" data-day value="${i}" ${s.weekdays.includes(i)?'checked':''}> 周${d}</label>`).join('')}</div></details></div>
      <div id="autoPreview" class="auto-preview" hidden></div><p id="autoStatus" class="status" role="status"></p><div class="studio-actions"><button class="ghost" data-auto-preview>预览篇数与调用量</button><button class="ghost" data-create-schemes>只创建评测方案</button><button class="solid" data-auto-run disabled>确认并立即补缺（可能计费）</button><button class="ghost" data-auto-draft>保存为暂停计划</button><button class="solid" data-auto-save disabled>确认并启用定时计划（可能计费）</button></div>`;
    dialog.oninput=()=>{previewSignature=null;dialog.querySelector('[data-auto-run]').disabled=true;dialog.querySelector('[data-auto-save]').disabled=true;dialog.querySelector('#autoPreview').hidden=true;};
    dialog.onchange=dialog.oninput;
    dialog.querySelector('#autoScope').onchange=scopeView;scopeView();App.motion.openDialog(dialog);
  }
  function scopeView(){const s=dialog.querySelector('#autoScope').value;dialog.querySelectorAll('[data-for-scope]').forEach(e=>e.hidden=e.dataset.forScope!==s);dialog.querySelectorAll('[data-ordinary]').forEach(e=>e.hidden=s==='batch');}
  function spec(){const value=id=>dialog.querySelector('#'+id).value, ids=attr=>[...dialog.querySelectorAll(`[data-${attr}]:checked`)].map(e=>attr==='profile'?e.value:Number(e.value));return {scope:value('autoScope'),batch_id:Number(value('autoBatch')||0),variant_ids:ids('variant'),profile_ids:ids('profile'),premise_ids:ids('premise'),samples:Number(value('autoSamples')),call_limit:Number(value('autoLimit')),start:value('autoStart'),end:value('autoEnd'),utc_offset:Math.round(Number(value('autoOffset'))*60),weekdays:ids('day')};}
  main.addEventListener('click',async e=>{
    if(e.target.closest('[data-long-tasks]'))return;
    if(e.target.closest('[data-recovery]'))return;
    const b=e.target.closest('button');if(!b||b.disabled||busy)return;const d=b.dataset;if(!Object.keys(d).length||d.moreSteps!==undefined)return;
    b.disabled=true;busy=true;const status=dialog.open?dialog.querySelector('#autoStatus'):$('#studioStatus');status.textContent='';
    try{
      if(d.autoOpen!==undefined){await open();return;}
      if(d.editSchedule){await open(scheduleData.schedules.find(s=>s.id===d.editSchedule));return;}
      if(d.autoPreview!==undefined){const value=spec(),signature=JSON.stringify(value);const r=await api('/api/admin/generation-schedules/preview',{method:'POST',body:value});if(signature!==JSON.stringify(spec())){status.textContent='参数已变化，请重新预览。';return;}previewSignature=signature;dialog.querySelector('[data-auto-run]').disabled=false;dialog.querySelector('[data-auto-save]').disabled=false;const el=dialog.querySelector('#autoPreview');el.hidden=false;el.innerHTML=`<strong>需补 ${r.total} 篇 · 预计 ${r.calls} 次调用</strong><p class="meta">本次窗口上限 ${value.call_limit} 次（含重试）。预览不调用模型，也不启动任务；启用后当前时间若在窗口内，可能立即开始。实际篇数随最新缺口变化。</p>${r.calls>value.call_limit?'<p class="note warn">预计调用超过本窗口预算，将分阶段完成；预算耗尽不会继续收费调用。</p>':''}${r.plans.map(p=>`<p>${esc(p.name)}：${p.total} 篇 / ${p.calls} 次${p.configuration_changed?' · 配置已变，需新版本':''}</p>`).join('')}`;App.motion.enter(el);return;}
      if(d.createSchemes!==undefined){const s=spec();if(s.scope==='batch')throw new Error('实验已经固定方案');if(!s.variant_ids.length||!s.profile_ids.length)throw new Error('请选择写法和模型');const r=await api('/api/admin/strategies/schemes',{method:'POST',body:s});status.textContent='已创建方案 #'+r.variant_ids.join('、')+'，可在实验批次中选择。';App.saved(dialog);return;}
      if((d.autoRun!==undefined||d.autoSave!==undefined)&&previewSignature!==JSON.stringify(spec()))throw new Error('请先预览当前参数与调用预算');
      if(d.autoRun!==undefined){await api('/api/admin/generation-schedules/run',{method:'POST',body:spec()});App.saved(dialog);App.motion.closeDialog(dialog);toast('已进入供稿队列');}
      if(d.autoSave!==undefined||d.autoDraft!==undefined){const id=dialog.dataset.scheduleId;await api('/api/admin/generation-schedules'+(id?'/'+id:''),{method:id?'PUT':'POST',body:{name:dialog.querySelector('#autoName').value,spec:spec(),enabled:d.autoSave!==undefined}});App.saved(dialog);App.motion.closeDialog(dialog);toast(d.autoSave!==undefined?'自动计划已启用':'已保存为暂停计划，没有启动模型调用');}
      if(d.toggleSchedule&&d.enabled==='true'){await open(scheduleData.schedules.find(s=>s.id===d.toggleSchedule));return;}
      if(d.toggleSchedule)await api(`/api/admin/generation-schedules/${d.toggleSchedule}`,{method:'PUT',body:{enabled:d.enabled==='true'}});
      if(d.cancelWindow)await api(`/api/admin/generation-schedules/${d.cancelWindow}/cancel`,{method:'POST'});
      if(d.cancelJob)await api(`/api/admin/jobs/${d.cancelJob}/cancel`,{method:'POST'});
      if(d.resumeJob){if(!confirm('从已保存步骤恢复。上游结果未确认的请求，重试可能再次计费。继续？'))return;await api(`/api/admin/jobs/${d.resumeJob}/resume`,{method:'POST',body:{confirm_retry:true}});}
      busy=false;await refresh();
    }catch(err){status.textContent=err.message;}finally{busy=false;b.disabled=(d.autoRun!==undefined||d.autoSave!==undefined)&&previewSignature!==JSON.stringify(spec());}
  });
  async function init(){if($('#studioSummary')){const r=await api('/api/admin/workspace');$('#studioSummary').innerHTML=`<div class="studio-stats inventory-config"><div class="card"><span>已选模型</span><strong>${r.models}</strong></div><div class="card"><span>启用情境</span><strong>${r.premises}</strong></div></div>${!r.configured?'<p class="note">下一步：<a href="/settings#model">连接模型分组并设置默认用途</a></p>':''}<h2>实验进展</h2>${r.experiments.map(b=>`<p><a href="/experiments">${esc(b.name)}</a> · ${esc({development:'开发盲评',holdout:'留出验收',revealed:'已揭晓'}[b.status])}</p>`).join('')||'<p class="meta">准备好情境与方案后，可以创建第一批实验。</p>'}`;}}
  const report=e=>{if(!signal.aborted&&e.name!=='AbortError')$('#studioStatus').textContent=e.message;};
  const tasksPoll=poll(loadTasks,{paused:()=>dialog.open||busy,onState:s=>pollStatus(sync,s)});
  const refresh=()=>tasksPoll.refresh();
  init().catch(report);
});

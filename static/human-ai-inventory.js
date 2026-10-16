App.mount(({ $, api, header, sessionReady, poll, on, signal, document })=>{
  header('/long-context');
  const form=$('#inventoryForm'), status=$('#inventoryStatus'), root='/api/admin/human-ai/plans';
  const esc=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const number=x=>Number.isSafeInteger(x)&&x>=0?x.toLocaleString():'待核验';
  const date=x=>typeof x==='number'&&Number.isFinite(x)&&x>0?new Date(x*1000).toLocaleString():'待服务端确认';
  const states={queued:'已排队',running:'准备中',ready:'已生成',claimed:'已生成（已有读者领取）',cancelled:'已取消',failed:'失败待核对',uncertain:'结果未知，需核对计费',budget_wait:'等待预算或时段'};
  const stages={queued:'等待调度',selecting:'选择合格原文',extracting:'提炼写作提示',generating:'生成对照文章',ready:'已确认保存',claimed:'已领取',cancelled:'已停止',uncertain:'等待人工核对'};
  const service={archived:'计划已归档，历史账本保留',disabled:'计划已停用',paused:'全站后台已暂停',storage_wait:'等待云盘恢复',worker_stopped:'调度器未启动，请管理员检查服务启动日志',schedule_wait:'等待运行时段',budget_wait:'等待每日预算恢复',scheduled:'服务端按计划检查并补货',target_reached:'目标已覆盖（含在途预留），等待任务完成或库存变化',capacity_wait:'生成并发已满，等待现有任务释放名额',failure_backoff:'模型或准备失败，等待退避后检查其他合格素材',attempt_limit:'已达到今日自动尝试上限',model_wait:'冻结模型绑定已不可用，请检查计划模型',source_wait:'没有有效公共书源，等待合格素材'};
  let busy=false,loading=false,dirty=false,initialized=false,canEdit=false,publicMode=false,legacyMode=false,profiles=[],revision=0,formRevision=0;
  let records=[],selected=new URLSearchParams(location.search).get('plan')||'default',current=null,newDraft=false,requestKey='',requestBody='';
  let baseline=null,quotas=[],capabilities=null,capabilityMessage='正在核对后端能力……';
  let previewSequence=0,previewing=false;
  const alive=()=>!signal?.aborted;
  const knownMode=()=>publicMode||legacyMode;
  const supportsQuotas=()=>publicMode&&capabilities?.quotas===true&&capabilities?.preflight===true;
  const supportsPreview=()=>publicMode&&capabilities?.preflight===true;
  function controls(){
    const locked=busy||!canEdit||!knownMode()||Boolean(current?.plan.archived);
    $('#inventoryFields').disabled=locked;$('#inventorySave').disabled=locked;
    $('#inventoryNew').disabled=busy||!canEdit||!publicMode||dirty;$('#inventoryPlan').disabled=busy||dirty;
    $('#inventoryArchive').disabled=locked||newDraft||dirty;$('#inventoryToggle').disabled=locked||newDraft||dirty;
    $('#inventoryDiscard').disabled=busy;
    form.elements.namedItem('target_inventory').disabled=!publicMode;
    $('#inventoryQuotaAdd').disabled=locked||!supportsQuotas()||quotas.length>=16;
    $('#inventoryCheck').disabled=locked||!supportsPreview()||previewing;
    for(const node of $('#inventoryQuotaRows').querySelectorAll?.('fieldset')||[])node.disabled=locked||!supportsQuotas();
  }
  function quotaRows(){
    $('#inventoryQuotaRows').innerHTML=quotas.map((q,i)=>`<fieldset class="quota-row" ${!supportsQuotas()?'disabled':''}><legend>题材配额 ${i+1}</legend><div class="fields"><label>题材<input data-quota-index="${i}" data-quota-field="genre" list="inventoryGenres" value="${esc(q.genre)}" placeholder="留空为未知题材"></label><label>目标份数<input data-quota-index="${i}" data-quota-field="target" type="number" min="1" max="1000" step="1" value="${esc(q.target)}" required></label><button class="ghost" type="button" data-quota-remove="${i}" aria-label="移除题材配额 ${i+1}">移除</button></div></fieldset>`).join('')||'<p>未设置题材配额，沿用原有补库方式。</p>';
  }
  function invalidatePreview(message='配置已变化，请重新检查；上次结果不用于本次保存。'){
    previewSequence++;previewing=false;
    $('#inventoryPreview').setAttribute?.('aria-busy','false');
    $('#inventoryPreviewReport').innerHTML='';
    $('#inventoryPreviewState').textContent=supportsPreview()?message:capabilityMessage;
  }
  function markDirty(){dirty=true;invalidatePreview();status.textContent='配置尚未保存；保存或放弃编辑后可切换计划。';controls();}
  function draftBody(){
    const values=new FormData(form),body={name:values.get('name'),enabled:values.get('enabled')==='yes',schedule:null};
    for(const k of ['max_pending','interval_seconds','daily_calls','daily_tokens'])body[k]=Number(values.get(k));
    if(publicMode)body.target_inventory=Number(values.get('target_inventory'));
    for(const k of ['profile_id','extraction_profile_id']){
      const value=form.elements.namedItem(k).value||null;
      if(newDraft||value!==(baseline?.[k]||null))body[k]=value;
    }
    if(values.get('window')==='scheduled')body.schedule={utc_offset:Number(values.get('utc_offset')),start:values.get('start'),end:values.get('end'),weekdays:String(values.get('weekdays')).split(/[,，\s]+/).filter(Boolean).map(Number)};
    if(supportsQuotas()&&(quotas.length||baseline?.quotas?.length))body.quotas=quotas.map(q=>({genre:q.genre,target:Number(q.target)}));
    if(!newDraft)body.revision=formRevision;
    return body;
  }
  function groupsReport(data){
    const s=data?.summary;if(!s)return '<p>分组库存待核验。</p>';
    return `<p>全站目标 ${number(s.target)} 份 · 已备 ${number(s.prepared)} 份 · 在途 ${number(s.reserved)} 份 · 缺口 ${number(s.deficit)} 份。${s.quota_mode===true?'按模型与题材分组补缺。':s.quota_mode===false?'当前未启用分类配额。':'配额状态待核验。'}</p><div class="preflight-groups">${(data.groups||[]).map(g=>`<article class="preflight-group"><h4>${esc(g.genre==='__unknown__'?'未知题材':g.genre)} · ${esc(g.model||'模型待核验')}</h4><p>目标 ${number(g.target)} · 已备 ${number(g.prepared)} · 在途 ${number(g.reserved)} · 缺口 ${number(g.deficit)}</p><small>分组 ${esc(String(g.group_key||'待核验').slice(0,12))} · 关联计划：${(g.plan_ids||[]).map(id=>esc(records.find(r=>r.plan.id===id)?.plan.name||id||'新计划')).join('、')||'当前新计划'}</small></article>`).join('')}</div>`;
  }
  function nextRun(value){
    if(!value||!Number.isFinite(value.epoch)||!Number.isInteger(value.utc_offset))return '最早检查时间待核验';
    const offset=value.utc_offset,stamp=new Date(value.epoch*1000+offset*60000);
    if(!Number.isFinite(stamp.getTime()))return '最早检查时间待核验';
    const zone=`UTC${offset>=0?'+':'-'}${String(Math.floor(Math.abs(offset)/60)).padStart(2,'0')}:${String(Math.abs(offset)%60).padStart(2,'0')}`;
    return `最早检查时间：${stamp.toISOString().slice(0,19).replace('T',' ')}（${zone}）。时段、预算、退避或来源仍可能阻止发送，不保证此时开始生成。`;
  }
  function renderPreview(report){
    const sources=report.sources||{},calls=report.calls;
    const range=calls&&Number.isSafeInteger(calls.min)&&calls.min>=0&&Number.isSafeInteger(calls.max)&&calls.max>=calls.min?`${number(calls.min)}～${number(calls.max)} 次`:'无法估算';
    const sourceState=sources.eligibility==='known'?'已核对元数据':'资格待执行时核验';
    $('#inventoryPreviewState').textContent=`${report.can_save?'配置可以保存':'配置不能保存'} · ${report.can_run?'当前检查未发现运行阻塞':'当前不能运行'}。预检是瞬时结果，保存与发送前仍会重新校验。`;
    const fieldNames={draft:'计划配置',revision:'配置修订',quotas:'题材配额',target_inventory:'全站目标',profile_id:'生成模型',extraction_profile_id:'提炼模型',daily_calls:'每日调用上限',daily_tokens:'每日 token 上限',schedule:'运行时段',enabled:'计划状态'};
    const issues=(report.issues||[]).map(i=>{
      const g=(report.groups||[]).find(g=>g.group_key===i.group_key),where=fieldNames[i.field];
      return `<p class="preflight-issue" data-severity="${i.severity==='error'?'error':'warning'}"><strong>${i.severity==='error'?'保存阻塞':'运行提示'}</strong>：${esc(i.message||i.code)}${where?`（${where}）`:''}${g?` · ${esc(g.genre==='__unknown__'?'未知题材':g.genre)} / ${esc(g.model||'模型待核验')}`:''}</p>`;
    }).join('');
    $('#inventoryPreviewReport').innerHTML=issues+groupsReport(report)+`<p>来源：${sourceState}；可用 ${number(sources.available)}，本地候选 ${number(sources.known_candidates)}，历史整书锁定 ${number(sources.legacy_book_lock)}。候选数不等于可生成片段数。</p><p>预计新增成品调用：${range}。仅含新成品的条件区间，不含旧任务续跑和失败后的新任务，不是实际消耗承诺。费用：无法估算。</p><p>${esc(nextRun(report.next_run))}</p>`;
  }
  async function preflight(body){
    const seq=++previewSequence,planId=newDraft?null:selected;
    previewing=true;
    $('#inventoryPreview').setAttribute?.('aria-busy','true');
    $('#inventoryPreviewState').textContent='正在只读检查当前配置……不会创建任务或调用模型。';
    $('#inventoryPreviewReport').innerHTML='';controls();
    try{
      const report=await api(root+'/preflight',{method:'POST',body:{plan_id:planId,draft:{...body}}});
      if(!alive()||seq!==previewSequence)return null;
      if(report.version!==1||typeof report.can_save!=='boolean'||typeof report.can_run!=='boolean'||typeof report.draft_fingerprint!=='string'||!report.draft_fingerprint||(report.can_save&&report.plan_revision!==(planId===null?null:body.revision)))throw Error('预检响应契约或修订号不匹配；草稿已保留，请刷新状态后重试。');
      renderPreview(report);return report;
    }catch(e){if(alive()&&seq===previewSequence){$('#inventoryPreviewState').textContent='检查未完成：'+e.message+'。草稿已保留，尚未保存。';}return null;}
    finally{if(alive()&&seq===previewSequence){previewing=false;$('#inventoryPreview').setAttribute?.('aria-busy','false');controls();}}
  }
  function confirmAction(message){
    const box=document.createElement('dialog');box.className='auto-dialog';box.setAttribute('aria-label','确认库存操作');
    box.innerHTML=`<h2>确认库存操作</h2><p>${esc(message)}</p><form method="dialog"><button value="cancel" class="ghost">取消</button><button value="confirm" class="solid">确认继续</button></form>`;
    form.parentNode.append(box);
    return new Promise(resolve=>{on(box,'close',()=>{const accepted=box.returnValue==='confirm';box.remove();resolve(accepted&&alive());});App.motion.openDialog(box);});
  }
  function fillModels(key,chosen){
    const field=form.elements.namedItem(key),purpose=key==='profile_id'?'生成':'提炼';
    field.innerHTML=`<option value="">保存时冻结默认${purpose}模型</option>`+profiles.map(p=>`<option value="${esc(p.id)}" ${p.available?'':'disabled'}>${esc(p.name)}${p.available?'':'（不可用）'}</option>`).join('');
    if(chosen&&!profiles.some(p=>p.id===chosen))field.innerHTML+=`<option value="${esc(chosen)}" disabled>原绑定已不可用（保留旧任务）</option>`;
    field.value=chosen||'';
  }
  function render(data,fill=false){
    current=data;const p=data.plan;publicMode=data.scope==='server_public'&&data.target_mode==='global_shared'&&Number.isInteger(p.target_inventory)&&p.target_inventory>0;
    legacyMode=data.scope==='human_ai_inventory_only'&&data.plan_mode==='multiple'&&Array.isArray(p.owners)&&Number.isInteger(p.revision)&&typeof p.id==='string';
    $('#inventoryPermission').textContent=canEdit?'已获得管理权限：可新增、配置、启停及归档独立库存计划。':'当前为只读查看；配置需要主管理员账号或有效管理员 API 密钥。';
    if(fill||!initialized){
      formRevision=p.revision;
      baseline=JSON.parse(JSON.stringify(p));quotas=(p.quotas||[]).map(q=>({...q}));
      for(const k of ['name','target_inventory','max_pending','interval_seconds','daily_calls','daily_tokens'])form.elements.namedItem(k).value=p[k]??'';
      fillModels('profile_id',p.profile_id);fillModels('extraction_profile_id',p.extraction_profile_id);
      form.elements.namedItem('enabled').value=p.enabled?'yes':'no';
      form.elements.namedItem('window').value=p.schedule?'scheduled':'all';
      const schedule=p.schedule||{start:'09:00',end:'21:00',utc_offset:480,weekdays:[0,1,2,3,4,5,6]};
      for(const k of ['start','end','utc_offset','weekdays'])form.elements.namedItem(k).value=k==='weekdays'?schedule[k].join(','):schedule[k];
      dirty=false;initialized=true;
      quotaRows();invalidatePreview('当前配置尚未检查。检查只读，不创建任务或调用模型。');
    }
    const names=Object.fromEntries((data.accounts||[]).map(a=>[a.participant_id,a.username]));
    $('#inventoryLegacy').textContent=publicMode?'历史目标账号仅保留作迁移审计，不决定内容归属或供稿资格。':legacyMode?'当前后端按账号供稿。可保存原有模型、预算和时段；原目标账号保持不变。公共目标、题材配额和预检需升级后使用。':'无法安全识别后端配置契约，需升级或刷新核对后再保存；原配置与历史任务保留。';
    $('#inventoryQuotaSupport').textContent=supportsQuotas()?'配额使用本计划的冻结生成模型，跨计划约束在保存前检查。':capabilityMessage;
    const stock=data.public_inventory;
    $('#inventoryPublic').innerHTML=publicMode&&stock?.scope==='server_public'?`<dl class="inventory-stock">${[['generated','已生成'],['available','可评测'],['generating','生成中 / 排队'],['failed','失败']].map(([key,label])=>`<div><dt>${label}</dt><dd>${number(stock[key])}</dd></div>`).join('')}</dl><p>全站待核验 ${number(stock.pending_validation)} 份 · 结果未知 ${number(stock.uncertain)} 份 · 等待预算 / 时段 ${number(stock.budget_wait)} 份。</p><p>健康库存及在途预留共 ${number(stock.healthy_reserved)} 份，计划按此检查目标缺口。已生成表示已保存成品；可评测为待核验时，领取仍须检查来源和用途。上述数量不随当前账号已读记录减少。</p>`:'<p>公共库存待核验；未用旧版未领取数量或个人可读数代替。</p>';
    $('#inventoryLimits').textContent=`本计划生成并发最多 ${number(data.capacity?.plan_max)} 份；全站人工 AI 在途容量 ${number(data.capacity?.all_human_ai_max)} 份。${publicMode?'各计划共享公共目标池，预算另受全站资源限制。':'保留旧版按目标账号供稿规则。'}`;
    $('#inventoryModels').textContent=`已保存的生成模型：${p.model_snapshot?.model||'尚未保存'}。提炼模型：${p.extraction_snapshot?.model||'迁移的旧配置；在新任务入队时冻结默认提炼模型'}。`;
    $('#inventorySummary').textContent=`本计划今日调用 ${number(data.usage?.calls)} 次 · 预留 ${number(data.usage?.reserved_tokens)} token\n${(data.inventory||[]).map(r=>`${states[r.status]||r.status} · ${number(r.count)} 份`).join('\n')||'暂无本计划任务状态记录'}\n这是服务端返回的本计划任务汇总，不代替全站公共库存。`;
    $('#inventoryQuotaSummary').innerHTML=!newDraft&&data.capabilities_version===1?'<h3>已保存配置的全站分组状态</h3>'+groupsReport(data.quota_summary):'';
    $('#inventoryConflicts').innerHTML=(data.conflicts||[]).map(t=>`<p>${esc(t.reason)}。关联计划 ${t.plan_id?`<a href="/human-ai-inventory?plan=${encodeURIComponent(t.plan_id)}#inventoryForm">${esc(t.plan_name)}</a>`:esc(t.plan_name||'历史自主任务')} · ${esc(states[t.status]||t.status)}${t.task_id?' · 任务 '+esc(t.task_id):''}</p>`).join('')||'<p>暂无服务端报告的额外等待事项；失败和未知结果请在任务列表核验。</p>';
    $('#inventoryTasks').innerHTML=(data.tasks||[]).map(t=>`<article><h3>${esc(states[t.status]||t.status)}</h3><p>${esc(stages[t.stage]||t.stage)} · 生成：${esc(t.generation_model||'待绑定')} · 提炼：${esc(t.extraction_model||'已按任务冻结')}</p><p>${esc(t.error||'')} ${t.error_code?'错误编号：'+esc(t.error_code):''}</p><small>任务 ${esc(t.id)} · 修订 ${esc(t.revision)} · 更新 ${esc(t.updated_at)}${names[t.owner]?' · 历史发起账号（审计）：'+esc(names[t.owner]):''}</small>${canEdit&&publicMode?`<div>${!p.archived&&p.enabled&&(t.retryable||t.needs_ack)?`<button type="button" class="ghost" data-task="${esc(t.id)}" data-action="retry">核验后恢复</button>`:''}${t.cancellable||t.needs_ack?`<button type="button" class="ghost" data-task="${esc(t.id)}" data-action="cancel">${t.needs_ack?'核验后取消未知任务':'取消准备'}</button>`:''}</div>`:''}</article>`).join('')||'<p>暂无准备任务；启用后由后台自动准备，无需读者先进入擂台。</p>';
    $('#inventoryService').textContent=newDraft?'新计划尚未保存。':`${data.stop_reason||service[data.service_state]||'服务端状态待核验：'+String(data.service_state||'未提供')}。${data.retry_at?`重试检查时间：${date(data.retry_at)}。`:`下次库存检查：${date(data.next_due)}。`}`;
    $('#inventorySave').textContent=newDraft?'创建计划':'保存计划';$('#inventoryToggle').textContent=p.enabled?'停用计划':'启用计划';
    status.textContent=dirty?'状态已刷新；保留尚未保存的配置。':'配置与状态已读取。';controls();
  }
  function renderList(data){
    records=data.plans;canEdit=data.can_edit===true;
    if(!newDraft&&!records.some(x=>x.plan.id===selected))selected=data.default_plan_id;
    $('#inventoryPlan').innerHTML=(newDraft?'<option value="">新计划（未保存）</option>':'')+records.map(x=>`<option value="${esc(x.plan.id)}">${esc(x.plan.name)} · ${x.plan.archived?'已归档':x.plan.enabled?'已启用':'停用'}</option>`).join('');
    $('#inventoryPlan').value=newDraft?'':selected;
    if(!newDraft){const data=records.find(x=>x.plan.id===selected);if(data)render(data,!dirty&&(!initialized||baseline?.id!==data.plan.id||baseline?.revision!==data.plan.revision));}else controls();
  }
  function saved(data){
    App.saved?.();selected=data.plan.id;newDraft=false;dirty=false;initialized=false;canEdit=data.can_edit;
    records=[...records.filter(x=>x.plan.id!==selected),data];
    renderList({plans:records,can_edit:canEdit,default_plan_id:'default'});
  }
  async function load(){if(busy||loading||!alive())return;loading=true;const observed=revision;try{const data=await api(root);if(alive()&&!busy&&observed===revision)renderList(data);}catch(e){if(alive()&&observed===revision){status.textContent=e.message;$('#inventoryService').textContent='本次状态读取失败；下方保留上次结果与未保存配置，请刷新后核验。';}}finally{loading=false;}}
  for(const event of ['input','change'])on(form,event,e=>{
    const index=e?.target?.dataset?.quotaIndex,key=e?.target?.dataset?.quotaField;
    if(index!==undefined&&quotas[Number(index)]&&['genre','target'].includes(key))quotas[Number(index)][key]=e.target.value;
    markDirty();
  });
  on($('#inventoryQuotaAdd'),'click',()=>{if(busy||!canEdit||!supportsQuotas()||current?.plan.archived||quotas.length>=16)return;quotas.push({genre:'',target:1});quotaRows();markDirty();form.dispatchEvent?.(new Event('input',{bubbles:true}));$('#inventoryQuotaRows').querySelector?.(`[data-quota-index="${quotas.length-1}"]`)?.focus();});
  on($('#inventoryQuotaRows'),'click',e=>{const b=e.target.closest('button[data-quota-remove]');if(!b||busy||!canEdit||!supportsQuotas()||current?.plan.archived)return;quotas.splice(Number(b.dataset.quotaRemove),1);quotaRows();markDirty();form.dispatchEvent?.(new Event('input',{bubbles:true}));$('#inventoryQuotaAdd').focus?.();});
  on($('#inventoryCheck'),'click',async()=>{if(busy||previewing||!canEdit||!supportsPreview()||current?.plan.archived||!alive()||form.reportValidity?.()===false)return;await preflight(draftBody());});
  on(form,'submit',async e=>{
    e.preventDefault();if(busy||!canEdit||!knownMode()||current?.plan.archived||!alive())return;
    if(form.reportValidity?.()===false)return;
    const body=draftBody();
    revision++;busy=true;controls();
    try{
      let checked=null;
      if(supportsPreview()){
        checked=await preflight(body);
        if(!checked||!checked.can_save){if(alive())status.textContent='尚未保存。请查看下方检查结果；当前草稿保留。';return;}
      }
      if(body.enabled&&!baseline?.enabled&&!await confirmAction(`启用库存计划会在后台自动调用提炼和生成模型并计费。${publicMode?'全站公共库存目标 '+body.target_inventory+' 份，':''}本计划生成并发上限 ${body.max_pending} 份，另受时段及预算约束。确认按当前配置保存？`))return;
      if(!alive())return;
      if(newDraft){const signature=JSON.stringify(body);if(signature!==requestBody){requestKey=crypto.randomUUID();requestBody=signature;}body.request_key=requestKey;}
      const data=await api(newDraft?root:root+'/'+encodeURIComponent(selected),{method:newDraft?'POST':'PUT',body});
      if(alive()){
        saved(data);status.textContent='计划已保存。';
        if(checked){renderPreview(checked);$('#inventoryPreviewState').textContent='计划已保存。以下为保存前的检查结果，运行条件可能继续变化。';}
      }
    }
    catch(err){if(alive())status.textContent=err.message;}
    finally{busy=false;if(alive())controls();}
  });
  on($('#inventoryNew'),'click',()=>{
    if(busy||dirty||!canEdit||!publicMode||!current)return;
    newDraft=true;requestKey='';requestBody='';revision++;
    render({...current,plan:{name:'新的人工 AI 计划',enabled:false,target_inventory:12,max_pending:6,interval_seconds:30,daily_calls:40,daily_tokens:200000,schedule:null},usage:{calls:0,reserved_tokens:0},inventory:[],tasks:[],conflicts:[]},true);
    $('#inventoryPlan').innerHTML='<option value="">新计划（未保存）</option>';$('#inventoryPlan').value='';
  });
  on($('#inventoryPlan'),'change',()=>{if(busy||dirty)return;selected=$('#inventoryPlan').value;newDraft=false;revision++;render(records.find(x=>x.plan.id===selected),true);});
  on($('#inventoryDiscard'),'click',()=>{if(busy)return;App.saved?.();dirty=false;newDraft=false;initialized=false;revision++;const data=records.find(x=>x.plan.id===selected)||records[0];if(data){selected=data.plan.id;renderList({plans:records,can_edit:canEdit,default_plan_id:selected});}load();});
  for(const action of ['Archive','Toggle'])on($('#inventory'+action),'click',async()=>{
    if(busy||dirty||newDraft||!canEdit||!knownMode()||current.plan.archived)return;
    const archive=action==='Archive',p=current.plan;
    revision++;busy=true;controls();
    try{
      const body=archive?{revision:p.revision}:{revision:p.revision,enabled:!p.enabled};
      if(!archive&&!p.enabled&&supportsPreview()){const report=await preflight(body);if(!report||!report.can_save){if(alive())status.textContent='尚未启用，请查看检查结果。';return;}}
      if(!await confirmAction(archive?'归档会停止本计划后续发送，保留账本、任务归属和未知结果。确认归档？':p.enabled?'停用会停止后续发送，已发送请求可能计费。确认停用？':'启用后会自动提炼与生成，并产生模型费用。确认启用？')){if(!archive&&!p.enabled)invalidatePreview('已取消启用，计划保持停用。');return;}
      if(!alive())return;
      const data=await api(root+'/'+encodeURIComponent(selected),{method:archive?'DELETE':'PUT',body});if(alive())saved(data);
    }catch(e){if(alive())status.textContent=e.message;}finally{busy=false;if(alive())controls();}
  });
  on($('#inventoryTasks'),'click',async e=>{
    const button=e.target.closest('button[data-action]');if(!button||busy||!canEdit||!publicMode)return;
    const task=current.tasks.find(t=>t.id===button.dataset.task);if(!task)return;
    const action=button.dataset.action,unknown=task.needs_ack;
    const message=unknown?(action==='retry'?'请先核对服务商记录；确认接受可能重复计费，从原任务恢复？预算不退，仍受全站未知结果门禁限制。':'远端请求可能仍在执行并计费。确认停止后续发送？预算不退，未知账本保留，不会自动重发；修改目标不能绕过，恢复仍受全站门禁限制。'):(action==='retry'?'确认从原任务已保存步骤恢复？':'确认取消这份准备？计划仍可能按公共库存缺口准备其他内容；停止后续补库请停用计划。');
    if(!await confirmAction(message))return;
    revision++;busy=true;controls();
    try{await api(root+'/'+encodeURIComponent(selected)+'/tasks/'+encodeURIComponent(task.id)+'/'+action,{method:'POST',body:{acknowledge_uncertain:Boolean(unknown)}});}catch(e){if(alive())status.textContent=e.message;return;}finally{busy=false;if(alive())controls();}
    await load();
  });
  on($('#inventoryRefresh'),'click',load);
  sessionReady.then(async()=>{
    await Promise.all([
      (async()=>{try{profiles=(await api('/api/admin/model-groups')).profiles||[];}catch(e){if(alive())$('#inventoryModelError').textContent='模型列表读取失败：'+e.message+'。可刷新页面重试；已冻结任务保留。';}})(),
      (async()=>{try{
        const caps=await api(root+'/capabilities');
        if(caps.version===1&&caps.quota_model==='plan_snapshot'&&caps.max_quota_rows===16&&caps.unknown_genre==='__unknown__'){
          capabilities=caps;capabilityMessage='后端不支持对应扩展功能；仍可保存原有配置。';
          if(alive())$('#inventoryGenres').innerHTML=(caps.genres||[]).filter(g=>typeof g==='string').map(g=>`<option value="${esc(g)}">${g==='__unknown__'?'未知题材':esc(g)}</option>`).join('');
        }else capabilityMessage='后端未提供可识别的配额与预检能力；仍可保存原有配置，不提交新字段。';
      }catch(e){capabilityMessage=e.status===404?'此后端不支持配额与预检；仍可保存原有配置，不提交新字段。':'扩展能力读取失败：'+e.message+'。可保存原有字段；新配额与预检暂不可用。';}})()
    ]);
    if(alive())poll(load,{interval:5000});
  }).catch(e=>{if(alive())status.textContent=e.message;});
});

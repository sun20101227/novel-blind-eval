App.mount(({ $, api, header, sessionReady, poll, on, signal, document })=>{
  header('/long-context');
  const form=$('#inventoryForm'), status=$('#inventoryStatus'), root='/api/admin/human-ai/plans';
  const esc=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const states={queued:'已排队',running:'准备中',ready:'可领取',claimed:'已领取',cancelled:'已取消',failed:'失败待核对',uncertain:'结果未知，需核对计费',budget_wait:'等待预算或时段'};
  const stages={queued:'等待调度',selecting:'选择合格原文',extracting:'提炼写作提示',generating:'生成对照文章',ready:'已确认保存',claimed:'已领取',cancelled:'已停止',uncertain:'等待人工核对'};
  const service={archived:'计划已归档，历史账本保留',disabled:'计划已停用',paused:'全站后台已暂停',storage_wait:'等待云盘恢复',worker_stopped:'调度器未启动，请管理员检查服务启动日志',schedule_wait:'等待运行时段',budget_wait:'等待每日预算恢复',scheduled:'服务端按计划检查并补货'};
  let busy=false,loading=false,dirty=false,initialized=false,canEdit=false,profiles=[],revision=0,formRevision=0;
  let records=[],selected=new URLSearchParams(location.search).get('plan')||'default',current=null,newDraft=false,requestKey='',requestBody='';
  const alive=()=>!signal?.aborted;
  function controls(){
    const locked=busy||!canEdit||Boolean(current?.plan.archived);
    $('#inventoryFields').disabled=locked;$('#inventorySave').disabled=locked;
    $('#inventoryNew').disabled=busy||!canEdit||dirty;$('#inventoryPlan').disabled=busy||dirty;
    $('#inventoryArchive').disabled=locked||newDraft||dirty;$('#inventoryToggle').disabled=locked||newDraft||dirty;
    $('#inventoryDiscard').disabled=busy;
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
    current=data;const p=data.plan;
    $('#inventoryPermission').textContent=canEdit?'已获得管理权限：可新增、配置、启停及归档独立库存计划。':'当前为只读查看；配置需要主管理员账号或有效管理员 API 密钥。';
    if(fill||!initialized){
      formRevision=p.revision;
      for(const k of ['name','max_pending','interval_seconds','daily_calls','daily_tokens'])form.elements.namedItem(k).value=p[k]??'';
      fillModels('profile_id',p.profile_id);fillModels('extraction_profile_id',p.extraction_profile_id);
      form.elements.namedItem('enabled').value=p.enabled?'yes':'no';
      form.elements.namedItem('window').value=p.schedule?'scheduled':'all';
      const schedule=p.schedule||{start:'09:00',end:'21:00',utc_offset:480,weekdays:[0,1,2,3,4,5,6]};
      for(const k of ['start','end','utc_offset','weekdays'])form.elements.namedItem(k).value=k==='weekdays'?schedule[k].join(','):schedule[k];
      $('#inventoryAccounts').innerHTML=data.accounts.map(a=>`<label><input type="checkbox" name="owner" value="${esc(a.participant_id)}" ${p.owners.includes(a.participant_id)?'checked':''}>${esc(a.username)}</label>`).join('');
      dirty=false;initialized=true;
    }
    const names=Object.fromEntries(data.accounts.map(a=>[a.participant_id,a.username]));
    $('#inventoryModels').textContent=`已保存的生成模型：${p.model_snapshot?.model||'尚未保存'}。提炼模型：${p.extraction_snapshot?.model||'迁移的旧配置；在新任务入队时冻结默认提炼模型'}。`;
    $('#inventorySummary').textContent=`本计划今日调用 ${data.usage.calls} 次 · 预留 ${data.usage.reserved_tokens} token\n${data.inventory.map(r=>`${names[r.owner]||'已移除账号'} · ${states[r.status]||r.status} · ${r.count} 份`).join('\n')||'暂无库存'}`;
    $('#inventoryConflicts').innerHTML=(data.conflicts||[]).map(t=>`<p>${esc(names[t.owner]||'已移除账号')}：${esc(t.reason)}。归属 ${t.plan_id?`<a href="/human-ai-inventory?plan=${encodeURIComponent(t.plan_id)}#inventoryForm">${esc(t.plan_name)}</a>`:esc(t.plan_name||'账号主动暂停')} · ${esc(states[t.status]||t.status)}${t.task_id?' · 任务 '+esc(t.task_id):''}</p>`).join('')||'<p>没有账号库存冲突。</p>';
    $('#inventoryTasks').innerHTML=(data.tasks||[]).map(t=>`<article><h3>${esc(names[t.owner]||'已移除账号')} · ${esc(states[t.status]||t.status)}</h3><p>${esc(stages[t.stage]||t.stage)} · 生成：${esc(t.generation_model||'待绑定')} · 提炼：${esc(t.extraction_model||'已按任务冻结')}</p><p>${esc(t.error||'')} ${t.error_code?'错误编号：'+esc(t.error_code):''}</p><small>任务 ${esc(t.id)} · 修订 ${esc(t.revision)} · 更新 ${esc(t.updated_at)}</small>${canEdit?`<div>${!p.archived&&p.enabled&&(t.retryable||t.needs_ack)?`<button type="button" data-task="${esc(t.id)}" data-action="retry">核验后恢复</button>`:''}${t.status!=='claimed'&&t.status!=='cancelled'?`<button type="button" data-task="${esc(t.id)}" data-action="cancel">${t.needs_ack?'核验后取消未知任务':'取消准备'}</button>`:''}</div>`:''}</article>`).join('')||'<p>暂无准备任务；启用后由后台自动准备，无需读者先进入擂台。</p>';
    $('#inventoryService').textContent=`${newDraft?'新计划尚未保存':service[data.service_state]||'等待服务端状态'}。${newDraft?'':`下次库存检查：${data.next_due?new Date(data.next_due*1000).toLocaleString():'下次调度轮询'}。`}`;
    $('#inventorySave').textContent=newDraft?'创建计划':'保存计划';$('#inventoryToggle').textContent=p.enabled?'停用计划':'启用计划';
    status.textContent=dirty?'状态已刷新；保留尚未保存的配置。':'配置与状态已读取。';controls();
  }
  function renderList(data){
    records=data.plans;canEdit=data.can_edit===true;
    if(!newDraft&&!records.some(x=>x.plan.id===selected))selected=data.default_plan_id;
    $('#inventoryPlan').innerHTML=(newDraft?'<option value="">新计划（未保存）</option>':'')+records.map(x=>`<option value="${esc(x.plan.id)}">${esc(x.plan.name)} · ${x.plan.archived?'已归档':x.plan.enabled?'已启用':'停用'}</option>`).join('');
    $('#inventoryPlan').value=newDraft?'':selected;
    if(!newDraft)render(records.find(x=>x.plan.id===selected),!dirty);else controls();
  }
  function saved(data){
    selected=data.plan.id;newDraft=false;dirty=false;canEdit=data.can_edit;
    records=[...records.filter(x=>x.plan.id!==selected),data];
    renderList({plans:records,can_edit:canEdit,default_plan_id:'default'});
  }
  async function load(){if(busy||loading||!alive())return;loading=true;const observed=revision;try{const data=await api(root);if(alive()&&!busy&&observed===revision)renderList(data);}catch(e){if(alive()&&observed===revision)status.textContent=e.message;}finally{loading=false;}}
  for(const event of ['input','change'])on(form,event,()=>{dirty=true;status.textContent='配置尚未保存；保存或放弃编辑后可切换计划。';controls();});
  on(form,'submit',async e=>{
    e.preventDefault();if(busy||!canEdit||current?.plan.archived||!alive())return;
    const values=new FormData(form),body={name:values.get('name'),enabled:values.get('enabled')==='yes',owners:values.getAll('owner'),profile_id:form.elements.namedItem('profile_id').value||null,extraction_profile_id:form.elements.namedItem('extraction_profile_id').value||null,schedule:null};
    for(const k of ['max_pending','interval_seconds','daily_calls','daily_tokens'])body[k]=Number(values.get(k));
    if(values.get('window')==='scheduled')body.schedule={utc_offset:Number(values.get('utc_offset')),start:values.get('start'),end:values.get('end'),weekdays:String(values.get('weekdays')).split(/[,，\s]+/).filter(Boolean).map(Number)};
    if(body.enabled&&!await confirmAction('启用库存计划会在后台自动调用提炼和生成模型并计费，直到预算或库存上限。确认按当前配置保存？'))return;
    if(!alive()||busy)return;
    if(newDraft){const signature=JSON.stringify(body);if(signature!==requestBody){requestKey=crypto.randomUUID();requestBody=signature;}body.request_key=requestKey;}else body.revision=formRevision;
    revision++;busy=true;controls();
    try{const data=await api(newDraft?root:root+'/'+encodeURIComponent(selected),{method:newDraft?'POST':'PUT',body});if(alive())saved(data);}
    catch(err){if(alive())status.textContent=err.message;}
    finally{busy=false;if(alive())controls();}
  });
  on($('#inventoryNew'),'click',()=>{
    if(busy||dirty||!canEdit||!current)return;
    newDraft=true;requestKey='';requestBody='';revision++;
    render({plan:{name:'新的人工 AI 计划',enabled:false,owners:[],max_pending:6,interval_seconds:30,daily_calls:40,daily_tokens:200000,schedule:null},accounts:current.accounts,usage:{calls:0,reserved_tokens:0},inventory:[],tasks:[],conflicts:[]},true);
    $('#inventoryPlan').innerHTML='<option value="">新计划（未保存）</option>';$('#inventoryPlan').value='';
  });
  on($('#inventoryPlan'),'change',()=>{if(busy||dirty)return;selected=$('#inventoryPlan').value;newDraft=false;revision++;render(records.find(x=>x.plan.id===selected),true);});
  on($('#inventoryDiscard'),'click',()=>{if(busy)return;dirty=false;newDraft=false;revision++;const data=records.find(x=>x.plan.id===selected)||records[0];if(data){selected=data.plan.id;renderList({plans:records,can_edit:canEdit,default_plan_id:selected});}load();});
  for(const action of ['Archive','Toggle'])on($('#inventory'+action),'click',async()=>{
    if(busy||dirty||newDraft||!canEdit||current.plan.archived)return;
    const archive=action==='Archive',p=current.plan;
    if(!await confirmAction(archive?'归档会停止本计划后续发送，保留账本、任务归属和未知结果。确认归档？':p.enabled?'停用会停止后续发送，已发送请求可能计费。确认停用？':'启用后会自动提炼与生成，并产生模型费用。确认启用？'))return;
    revision++;busy=true;controls();
    try{const data=await api(root+'/'+encodeURIComponent(selected),{method:archive?'DELETE':'PUT',body:archive?{revision:p.revision}:{revision:p.revision,enabled:!p.enabled}});if(alive())saved(data);}catch(e){if(alive())status.textContent=e.message;}finally{busy=false;if(alive())controls();}
  });
  on($('#inventoryTasks'),'click',async e=>{
    const button=e.target.closest('button[data-action]');if(!button||busy||!canEdit)return;
    const task=current.tasks.find(t=>t.id===button.dataset.task);if(!task)return;
    const action=button.dataset.action,unknown=task.needs_ack;
    const message=unknown?(action==='retry'?'请先核对服务商记录；确认接受可能重复计费，从原任务恢复？预算不退，仍受全站未知结果门禁限制。':'远端请求可能仍在执行并计费。确认停止后续发送？预算不退，未知账本及账号占用保留，不会自动重发；保存目标不能绕过，恢复仍受全站门禁限制。'):(action==='retry'?'确认从原任务已保存步骤恢复？':'确认取消这份准备并暂停该账号自动补货？');
    if(!await confirmAction(message))return;
    revision++;busy=true;controls();
    try{await api(root+'/'+encodeURIComponent(selected)+'/tasks/'+encodeURIComponent(task.id)+'/'+action,{method:'POST',body:{acknowledge_uncertain:Boolean(unknown)}});}catch(e){if(alive())status.textContent=e.message;return;}finally{busy=false;if(alive())controls();}
    await load();
  });
  on($('#inventoryRefresh'),'click',load);
  sessionReady.then(async()=>{
    try{profiles=(await api('/api/admin/model-groups')).profiles||[];}catch(e){if(alive())$('#inventoryModelError').textContent='模型列表读取失败：'+e.message+'。可刷新页面重试；已冻结任务保留。';}
    if(alive())poll(load,{interval:5000});
  }).catch(e=>{if(alive())status.textContent=e.message;});
});

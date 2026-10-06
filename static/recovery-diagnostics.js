/* Mounted by supply.js using its existing page lifetime and read poller. */
window.RecoveryDiagnostics = (()=>{
  const safe=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const diagnostic=d=>`<p><strong>${safe(d.summary)}</strong>${d.http_status?` · HTTP ${safe(d.http_status)}`:''}</p><p>${safe(d.action)}</p><p class="meta">${[d.model,d.profile_id&&'绑定 '+d.profile_id,d.stage&&'阶段 '+d.stage,d.elapsed_ms!=null&&d.elapsed_ms+' ms',d.error_id&&'错误 '+d.error_id,d.timestamp].filter(Boolean).map(safe).join(' · ')}</p>`;
  const checkpoint=c=>`<article class="recovery-log"><strong>检查点 ${safe(c.run_id)} · ${safe(c.status)}</strong><p class="meta">模型版本 ${safe(c.model_version||'legacy')} · 提示词版本 ${safe(c.prompt_version||'未记录')} · ${safe(c.created_at||'')}</p><p class="meta">设定卡 ${safe(c.context?.bible?.effective_chars||0)}/${safe(c.context?.bible?.limit_chars||0)} 字 · 前文 ${safe(c.context?.context?.effective_chars||0)}/${safe(c.context?.context?.limit_chars||0)} 字 · 要点 ${safe(c.context?.beats?.effective_chars||0)}/${safe(c.context?.beats?.limit_chars||0)} 字${c.error?' · 有错误记录':''}${c.blocked_window?' · 等待下个窗口':''}</p></article>`;
  const render=j=>`${(j.diagnostics||[]).length?`<details class="recovery-error" data-key="diagnostics-${j.id}"><summary>错误详情与处理建议</summary>${j.diagnostics.map(diagnostic).join('')}</details>`:''}${(j.checkpoints||[]).length?`<details class="recovery-error" data-key="checkpoints-${j.id}"><summary>长文检查点审计（${j.checkpoints.length}）</summary><p class="meta">只显示版本和上下文长度，不显示提示词、正文或密钥。</p>${j.checkpoints.map(checkpoint).join('')}</details>`:''}`;
  function mount({$,api,document,poll,pollStatus,on,signal}){
    const host=$('[data-recovery]');if(!host)return;
    host.innerHTML=`<div class="section-heading"><h2>恢复与诊断</h2><button class="solid" data-recover>检查并恢复安全任务</button></div><p class="meta">先检查绑定与连接，再补缺。保留旧文章和检查点；认证失败、已取消或结果未确认的任务会跳过。连接测试会发起一次简短模型请求。</p><p data-recovery-status role="status"></p><div data-recovery-results></div><details data-migrate><summary>选择任务并创建新的模型版本</summary><p>旧方案、文章与实验绑定保持原样。新方案使用所选模型重新补缺。</p><label class="f">任务编号（逗号分隔）<input data-migration-jobs inputmode="numeric" placeholder="例如 155,158"></label><label class="f">目标模型<select data-replacement><option value="">先加载可用模型</option></select></label><button class="ghost" data-load-profiles>加载可用模型</button><button class="ghost" data-migrate-run>确认新建恢复版本</button></details><details data-runtime-logs><summary>管理员运行日志</summary><div class="recovery-filters"><label>级别<select data-log-level><option value="">全部</option><option value="error">错误</option><option value="warning">警告</option><option value="info">信息</option></select></label><label>开始时间<input type="datetime-local" data-log-since></label><label>结束时间<input type="datetime-local" data-log-until></label><label>任务编号<input type="number" min="1" data-log-job></label><label>错误编号<input data-log-error maxlength="12"></label></div><div class="studio-actions"><button class="ghost" data-log-filter>应用筛选</button><button class="ghost" data-log-pause>暂停自动刷新</button><button class="ghost" data-log-more>下一页</button><button class="ghost" data-log-export>导出当前页</button></div><p data-log-status role="status"></p><div data-log-entries></div><p class="meta">内存最多保留 2000 条；每次读取一页，页面保留最近 300 条。导出不含密钥、文章或模型响应。</p></details>`;
    const find=s=>host.querySelector(s);let batch=null,busy=false,paused=false,cursor=null,entries=[],filterVersion=0;
    const status=find('[data-recovery-status]'),results=find('[data-recovery-results]'),logState=find('[data-log-status]');
    const active=()=>batch&&['checking','monitoring'].includes(batch.status);
    const labels={checking:'检查中',testing:'测试连接',dispatching:'启动中',queued:'已排队',running:'执行中',succeeded:'成功',failed:'失败',skipped:'已跳过',cancelled:'已取消'};
    function show(data){
      if(signal.aborted)return;batch=data;
      find('[data-recover]').disabled=busy||active();find('[data-migrate-run]').disabled=busy||active();
      status.textContent=data.id?`恢复 ${data.id} · ${active()?'进行中':data.status==='handed_off'?'任务继续运行，请查看任务列表':'检查结束'}`:'';
      results.innerHTML=(data.checks||[]).map(diagnostic).join('')+(data.items||[]).map(j=>`<article class="recovery-item"><strong>任务 #${safe(j.job_id)} · ${safe(labels[j.status]||j.status)}</strong>${j.retry_job_id?`<p>接续任务 #${safe(j.retry_job_id)} · 方案 #${safe(j.new_variant_id)}${j.total!=null?` · ${j.done}/${j.total}`:''}</p>`:''}${j.historical?`<details><summary>历史错误</summary>${diagnostic(j.historical)}</details>`:''}${j.connection?`<details><summary>本次连接测试</summary>${diagnostic(j.connection)}</details>`:''}${j.diagnostics?diagnostic(j.diagnostics):''}${j.diagnostics?.category==='uncertain'?`<button class="ghost" data-confirm-job="${safe(j.job_id)}">确认可能再次计费并重试此任务</button>`:''}</article>`).join('');
    }
    const recoveryPoll=poll(async()=>show(await api('/api/admin/recovery'+(batch?.id?'/'+batch.id:''))),{paused:()=>busy||batch&&!active(),onState:s=>{if(s.error)pollStatus(status,s);}});
    async function start(body={}){
      if(busy||active()||signal.aborted)return;
      busy=true;find('[data-recover]').disabled=true;find('[data-migrate-run]').disabled=true;
      try{show(await api('/api/admin/recovery',{method:'POST',body:{request_id:crypto.randomUUID(),...body}}));}
      catch(e){if(!signal.aborted)status.textContent=e.message+'；请求不会自动重发，请刷新恢复状态核对。';}
      finally{busy=false;if(!signal.aborted){find('[data-recover]').disabled=!!active();find('[data-migrate-run]').disabled=!!active();recoveryPoll.refresh().catch(()=>{});}}
    }
    function filters(){const q=new URLSearchParams();for(const [key,attr] of [['level','level'],['job_id','job'],['error_id','error']]){const v=find('[data-log-'+attr+']').value;if(v)q.set(key,v);}for(const key of ['since','until']){const v=find('[data-log-'+key+']').value;if(v)q.set(key,Date.parse(v)/1000);}return q;}
    const logPoll=poll(async()=>{
      const version=filterVersion,q=filters();if(cursor!==null)q.set('after',cursor);
      const data=await api('/api/admin/runtime-logs?'+q);
      if(signal.aborted||version!==filterVersion)return;
      if(data.reset)entries=[];cursor=data.next_cursor;entries=[...entries,...data.entries].slice(-300);
      find('[data-log-entries]').innerHTML=entries.map(e=>`<article class="recovery-log"><span class="meta">${safe(e.timestamp)} · ${safe(e.level)} · ${safe(e.operation)}${e.job_id?' · 任务 #'+safe(e.job_id):''}</span>${diagnostic(e)}</article>`).join('')||'<p>暂无符合筛选的日志。</p>';
      find('[data-log-more]').disabled=!data.has_more;
      logState.textContent=data.dropped?'较早日志已从有界缓冲区移除。':data.has_more?'还有后续日志，可读取下一页。':'已读取最新日志。';
    },{paused:()=>paused||!find('[data-runtime-logs]').open,onState:s=>{if(s.error)pollStatus(logState,s);}});
    on(host,'click',async e=>{
      const b=e.target.closest('button');if(!b||b.disabled)return;
      try{
        if(b.matches('[data-recover]'))await start();
        if(b.matches('[data-confirm-job]')&&confirm('上游结果未确认，重新调用可能再次计费。已保存步骤会保留。确认重试此任务？'))await start({job_ids:[Number(b.dataset.confirmJob)],confirm_retry:true});
        if(b.matches('[data-load-profiles]')){b.disabled=true;try{const r=await api('/api/admin/model-profiles');if(!signal.aborted)find('[data-replacement]').innerHTML='<option value="">请选择目标模型</option>'+r.profiles.filter(p=>p.available).map(p=>`<option value="${safe(p.id)}">${safe(p.name)} · ${safe(p.model)}</option>`).join('');}finally{b.disabled=false;}}
        if(b.matches('[data-migrate-run]')){
          const ids=find('[data-migration-jobs]').value.split(/[,，\s]+/).filter(Boolean).map(Number),pid=find('[data-replacement]').value;
          if(!ids.length||ids.some(x=>!Number.isSafeInteger(x)||x<=0)||!pid)throw new Error('请填写任务编号并选择有效模型。');
          if(!confirm('为所选任务创建新的模型方案并生成内容，保留旧文章和旧实验绑定。继续？'))return;
          const tasks=await api('/api/admin/jobs'),mapping={};for(const id of ids){const job=tasks.jobs.find(j=>j.id===id);if(!job)throw new Error('任务不在最近列表中，请刷新后选择。');mapping[job.variant_id]=pid;}
          await start({job_ids:ids,replacement_profiles:mapping,confirm_migration:true});
        }
        if(b.matches('[data-log-pause]')){paused=!paused;b.textContent=paused?'继续自动刷新':'暂停自动刷新';if(!paused)await logPoll.refresh();}
        if(b.matches('[data-log-filter]')){filterVersion++;cursor=null;entries=[];await logPoll.refresh();}
        if(b.matches('[data-log-more]'))await logPoll.refresh();
        if(b.matches('[data-log-export]')){const a=document.createElement('a'),url=URL.createObjectURL(new Blob([JSON.stringify(entries,null,2)],{type:'application/json'}));a.href=url;a.download='runtime-logs.json';a.click();URL.revokeObjectURL(url);}
      }catch(err){if(!signal.aborted)status.textContent=err.message;}
    });
    on(find('[data-runtime-logs]'),'toggle',()=>{if(find('[data-runtime-logs]').open)logPoll.refresh().catch(()=>{});});
    return {start,render,show};
  }
  return {mount,render};
})();

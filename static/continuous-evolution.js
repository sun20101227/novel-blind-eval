/* Continuous research controls. Publication always uses the existing admin API. */
globalThis.EvolutionLoop = {
  setup({$, api, poll, toast, sessionReady}) {
    const root='/api/admin/evolution', esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
    let initialized=false, loading=false;
    async function refresh(){
      if(loading)return;loading=true;
      try{
        const [state,candidates,releases]=await Promise.all([api(root+'/continuous'),api(root+'/candidates'),api(root+'/releases')]);
        if(!initialized){
          const [overview,datasets]=await Promise.all([api('/api/admin/overview'),api(root+'/datasets')]);
          $('#loopBase').innerHTML=(overview.variants||[]).filter(v=>v.kind==='prompt'&&v.status==='approved').map(v=>`<option value="${Number(v.id)}">${esc(v.name)}</option>`).join('');
          $('#loopHoldout').innerHTML=datasets.datasets.filter(d=>d.source==='holdout'&&d.status==='approved').map(d=>`<option value="${Number(d.id)}">${esc(d.name)} · ${d.cases} 个案例</option>`).join('');
          $('#loopBase').value=state.settings.base_variant_id;$('#loopHoldout').value=state.settings.holdout_dataset_id;
          $('#loopEnabled').checked=state.settings.enabled;$('#loopDaily').value=state.settings.daily_calls;initialized=true;
        }
        $('#loopState').textContent=state.settings.enabled?'持续研究已启用；等待新反馈或按预算处理队列。':'持续研究已暂停。';
        const byId=new Map(candidates.candidates.map(c=>[c.id,c]));
        $('#loopRuns').innerHTML=state.runs.filter(r=>!r.plan_id).map(r=>{
          const c=byId.get(r.candidate_id)||{};
          return `<article class="evo-row"><b>${esc(c.name)} · ${esc(r.status)}</b><p class="meta">调用 ${r.calls} 次 · 已知 token ${r.tokens} · ${esc(r.error||'')}</p><p>${esc(r.assessment?JSON.stringify(r.assessment.strata):'尚未完成成对比较')}</p><p class="meta">分层差值为模型量表代理信号，不代表真人质量提升。</p><div class="evo-actions">${r.status==='failed'?`<button data-evolution-action="retry" data-id="${r.id}">核对后继续</button>`:''}${r.assessment?.eligible&&c.status==='draft'?`<button data-evolution-action="approve" data-id="${r.candidate_id}">批准候选</button>`:''}${c.status==='approved'?`<button data-evolution-action="publish" data-id="${r.candidate_id}">启用为正式写法</button>`:''}<button data-evolution-action="inspect" data-id="${r.id}">查看正文与评测</button></div></article>`;
        }).join('')||'<p>尚无连续研究运行。</p>';
        $('#loopReleases').innerHTML=releases.releases.filter(r=>r.status==='active').map(r=>`<p>正式写法 #${r.variant_id} · ${esc(r.version)} <button data-evolution-action="rollback" data-id="${r.id}">回滚并停用</button></p>`).join('');
      }catch(e){toast(e.message);}finally{loading=false;}
    }
    $('#loopSave').onclick=async()=>{const b=$('#loopSave');b.disabled=true;try{await api(root+'/continuous',{method:'PUT',body:{enabled:$('#loopEnabled').checked,base_variant_id:Number($('#loopBase').value),holdout_dataset_id:Number($('#loopHoldout').value),daily_calls:Number($('#loopDaily').value)}});await refresh();}catch(e){toast(e.message);}finally{b.disabled=false;}};
    $('#loopSeal').onclick=async()=>{const b=$('#loopSeal');b.disabled=true;try{
      const ids=$('#loopPremises').value.split(/[,，\s]+/).filter(Boolean).map(Number);
      const r=await api(root+'/datasets/holdout',{method:'POST',body:{premise_ids:ids}});
      await api(root+'/datasets/'+r.dataset.id+'/approve',{method:'POST',body:{}});initialized=false;await refresh();
    }catch(e){toast(e.message);}finally{b.disabled=false;}};
    $('#continuousEvolution').onclick=async e=>{
      const b=e.target.closest('[data-evolution-action]');if(!b||b.disabled)return;b.disabled=true;
      const action=b.dataset.evolutionAction,id=Number(b.dataset.id);
      try{
        if(action==='inspect'){$('#loopInspection').textContent=JSON.stringify(await api(root+'/runs/'+id),null,2);return;}
        const messages={retry:'已确认输出会复用。未确认请求再次发送可能重复计费，确认继续？',approve:'模型代理分数不等于真实质量提升。确认已检查正文和分层比较，批准该候选？',publish:'这会通过正式发布路径创建可生成文章的新写法。确认启用？',rollback:'这会停用此版本写法及文章，并取消进行中的生成任务。确认回滚？'};
        if(!confirm(messages[action]))return;
        const path=action==='retry'?`/runs/${id}/retry`:action==='rollback'?`/releases/${id}/rollback`:`/candidates/${id}/${action}`;
        await api(root+path,{method:'POST',body:action==='retry'?{confirm_retry:true}:{}});await refresh();
      }catch(err){toast(err.message);}finally{b.disabled=false;}
    };
    sessionReady.then(()=>{poll(refresh,{interval:5000});}).catch(e=>toast(e.message));
  }
};

/* Existing plan API only; formal approval and publication remain explicit. */
globalThis.EvolutionPlans = {
  setup({$, api, sessionReady, toast, poll}) {
    const root = '/api/admin/evolution';
    const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
    const statuses = {waiting:'等待反馈或下一轮',proposing:'正在提议候选',evaluating:'正在模型比较',generating_reviews:'正在生成全新对照正文',awaiting_readers:'等待真人完成新票',paused:'已暂停',budget_wait:'预算已用完，等待 UTC 次日',retry_wait:'暂时失败，等待自动重试',needs_review:'需要核对后恢复',circuit_open:'连续失败或撤销，已停止',waiting_dependency:'复评接入尚未就绪',completed:'已完成授权轮数',awaiting_approval:'等待主管理员处理候选',archived:'已归档'};
    let canWrite = false, loading = null, busy = false, selected = '', plans = [], requestKey = '';
    function detail(plan, evidence, candidate) {
      const cycle = plan.cycles.at(-1);
      if (!cycle?.candidate_id) return `<h3>${esc(plan.name)}</h3><p>${esc(statuses[plan.status] || plan.status)}；尚未创建本轮候选。</p>`;
      const eligible = cycle.status === 'selected' && evidence.ready && evidence.eligible;
      const groups = (evidence.groups || []).map(g => `<li>案例 #${Number(g.case_id)} · ${Number(g.independent_readers || 0)}/${Number(plan.spec.min_readers)} 位独立读者 · ${g.ready ? (g.eligible ? '达到本组门槛' : '未达到本组门槛') : g.waiting_reason === 'fresh_readers' ? '等待双方全部章节的新票' : '等待全新对照正文生成'}${g.paired_delta == null ? '' : ' · 成对差值 ' + Number(g.paired_delta).toFixed(3)}</li>`).join('');
      return `<h3>${esc(plan.name)} · 候选 #${Number(cycle.candidate_id)}</h3><p>${esc(statuses[plan.status] || plan.status)}</p><p>仅计当前候选新生成双臂正文的完整成对新票；旧票、来源原评分、管理员代填不计入。</p><ul>${groups || '<li>尚未建立真人复评组，等待模型比较通过。</li>'}</ul><p>${eligible ? '本轮研究门槛已通过，仍未自动启用正式写法。' : '新票或评测门槛尚未通过，不能正式批准。'} 有限样本不代表普遍质量提升。</p><div class="evo-actions"><button data-plan-action="approve" data-id="${esc(plan.id)}" ${!canWrite || !eligible || candidate.status !== 'draft' ? 'disabled' : ''}>批准此候选</button>${candidate.status === 'approved' ? `<button data-plan-action="publish" data-id="${esc(plan.id)}" ${!canWrite || !eligible ? 'disabled' : ''}>启用为正式写法</button>` : ''}<span>${candidate.status === 'approved' ? '候选已批准，尚待明确启用。' : candidate.status === 'published' ? '候选已明确启用。' : '正式批准与启用需要主管理员账号或有效管理员 API 密钥。'}</span></div>`;
    }
    async function refresh() {
      if (busy) return;
      if (loading) return loading;
      loading = (async () => {
        const state = await api(root + '/plans');
        plans = state.plans;
        if (!selected || !plans.some(p => p.id === selected)) selected = plans[0]?.id || '';
        $('#planState').textContent = `${plans.length} 个独立计划 · 多计划共享每日上限 ${state.limits.daily_calls} 次 / ${state.limits.daily_tokens} 预留 token`;
        $('#planList').innerHTML = plans.map(p => `<article class="evo-row"><b>${esc(p.name)}</b><p>${esc(statuses[p.status] || p.status)} · ${p.enabled ? '已启用' : '未启用'} · ${p.cycles.length}/${p.spec.max_cycles} 轮 · 累计 ${p.usage.calls} 次 / ${p.usage.reserved_tokens} 预留 token</p>${p.error ? `<p>${esc(p.error)}</p>` : ''}<div class="evo-actions"><button data-plan-action="inspect" data-id="${esc(p.id)}">查看 ${esc(p.name)} 的新票证据</button><button data-plan-action="toggle" data-id="${esc(p.id)}" ${canWrite ? '' : 'disabled'}>${p.enabled ? '暂停' : '恢复'} ${esc(p.name)}</button>${['needs_review','circuit_open'].includes(p.status) ? `<button data-plan-action="retry" data-id="${esc(p.id)}" ${canWrite ? '' : 'disabled'}>核对后恢复 ${esc(p.name)}</button>` : ''}</div></article>`).join('') || '<p>尚无独立演进计划。</p>';
        const plan = plans.find(p => p.id === selected), cycle = plan?.cycles.at(-1);
        if (!plan) { $('#planDetail').innerHTML = ''; return; }
        if (!cycle?.candidate_id) { $('#planDetail').innerHTML = detail(plan, {}, {}); return; }
        const [evidence, candidate] = await Promise.all([api(root + '/candidates/' + cycle.candidate_id + '/reader-evidence'), api(root + '/candidates/' + cycle.candidate_id)]);
        if (selected === plan.id) $('#planDetail').innerHTML = detail(plan, evidence, candidate);
      })().catch(e => { $('#planState').textContent = '读取计划失败：' + e.message; $('#planDetail').innerHTML = ''; }).finally(() => { loading = null; });
      return loading;
    }
    $('#planForm').onsubmit = async event => {
      event.preventDefault();
      if (!canWrite || busy) return;
      const model = Number($('#planModelHoldout').value), reader = Number($('#planReaderHoldout').value);
      if (model === reader) { toast('请选择不同书籍的两个独立留出集。'); return; }
      busy = true; $('#planCreate').disabled = true;
      // Keep the key after an ambiguous HTTP failure, so a retry cannot duplicate a plan.
      requestKey ||= crypto.randomUUID();
      try {
        await loading;
        const result = await api(root + '/plans', {method:'POST',body:{request_key:requestKey,name:$('#planName').value.trim(),enabled:$('#planEnabled').checked,spec:{base_variant_id:Number($('#planBase').value),holdout_dataset_id:model,reader_dataset_id:reader,max_cycles:Number($('#planCycles').value)}}});
        selected = result.id; requestKey = ''; toast('独立计划已创建。');
      } catch(e) { toast(e.message); }
      finally { busy = false; $('#planCreate').disabled = false; await refresh(); }
    };
    $('#evolutionPlans').onclick = async event => {
      const button = event.target.closest('[data-plan-action]');
      if (!button || button.disabled || busy) return;
      const action = button.dataset.planAction, plan = plans.find(p => p.id === button.dataset.id);
      if (!plan) return;
      if (action === 'inspect') { selected = plan.id; await refresh(); return; }
      if (!canWrite) return;
      const messages = {retry:'已确认结果会复用。只有核对过未确认请求、并接受再次发送可能重复计费后才能恢复。确认继续？',approve:'确认已审阅此候选全新正文和完整成对新票，批准候选？此操作不会启用正式写法。',publish:'确认把已批准候选启用为正式写法？'};
      if (messages[action] && !confirm(messages[action])) return;
      busy = true; button.disabled = true;
      try {
        await loading;
        if (action === 'toggle') await api(root + '/plans/' + encodeURIComponent(plan.id), {method:'PUT',body:{enabled:!plan.enabled}});
        else if (action === 'retry') await api(root + '/plans/' + encodeURIComponent(plan.id) + '/retry', {method:'POST',body:{confirm_retry:true}});
        else if (['approve','publish'].includes(action)) await api(root + '/candidates/' + plan.cycles.at(-1).candidate_id + '/' + action, {method:'POST',body:{}});
      } catch(e) { toast(e.message); }
      finally { busy = false; await refresh(); }
    };
    sessionReady.then(async ({user,admin_api_key}) => {
      canWrite = admin_api_key === true || user?.is_primary_admin === true;
      $('#planPermission').textContent = canWrite ? '已获得管理权限：可创建、启停和批准；正式启用仍需单独确认。' : '只读管理员：可查看计划与证据；创建、启停、正式批准及启用需要主管理员账号或有效管理员 API 密钥。';
      const [overview, data] = await Promise.all([api('/api/admin/overview'), api(root + '/datasets')]);
      $('#planBase').innerHTML = overview.variants.filter(v => v.kind === 'prompt' && v.status === 'approved' && !v.internal).map(v => `<option value="${v.id}">${esc(v.name)}</option>`).join('');
      const options = data.datasets.filter(d => d.source === 'holdout' && d.status === 'approved').map(d => `<option value="${d.id}">${esc(d.name)} · #${d.id}</option>`).join('');
      $('#planModelHoldout').innerHTML = $('#planReaderHoldout').innerHTML = options;
      $('#planFields').disabled = !canWrite;
      await refresh(); poll(refresh, {interval:5000});
    }).catch(e => { $('#planPermission').textContent = '无法加载计划权限：' + e.message; });
    return {refresh};
  }
};

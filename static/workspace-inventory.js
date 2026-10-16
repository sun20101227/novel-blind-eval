/* Aggregate metadata only; entering a reader page performs the real eligibility checks. */
// Page navigation re-evaluates page scripts in the same document.
var WorkspaceInventory = (() => {
  const number = n => Number.isSafeInteger(n) && n >= 0 ? n.toLocaleString() : '待核验';
  const labels = {completed:'已完成',generating:'生成中 / 排队',failed:'失败',paused:'暂停 / 等待预算',uncertain:'结果未确认',cancelled:'已取消',unknown:'未知状态'};
  const status = (counts, unit) => counts ? `<dl class="inventory-states">${Object.entries(labels).map(([key,label])=>`<div><dt>${label}</dt><dd>${number(counts[key])} ${unit}</dd></div>`).join('')}</dl>` : '';
  function plans(d) {
    if(d.plan_mode==='multiple')return `<p>全部计划 ${number(d.plan_prepared)} 场 · 其他准备 ${number(d.other_prepared)} 场</p><p class="meta">${number(d.plan_count)} 个计划（含 ${number(d.archived_plan_count)} 个已归档）。各计划共享库存目标，目标不累加；默认计划只是其中一部分。</p>`;
    if(d.plan_mode==='singleton')return `<p>旧版单例 ${number(d.plan_prepared)} 场 · 其他准备 ${number(d.other_prepared)} 场</p><p class="note">当前只检测到旧版单例库存；新增独立计划需先集成多计划版本。</p>`;
    return '<p class="note">库存计划能力待核验，请检查服务端版本；未按默认计划推算全站库存。</p>';
  }
  function mine(p, unit) {
    if (!p || !['no_reader','needs_validation','known'].includes(p.state)) return '<p class="inventory-personal">当前可读：待核验。</p>';
    if (p.state === 'no_reader') return '<p class="inventory-personal">当前可读：请使用管理员账号登录后查看，管理密钥没有读者身份。</p>';
    if (p.state === 'needs_validation') return `<p class="inventory-personal">当前可读：<strong>待核验</strong> · ${number(p.pending_validation)} ${unit}待检查。领取时复核来源权限、留出用途及计划状态。</p>`;
    return `<p class="inventory-personal">当前账号可用：<strong>${number(p.available)}</strong> ${unit}${p.articles === undefined ? '' : ` · ${number(p.articles)} 篇文章`}。</p>`;
  }
  function card(key, title, data, content, links, loading) {
    const unavailable = !data || data.state !== 'ok';
    return `<article class="card inventory-card" data-inventory-card="${key}"><h3>${title}</h3>${unavailable ? `<p class="inventory-metric">${loading ? '正在读取…' : '统计暂不可用'}</p><p class="meta">${loading ? '从已确认快照读取管理总量。' : '未能确认数量，请重试；这不代表库存为零。'}</p>` : content(data)}<div class="inventory-links">${links}</div></article>`;
  }
  function human(d) {
    const shared=d.scope==='server_public';
    return `<p class="inventory-metric"><strong>${number(shared?d.generated:null)}</strong> 场已生成公共内容</p><dl class="inventory-states"><div><dt>可评测</dt><dd>${number(shared?d.available:null)} 场</dd></div><div><dt>生成中 / 排队</dt><dd>${number(d.tasks?.generating)} 任务</dd></div><div><dt>失败</dt><dd>${number(d.tasks?.failed)} 任务</dd></div></dl>${shared?plans(d):'<p class="note">公共库存契约未就绪；旧版未领取数不能作为全站共享库存。</p>'+plans({...d,plan_prepared:undefined,other_prepared:undefined})}<p class="meta">全站待核验候选：${number(shared?d.pending_validation:null)} 场。公共内容可供不同读者独立评价，已领取不消耗库存。普通管理员只读，主管理员或有效管理员 API 密钥可配置。</p><details><summary>全站准备任务状态</summary>${status(d.tasks,'任务')}</details>${mine(d.personal,'场')}`;
  }
  function long(d) {
    return `<p class="inventory-metric"><strong>${number(d.group_states?.completed)}</strong> 组已生成对照</p><dl class="inventory-states"><div><dt>可评测</dt><dd>${number(d.scope==='server_public'?d.available:null)} 组</dd></div><div><dt>生成中 / 排队</dt><dd>${number(d.group_states?.generating)} 组</dd></div><div><dt>失败</dt><dd>${number(d.group_states?.failed)} 组</dd></div></dl><p>${number(d.groups)} 个实验组 · ${number(d.published_groups)} 组已送评</p><p>${number(d.versions)} 个生成版本 · ${number(d.generated_chapters)} 章（各版本累计）</p><p class="meta">${number(d.standalone_versions)} 个独立生成版本 / 准备任务。全站待核验候选：${number(d.scope==='server_public'?d.pending_validation:null)} 组。已发布对照供读者共享；已送评不等于当前可评测，领取时仍会复核来源与计划状态。版本、章节不折算为书本数；详情请查看长篇任务。</p><details><summary>实验组与版本存档状态</summary>${status(d.group_states,'组')}${status(d.version_states,'版本')}</details>${d.unknown_versions||d.invalid_publications?'<p class="note warn">部分历史版本或送评记录待核验。</p>':''}${mine(d.personal,'组')}`;
  }
  function render(data, loading=false) {
    return card('standard','AI vs AI',data?.standard,d=>
      `<p class="inventory-metric"><strong>${number(d.articles)}</strong> 篇可评 AI 文章</p><p>${number(d.possible_pairs)} 种可组成的对战</p><p class="meta">普通公开池；配对可共享文章，不是独立库存。真人对照及实验专用情境不计入。</p>${status(d.tasks,'任务')}${mine(d.personal,'种对战')}`,
      '<a href="/admin">管理文章与写法</a><a href="/">进入普通擂台</a>',loading) +
      card('human_ai','人工 vs AI',data?.human_ai,human,
        '<a href="/human-ai-inventory#inventoryForm">查看与管理人工 AI 库存计划</a><a href="/">进入擂台选择「人工片段 vs AI」</a>',loading) +
      card('long_form','长篇对照',data?.long_form,long,
        '<a href="/long-context">管理长篇实验</a><a href="/jobs#long-tasks">长篇进度、正文与重试</a><a href="/long-arena">进入长篇盲评</a>',loading);
  }
  function setup(ctx) {
    const { $, api, signal, on } = ctx, root = $('[data-workspace-inventory]');
    if (!root) return;
    root.innerHTML = '<div class="section-heading"><h2>评价内容与生成库存</h2><button class="ghost" data-inventory-refresh>刷新库存</button></div><p class="meta">卡片主体是管理员全站总量；下方单独显示当前登录账号的可用情况。</p><div class="inventory-grid"></div><p class="meta" data-inventory-status role="status"></p>';
    const grid=root.querySelector('.inventory-grid'), button=root.querySelector('[data-inventory-refresh]'), notice=root.querySelector('[data-inventory-status]');
    let flight=null;
    grid.innerHTML=render(null,true);
    function refresh() {
      if (flight || signal.aborted) return flight;
      button.disabled=true;notice.textContent='正在读取库存…';
      flight=(async()=>{
        try {
          const data=await api('/api/admin/workspace/inventory');
          if(signal.aborted)return;
          grid.innerHTML=render(data);
          notice.textContent='已更新；仅在进入页面或手动刷新时统计。';
        } catch(e) {
          if(signal.aborted)return;
          grid.innerHTML=render(null);
          notice.textContent='库存读取失败，请稍后重试。';
        } finally {
          flight=null;
          if(!signal.aborted)button.disabled=false;
        }
      })();
      return flight;
    }
    on(button,'click',refresh);
    refresh();
    return {refresh};
  }
  return { setup, render };
})();

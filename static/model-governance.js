window.ModelGovernanceEditor ||= class {
  constructor(root, api, on, signal) {
    this.root=root;this.api=api;this.signal=signal;this.busy=false;this.dirty=false;
    root.innerHTML=`<div class="section-heading"><div><h2>全站模型预算</h2><p class="section-caption">写作、摘要、演进和人工 AI 共用同一份额度，UTC 每日计算。</p></div><button class="ghost" data-governance-refresh>刷新用量</button></div>
      <p data-governance-summary role="status"></p><div class="settings-grid" data-unsaved>
      <label class="f"><span>每日模型请求总上限</span><input type="number" min="1" max="100000" data-governance-calls></label>
      <label class="f"><span>每日 token 预留总上限</span><input type="number" min="1" max="1000000000" data-governance-tokens></label></div>
      <p class="meta">失败、重试和未知结果也占额度。token 按输入和输出上限保守预留，不能当作服务商的精确账单。</p>
      <div class="actions"><button class="solid" data-governance-save>保存总上限</button><button class="ghost" data-governance-pause>暂停模型请求</button></div>
      <p data-governance-permission class="meta"></p><p data-governance-status role="status"></p>
      <details><summary>未确认的模型请求</summary><p class="meta">只有确认可能再次计费后才能解除保护。业务任务还需在原任务页恢复。</p><div data-governance-unknown></div></details>`;
    on(root,'input',()=>{this.dirty=true;});
    on(root,'click',e=>this.click(e));
  }
  field(name){return this.root.querySelector('[data-governance-'+name+']');}
  async load(){
    const data=await this.api('/api/admin/model-governance');
    if(this.signal.aborted)return;
    this.data=data;
    this.field('summary').textContent=`${data.day} UTC · 请求 ${data.used.calls} / ${data.limits.daily_calls} · token 预留 ${data.used.tokens} / ${data.limits.daily_tokens}${data.limits.paused?' · 已暂停新请求':''}`;
    if(!this.dirty){this.field('calls').value=data.limits.daily_calls;this.field('tokens').value=data.limits.daily_tokens;}
    for(const name of ['calls','tokens','save','pause'])this.field(name).disabled=!data.can_manage;
    this.field('pause').textContent=data.limits.paused?'恢复模型请求':'暂停模型请求';
    this.field('permission').textContent=data.can_manage?'已获得管理权限，可调整预算和确认未知结果。':'调整预算和确认未知结果需要主管理员账号或有效管理员 API 密钥。';
    App.motion.patch(this.field('unknown'),data.calls.filter(c=>['sending','uncertain'].includes(c.status)).map(c=>`<div class="service-block" data-motion-key="${esc(c.id)}"><p>${esc(c.subsystem)} · ${esc(c.created_at)} · ${c.active?'执行中':'结果未确认'} · 预留 ${esc(c.reserved_tokens)} token</p><button class="ghost" data-governance-ack="${esc(c.id)}" ${!data.can_manage||c.active?'disabled':''}>确认可能重复计费</button></div>`).join('')||'<p class="meta">最近 100 条记录中没有未知结果。</p>');
  }
  async click(e){
    const b=e.target.closest('button');if(!b||b.disabled||this.busy)return;
    const d=b.dataset;if(!Object.keys(d).some(k=>k.startsWith('governance')))return;
    this.busy=true;b.disabled=true;
    try{
      if(d.governanceSave!==undefined){
        const daily_calls=Number(this.field('calls').value),daily_tokens=Number(this.field('tokens').value);
        if(!Number.isInteger(daily_calls)||!Number.isInteger(daily_tokens)||daily_calls<1||daily_calls>100000||daily_tokens<1||daily_tokens>1000000000)throw Error('请填写范围内的整数上限');
        await this.api('/api/admin/model-governance',{method:'PUT',body:{daily_calls,daily_tokens}});
        this.dirty=false;App.saved(this.root.querySelector('[data-unsaved]'));
      }else if(d.governancePause!==undefined){
        await this.api('/api/admin/model-governance',{method:'PUT',body:{paused:!this.data.limits.paused}});
      }else if(d.governanceAck!==undefined){
        if(!confirm('上次请求可能已经计费。确认后再重试可能再次计费，是否继续？'))return;
        await this.api('/api/admin/model-governance/'+encodeURIComponent(d.governanceAck)+'/acknowledge',{method:'POST',body:{acknowledge_uncertain:true}});
      }
      await this.load();if(!this.signal.aborted)this.field('status').textContent='状态已更新。';
    }catch(err){if(!this.signal.aborted)this.field('status').textContent=err.message;}
    finally{this.busy=false;b.disabled=false;}
  }
};

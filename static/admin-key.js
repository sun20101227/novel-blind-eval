window.AdminKeyEditor ||= class {
  constructor(root, api, on, signal, access=null, onRevoke=()=>{}, canManage=()=>false) {
    this.root=root; this.api=api; this.signal=signal; this.exists=false; this.busy=false;
    this.access=access;this.onRevoke=onRevoke;this.canManage=canManage;
    on(root,'click',e=>this.click(e));
    signal.addEventListener('abort',()=>this.clear(),{once:true});
  }
  clear(){const field=this.root.querySelector('[data-key-value]');if(field)field.value='';const reveal=this.root.querySelector('[data-key-reveal]');if(reveal)reveal.hidden=true;}
  async load(){this.clear();this.render(await this.api('/api/admin/system/admin-api-key'));}
  render(data){
    if(this.signal.aborted)return;
    this.exists=data.exists;
    this.root.innerHTML=`<div class="section-heading"><div><h2>管理员 API 密钥</h2><p class="section-caption">让脚本和管理工具安全连接你的站点。</p></div><span class="mini-badge">${data.exists?'已启用':'未启用'}</span></div>
      <p>此密钥权限等同主管理员，可调用全部管理接口，包括账户、模型与全站预算、生成任务、云盘和更新。它独立于登录密码与自动上传令牌，请像主管理员密码一样保管。</p>
      <p class="meta">${data.exists?`${esc(data.masked_key)} · 创建于 ${esc(new Date(data.created_at).toLocaleString())}`:'尚未生成密钥。生成后只显示一次完整内容。'}</p>
      <p class="meta">调用时使用请求头 <code>X-API-Key: &lt;管理员 API 密钥&gt;</code>，接口地址以 <code>/api/admin/</code> 开头。</p>
      <p class="meta">生成、重置和撤销需要主管理员账号或当前有效管理员 API 密钥。服务器管理口令与其他管理员仅可查看状态。</p>
      <div class="actions"><button class="solid" data-key-generate ${this.canManage()?'':'disabled'}>${data.exists?'重置密钥':'生成密钥'}</button><button class="ghost danger" data-key-revoke ${data.exists&&this.canManage()?'':'disabled'}>撤销密钥</button></div>
      <div class="key-reveal note" data-key-reveal hidden><label class="f"><span>完整密钥（仅本次显示）</span><textarea rows="2" readonly autocomplete="off" spellcheck="false" data-key-value></textarea></label><p class="meta">请保存到你的凭据管理工具。关闭或离开此页后无法再次查看。在本页使用的密钥仅留在标签页内存，刷新即清除。</p><div class="actions"><button class="ghost" data-key-copy>复制密钥</button><button class="ghost" data-key-use>在本页使用</button><button class="ghost" data-key-close>已保存，关闭显示</button></div></div>
      <p class="status" data-key-status role="status"></p>`;
  }
  async click(e){
    const button=e.target.closest('button');if(!button||button.disabled||this.busy)return;
    const d=button.dataset, status=this.root.querySelector('[data-key-status]');
    if((d.keyGenerate!==undefined||d.keyRevoke!==undefined)&&!this.canManage())return;
    if(d.keyClose!==undefined){this.clear();this.root.querySelector('[data-key-generate]').focus();return;}
    this.busy=true;button.disabled=true;status.textContent='';
    try{
      if(d.keyCopy!==undefined){await navigator.clipboard.writeText(this.root.querySelector('[data-key-value]').value);status.textContent='已复制密钥。';return;}
      if(d.keyUse!==undefined){await this.access.configure(this.root.querySelector('[data-key-value]').value,this.signal);if(!this.signal.aborted)status.textContent='已在当前标签页使用；刷新后需要重新输入。';return;}
      if(d.keyGenerate!==undefined){
        if(this.exists&&!confirm('重置后旧密钥立即失效，使用旧密钥的程序需要更新。继续？'))return;
        const stamp=this.access?.state().epoch;
        this.clear();const data=await this.api('/api/admin/system/admin-api-key/regenerate',{method:'POST',body:{}});
        if(this.signal.aborted)return;
        this.access?.rotated(data.key,stamp);
        this.render(data);if(this.signal.aborted)return;
        const field=this.root.querySelector('[data-key-value]');field.value=data.key;
        const reveal=this.root.querySelector('[data-key-reveal]');reveal.hidden=false;App.motion.enter(reveal);field.focus();field.select();
      }
      if(d.keyRevoke!==undefined){
        if(!confirm('撤销后程序不能再使用此密钥调用管理接口。已经启动的任务请在任务页取消。继续？'))return;
        const state=this.access?.state();
        this.clear();const result=await this.api('/api/admin/system/admin-api-key',{method:'DELETE'});
        if(this.signal.aborted)return;
        this.render(result||{exists:false});
        if(state?.configured&&state.epoch===this.access.state().epoch){this.access.clear();this.onRevoke();}
        if(!this.signal.aborted)this.root.querySelector('[data-key-status]').textContent='密钥已撤销。';
      }
    }catch(err){if(!this.signal.aborted)status.textContent=err.message;}finally{this.busy=false;button.disabled=false;}
  }
};

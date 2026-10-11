// 快速配置和就绪检查：填地址和 API Key 一步配好模型；逐项说清楚人工 vs AI、长篇、自动任务还差什么。
window.SetupAssistant ||= class {
  constructor(root, api, on, signal, onConfigured) {
    this.root=root; this.api=api; this.signal=signal; this.onConfigured=onConfigured; this.busy=false; this.groupId=''; this.catalog=[];
    on(root,'click',e=>this.click(e));
    on(root,'submit',e=>{e.preventDefault();this.quick();});
  }
  async load(){
    if(this.signal.aborted)return;
    if(!this.root.querySelector('[data-quick-form]'))this.render();
    await this.check(false);
  }
  render(){
    this.root.innerHTML=`<div class="section-heading"><div><h2>快速配置</h2><p class="section-caption">填 API 地址和密钥，自动完成分组、选模型，测试成功后设为默认用途。测试会发送一条简短请求，可能计费。</p></div></div>
      <form class="service-block" data-quick-form>
        <label class="f"><span>API 地址</span><input name="base_url" type="text" value="https://api.yachiyo8000.cn" spellcheck="false" autocomplete="off"><small>填服务商给的根地址即可，例如 https://api.example.com 或 https://api.example.com/v1。</small></label>
        <label class="f"><span>API Key</span><input name="api_key" type="password" autocomplete="off" spellcheck="false"><small>只保存在服务器凭据目录，不写进云盘业务数据。</small></label>
        <label class="f"><span>模型 ID（可选）</span><input name="model" type="text" list="quickCatalog" spellcheck="false" autocomplete="off" placeholder="不填则先获取模型目录再选"><datalist id="quickCatalog"></datalist><small>服务商不提供模型目录时必须填写；会先试调用一次确认可用。</small></label>
        <label class="f"><span>接口协议</span><select name="protocol"><option value="openai">OpenAI 兼容（大多数中转站）</option><option value="anthropic">Anthropic</option><option value="gemini">Gemini</option></select></label>
        <div class="actions"><button class="solid" type="submit" data-quick-run>一键配置并测试</button></div>
        <ol class="setup-steps" data-quick-steps hidden></ol>
      </form>
      <div class="service-block"><div class="section-heading"><h3>就绪检查</h3><div class="actions"><button class="ghost" type="button" data-check>重新检查</button><button class="ghost" type="button" data-check-library>检查公共书库</button></div></div>
        <div data-readiness><p class="meta">正在检查…</p></div></div>`;
  }
  steps(list){
    const box=this.root.querySelector('[data-quick-steps]');
    box.innerHTML=list.map(s=>`<li data-ok="${s.ok}"><span aria-hidden="true">${s.ok?'✓':'✗'}</span> ${esc(s.message)}</li>`).join('');
    box.hidden=!list.length;
  }
  async quick(){
    if(this.busy)return;
    const form=this.root.querySelector('[data-quick-form]'), data=Object.fromEntries(new FormData(form));
    const body={protocol:data.protocol};
    for(const k of ['base_url','api_key','model'])if(data[k].trim())body[k]=data[k].trim();
    if(this.groupId)body.group_id=this.groupId;      // 两阶段配置始终复用已保存分组；后端隔离有变更的凭据
    const button=form.querySelector('[data-quick-run]');
    this.busy=true;button.disabled=true;button.textContent='正在配置…';
    this.steps([{ok:true,message:'正在保存分组、获取目录并试调用，最长约一分钟…'}]);
    try{
      const out=await this.api('/api/admin/setup/quick',{method:'POST',body});
      if(this.signal.aborted)return;
      if(out.group_id){
        this.groupId=out.group_id;
        // 只清除这次已保存的值，保留等待响应期间用户新输入的密钥。
        if(form.querySelector('[name=api_key]').value.trim()===(data.api_key||'').trim())form.querySelector('[name=api_key]').value='';
      }
      let list=out.steps||[];
      if(out.needs_model){
        this.catalog=out.catalog||[];
        form.querySelector('#quickCatalog').innerHTML=this.catalog.map(m=>`<option value="${esc(m)}">`).join('');
        list=list.concat([{ok:false,message:`已获取 ${this.catalog.length} 个模型，请在「模型 ID」里选择一个，再点一次「一键配置并测试」`}]);
        form.querySelector('[name=model]').focus();
      }
      this.steps(list);
      if(out.ok&&this.onConfigured)await this.onConfigured();
      await this.check(false);
    }catch(err){if(!this.signal.aborted)this.steps([{ok:false,message:err.message}]);}
    finally{this.busy=false;button.disabled=false;button.textContent='一键配置并测试';}
  }
  async check(library){
    const box=this.root.querySelector('[data-readiness]');if(!box)return;
    if(library)box.insertAdjacentHTML('afterbegin','<p class="meta" data-checking>正在读取公共书库…</p>');
    try{
      const out=await this.api('/api/admin/setup/readiness'+(library?'?library=1':''));
      if(this.signal.aborted)return;
      const mark={ok:'✓',warning:'!',error:'✗'};
      box.innerHTML=out.features.map(f=>`<div class="readiness-feature" data-ready="${f.ready}"><h4>${esc(f.title)} · ${!f.ready?'还不能用':f.items.some(i=>i.level==='warning')?'可以使用，有提醒':'可以使用'}</h4><ul>${f.items.map(i=>`<li data-level="${esc(i.level)}"><span aria-hidden="true">${mark[i.level]||'·'}</span> ${esc(i.message)}${!i.ok&&i.fix?` <a href="${esc(i.fix)}">去处理</a>`:''}</li>`).join('')}</ul></div>`).join('');
    }catch(err){if(!this.signal.aborted)box.innerHTML=`<p class="status">${esc(err.message)}</p>`;}
  }
  async click(e){
    const button=e.target.closest('button');if(!button||button.disabled)return;
    if(button.dataset.check!==undefined||button.dataset.checkLibrary!==undefined){
      button.disabled=true;
      try{await this.check(button.dataset.checkLibrary!==undefined);}finally{button.disabled=false;}
    }
  }
};

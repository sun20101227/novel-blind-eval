window.ModelServicesEditor ||= class {
  constructor(root, api, timers) {
    this.root=root; this.api=api; this.timers=timers; this.data=null; this.editRevision=0; this.loadRevision=0;this.removal=null;this.dirtyForms=new Set();this.testing=new Set();this.busy=false;
    root.addEventListener('click', e=>this.click(e));
    root.addEventListener('input', e=>{this.changed(e);if(e.target.matches('[data-model-search]'))this.filter(e.target.value);});
    root.addEventListener('change', e=>{this.changed(e);this.selectionState();this.routingState();});
  }
  changed(e){if(e.target.matches('[data-model-search]'))return;this.editRevision++;const form=e.target.closest('[data-unsaved]');if(form)this.dirtyForms.add(form);}
  saved(form){if(form){App.saved(form);this.dirtyForms.delete(form);}this.dirtyForms.forEach(f=>{if(!f.isConnected)this.dirtyForms.delete(f);});if(!this.dirtyForms.size)this.editRevision=0;}
  async load(refresh=false, force=false, background=false) {
    const revision=++this.loadRevision, edits=this.editRevision;
    const apply=data=>{
      if(revision!==this.loadRevision||!this.root.isConnected)return false;
      this.data=data;
      if(edits===this.editRevision&&(!background||!this.editRevision)&&!this.root.querySelector('dialog[open]'))this.render();
      else {const status=this.root.querySelector('[data-model-message]');if(status)status.textContent='目录状态已更新；正在编辑的内容已保留，保存后显示新目录。';}
      return true;
    };
    if(!apply(await this.api('/api/admin/model-groups')))return;
    if(refresh){
      const stale=this.data.groups.filter(g=>g.enabled&&g.key_set&&!g.discovering&&(force||!g.catalog_valid||Date.now()/1000-g.discovered_at>900));
      const results=await Promise.allSettled(stale.map(g=>this.api(`/api/admin/model-groups/${g.id}/discover`,{method:'POST'})));
      const failed=results.filter(r=>r.status==='rejected');if(failed.length)throw new Error(`${failed.length} 个分组未能获取目录：${failed[0].reason.message}`);
      if(stale.length&&!apply(await this.api('/api/admin/model-groups')))return;
    }
    if(this.data.groups.some(g=>g.discovering)&&this.timers)this.timers(()=>{if(revision===this.loadRevision)this.load(false,false,true).catch(()=>{});},1500);
  }
  filter(value){let visible=0;this.root.querySelectorAll('[data-catalog-item]').forEach(e=>{e.hidden=!e.dataset.catalogItem.toLowerCase().includes(value.toLowerCase());if(!e.hidden)visible++;});const empty=this.root.querySelector('[data-search-empty]');if(empty)empty.hidden=visible>0;}
  selectionState(){const picks=[...this.root.querySelectorAll('[data-pick-group]:checked:not(:disabled)')];const button=this.root.querySelector('[data-add-models]');if(button){button.disabled=!picks.length||this.busy;button.textContent=picks.length?`添加选中的 ${picks.length} 个模型`:'先选择模型';}}
  routingState(){this.root.querySelectorAll('[data-route]').forEach(select=>{const generation=this.root.querySelector('[data-route="generation"]')?.value;const id=select.value||(select.dataset.route!=='generation'?generation:'');const model=this.data.profiles.find(p=>p.id===id);const text=model?(model.available?`使用：${model.name} · ${this.data.groups.find(g=>g.id===model.group_id)?.name||'旧分组'}`:'此模型不可用，请重新选择'):'尚未设置生成默认模型';const label=select.closest('label')?.querySelector('[data-route-help]');if(label)label.textContent=text;});}
  picked(g,model){return this.data.profiles.some(p=>p.group_id===g.id&&p.model===model&&p.snapshot.protocol===g.protocol);}
  testState(p){return this.testing.has(p.id)?'测试中，请等待本次结果（可能计费）':p.test_error?'测试失败：'+p.test_error:p.tested_at?'测试通过 · '+new Date(p.tested_at).toLocaleString()+' · '+(p.test_elapsed||0).toFixed(2)+' 秒':'尚未测试；选择为默认用途前建议先测试';}
  options(selected,empty='继承生成默认模型'){
    const usable=this.data.profiles.filter(p=>p.available);
    const unavailable=selected&&!usable.some(p=>p.id===selected)?`<option value="${esc(selected)}" selected disabled>${esc(this.data.profiles.find(p=>p.id===selected)?.name||'原模型已移除')} · 不可用，请重新选择</option>`:'';
    return `<option value="">${empty}</option>`+unavailable+usable.map(p=>`<option value="${esc(p.id)}" ${p.id===selected?'selected':''}>${esc(p.name)} · ${esc(this.data.groups.find(g=>g.id===p.group_id)?.name||'')}</option>`).join('');
  }
  async removePreview(kind,id){
    const turn=Symbol();this.removeTurn=turn;
    const root=kind==='group'?'model-groups':'model-profiles';
    const impact=await this.api(`/api/admin/${root}/${id}/deletion`);
    if(!this.root.isConnected||this.removeTurn!==turn)return;
    this.removal=impact;
    const names={generation:'生成默认模型',analysis:'素材处理模型',improvement:'反馈改进模型'};
    const dialog=this.root.querySelector('[data-remove-dialog]');
    dialog.querySelector('[data-remove-content]').innerHTML=`<h2 id="modelRemoveTitle">${kind==='group'?'删除 API Key 分组':'移除已选模型'}：${esc(impact.name)}</h2><p>${kind==='group'?`将移除该组的 ${impact.profiles.length} 个已选模型，并清除该组当前保存的密钥。`:'将移除此模型绑定；分组密钥和目录保留，可以重新从目录添加。'}</p>${impact.routes.length?`<p class="note warn">受影响的默认用途：${impact.routes.map(k=>names[k]||esc(k)).join('、')}。请在删除后重新选择，不会自动替换为其他模型。</p>`:''}<p>有 ${impact.schemes} 个已有评测方案引用这些模型。历史文章、评分、实验与配置快照保留；相关任务的后续调用将暂停，已发送的请求仍可能完成并计费。</p><p class="meta">仅暂时不用时，可取消并使用“停用”。删除后重新添加会创建新的配置，旧方案不会自动改绑。</p>`;
    dialog.querySelector('[data-remove-message]').textContent='';
    App.motion.openDialog(dialog);
  }
  render(){
    const {groups,profiles,routing,default_url}=this.data;
    App.motion.patch(this.root,`<div class="section-heading"><div><h2>模型服务</h2><p class="section-caption">连接分组 → 获取目录 → 选择模型 → 测试 → 保存默认用途。测试会发送一条简短请求，可能计费。</p></div><button class="ghost" data-refresh>获取所有分组目录</button></div>
      <p class="status" data-model-message role="status"></p><details class="service-block"><summary>新增分组的默认地址</summary><div data-unsaved><label class="f"><span>默认 API 地址</span><input type="text" id="gatewayBase" value="${esc(default_url)}" spellcheck="false"><small>默认目录：https://api.yachiyo8000.cn/v1/models。此设置用于新增分组；已有分组地址保持固定。</small></label><button class="ghost" data-default-save>保存默认地址</button></div></details>
      <section class="service-block"><h3>1 · 连接 API Key 分组</h3><p class="meta">每组独立获取目录。同名模型也会保留分组身份。密钥只在服务器凭据配置中保存。</p>
      <div class="group-list">${groups.map(g=>`<details class="group-card" data-motion-key="group-${g.id}"><summary><span><strong>${esc(g.name)}</strong><small>${g.key_set?'已设置密钥':'未设置密钥'} · ${g.enabled?'启用':'停用'} · ${g.catalog.length+(g.manual_models||[]).length} 个模型</small></span><span class="mini-badge">${g.discovering?'正在获取':g.error?'获取失败':!g.enabled?'已停用':g.catalog_valid?'目录已获取':'尚未获取'}</span></summary><div class="details-content" data-group-form="${g.id}" data-unsaved>
        ${this.groupFields(g)}<p class="status" role="status">${esc(g.error||'最近获取：'+(g.discovered_at?new Date(g.discovered_at*1000).toLocaleString():'尚未获取'))}</p>
        <div class="actions"><button class="solid" data-save-group="${g.id}">保存并获取目录</button><button class="ghost" data-discover="${g.id}" ${g.discovering?'disabled':''}>获取模型目录</button><button class="ghost danger" data-delete-group="${g.id}">删除分组</button></div></div></details>`).join('')}</div>
      <details class="group-card" data-motion-key="group-new"><summary>＋ 添加 API Key 分组</summary><div class="details-content" data-group-form="new" data-unsaved>${this.groupFields({name:'',base_url:default_url,protocol:'openai',enabled:true})}<button class="solid" data-save-group="new">添加并获取目录</button></div></details></section>
      <section class="service-block"><div class="section-heading"><h3>2 · 从目录选择模型</h3><label><span class="sr-only">搜索模型</span><input type="search" data-model-search placeholder="搜索模型名称或分组"></label></div><p class="meta">先在分组中获取目录，再勾选需要使用的模型。添加模型只保存配置，不会生成文本；首次添加会建立生成默认模型，请在第 4 步核对。已添加的模型请在下方管理。</p>
      <div class="model-catalog" data-unsaved>${groups.filter(g=>g.enabled).map(g=>`<fieldset data-motion-key="catalog-${g.id}"><legend>${esc(g.name)} ${!g.catalog_valid?'· 目录待确认':''}</legend>${g.catalog.length?g.catalog.map(m=>`<label class="catalog-item" data-motion-key="catalog-${g.id}-${esc(m)}" data-catalog-item="${esc(m+' '+g.name)}"><input type="checkbox" data-pick-group="${g.id}" value="${esc(m)}" ${g.catalog_valid&&!this.picked(g,m)?'':'disabled'}><span>${esc(m)}${this.picked(g,m)?' · 已添加':''}</span></label>`).join(''):'<p class="meta">尚未获取模型。请检查该组状态并重新获取。</p>'}</fieldset>`).join('')||'<p class="empty-state">先添加一个密钥分组，再点击获取模型目录。</p>'}</div><p data-search-empty class="meta" hidden>没有匹配的模型，请换个关键词或获取目录。</p><button class="solid" data-add-models disabled>先选择模型</button></section>
      <section class="service-block"><h3>3 · 测试已选模型</h3><p class="meta">测试不会改动默认用途。保存参数会创建新版本，请重新测试；停用或移除默认模型后需要重新配置用途。</p>${profiles.map(p=>`<div class="model-profile" data-motion-key="profile-${p.id}"><div><strong>${esc(p.name)}</strong><p class="meta">${esc(groups.find(g=>g.id===p.group_id)?.name||'旧分组')} · ${esc(p.model)} · ${esc(p.snapshot.protocol)} · v${p.revision}${p.enabled?'':' · 已停用'}</p>${p.unavailable_reason?`<p class="status">暂不可用：${esc(p.unavailable_reason)}</p>`:''}<p class="meta">请求地址：${esc(p.request_url)}</p><p class="meta">${esc(this.testState(p))}</p></div><div class="actions"><button class="ghost" data-edit-model="${p.id}">参数</button><button class="ghost" data-test-model="${p.id}" ${p.available&&!this.testing.has(p.id)?'':'disabled'}>${this.testing.has(p.id)?'测试中…':'测试一次（可能计费）'}</button><button class="ghost" data-toggle-model="${p.id}" data-enabled="${!p.enabled}">${p.enabled?'停用':'启用'}</button><button class="ghost danger" data-delete-profile="${p.id}">移除</button></div></div>`).join('')||'<p class="meta">从上面的目录添加模型。</p>'}</section>
      <section class="service-block" data-unsaved><h3>4 · 保存默认用途</h3><p class="meta">生成用于写作；素材处理用于分析原文；反馈改进用于提炼下一版提示词。留空的后两项继承生成默认模型，不会自动替换失效模型。</p><div class="settings-grid">${[['generation','生成默认模型'],['analysis','素材处理模型'],['improvement','反馈改进模型']].map(([k,n])=>`<label class="f"><span>${n}</span><select data-route="${k}">${this.options(routing[k],k==='generation'?'请选择':'继承生成默认模型')}</select><small data-route-help></small></label>`).join('')}</div><button class="solid" data-save-routing>保存用途</button></section>
      ${(this.data.pending_cleanup||[]).map(g=>`<p class="note warn" data-motion-key="cleanup-${g.id}">${esc(g.name)} 已删除，服务器凭据仍待清理。<button class="ghost" data-cleanup-group="${g.id}">重试清理凭据</button></p>`).join('')}
      <dialog class="model-dialog" aria-labelledby="modelParameterTitle"><form method="dialog"><button class="ghost dialog-close" aria-label="关闭">关闭</button></form><div data-profile-editor></div><p class="status" data-dialog-message role="status"></p></dialog>
      <dialog class="model-dialog" data-remove-dialog aria-labelledby="modelRemoveTitle"><div data-remove-content></div><p class="status" data-remove-message role="status"></p><div class="actions"><form method="dialog"><button class="ghost">取消</button></form><button class="solid danger" data-confirm-remove>确认删除</button></div></dialog>`);
    this.filter(this.root.querySelector('[data-model-search]').value);this.selectionState();this.routingState();
  }
  groupFields(g){return `<div class="settings-grid"><label class="f"><span>分组名称</span><input type="text" name="name" maxlength="80" value="${esc(g.name)}"></label><label class="f"><span>API 根地址</span><input type="text" name="base_url" value="${esc(g.base_url)}" spellcheck="false"></label><label class="f"><span>目录接口</span><select name="protocol">${[['openai','OpenAI 兼容（默认中转站）'],['anthropic','Claude 原生'],['gemini','Gemini 原生']].map(([v,n])=>`<option value="${v}" ${g.protocol===v?'selected':''}>${n}</option>`).join('')}</select></label><label class="f"><span>API Key</span><input name="api_key" type="password" autocomplete="new-password" placeholder="${g.key_set?'留空保留密钥':'填写此分组密钥'}"></label></div><div class="actions"><label class="check"><input name="enabled" type="checkbox" ${g.enabled?'checked':''}> 启用</label><label class="check"><input name="clear_key" type="checkbox"> 清除该组密钥</label></div>`;}
  edit(p){
    const o=p.snapshot.parameters;
    this.root.querySelector('[data-profile-editor]').innerHTML=`<h2 id="modelParameterTitle">模型参数</h2><p class="meta">${esc(p.model)} · 修改输出参数会创建新版本，旧任务继续使用已固定版本。</p><div data-unsaved class="settings-grid"><label class="f"><span>显示名称</span><input type="text" name="profile_name" value="${esc(p.name)}"></label><label class="f"><span>调用协议</span><select name="call_protocol">${[['openai','OpenAI Chat'],['responses','OpenAI Responses'],['anthropic','Claude 原生'],['gemini','Gemini 原生']].map(([k,n])=>`<option value="${k}" ${p.snapshot.protocol===k?'selected':''}>${n}</option>`).join('')}</select></label><label class="f"><span>温度（留空使用服务商默认）</span><input name="temperature" type="number" step="0.1" min="0" max="2" value="${o.temperature??''}"></label><label class="f"><span>输出 token 上限</span><input name="max_tokens" type="number" min="256" max="128000" value="${o.max_tokens}"></label><label class="f"><span>超时（秒）</span><input name="timeout" type="number" min="10" max="900" value="${o.timeout}"></label><label class="f"><span>推理强度</span><select name="reasoning">${[['','服务商默认'],['low','低'],['medium','中'],['high','高']].map(([k,n])=>`<option value="${k}" ${o.reasoning===k?'selected':''}>${n}</option>`).join('')}</select></label><label class="check"><input name="stream" type="checkbox" ${o.stream?'checked':''}> 流式接收</label></div><button class="solid" data-save-model="${p.id}">保存模型参数</button>`;
    this.root.querySelector('[data-dialog-message]').textContent='';
    App.motion.openDialog(this.root.querySelector('dialog'));
  }
  async click(e){
    const b=e.target.closest('button');if(!b||b.disabled)return;
    const d=b.dataset;if(!Object.keys(d).length)return;
    if(this.busy||(d.confirmRemove!==undefined&&this.removalBusy))return;
    b.disabled=true;this.busy=true;
    const message=text=>{const el=this.root.querySelector('dialog[open] [data-dialog-message]')||this.root.querySelector('[data-model-message]');if(el){el.textContent=text;if(text&&el.closest('dialog[open]'))el.scrollIntoView({block:'nearest'});}};
    try{
      if(d.deleteGroup||d.deleteProfile){await this.removePreview(d.deleteGroup?'group':'profile',d.deleteGroup||d.deleteProfile);return;}
      if(d.cleanupGroup){const r=await this.api(`/api/admin/model-groups/${d.cleanupGroup}`,{method:'DELETE',body:{}});await this.load(false);message(r.warning||'凭据已清理。');return;}
      if(d.confirmRemove!==undefined){
        if(!this.removal)return;
        this.removalBusy=true;const impact=this.removal,dialog=this.root.querySelector('[data-remove-dialog]');
        try{
          const r=await this.api(`/api/admin/${impact.kind==='group'?'model-groups':'model-profiles'}/${impact.id}`,{method:'DELETE',body:{confirmation:impact.confirmation}});
          const form=impact.kind==='group'?this.root.querySelector(`[data-group-form="${impact.id}"]`):null;this.saved(form);
          await App.motion.closeDialog(dialog);this.root.querySelector('[data-refresh]')?.focus();this.removal=null;
          await this.load(false);message(r.warning||'已删除。历史数据已保留，请检查默认用途和相关任务。');
        }catch(err){dialog.querySelector('[data-remove-message]').textContent=err.message;}
        finally{this.removalBusy=false;}
        return;
      }
      if(d.editModel){this.edit(this.data.profiles.find(p=>p.id===d.editModel));return;}
      if(d.refresh!==undefined){message('正在按分组获取目录…');await this.load(true,true);return;}
      if(d.defaultSave!==undefined){await this.api('/api/admin/model-routing',{method:'PUT',body:{default_url:this.root.querySelector('#gatewayBase').value}});}
      if(d.saveGroup){const f=this.root.querySelector(`[data-group-form="${d.saveGroup}"]`),v=name=>f.querySelector(`[name="${name}"]`);const body={name:v('name').value,base_url:v('base_url').value,protocol:v('protocol').value,enabled:v('enabled').checked,clear_key:v('clear_key').checked};if(v('api_key').value)body.api_key=v('api_key').value;await this.api('/api/admin/model-groups'+(d.saveGroup==='new'?'':'/'+d.saveGroup),{method:d.saveGroup==='new'?'POST':'PUT',body});v('api_key').value='';v('clear_key').checked=false;if(d.saveGroup==='new')v('name').value='';}
      if(d.discover)await this.api(`/api/admin/model-groups/${d.discover}/discover`,{method:'POST'});
      if(d.addModels!==undefined){const picks=[...this.root.querySelectorAll('[data-pick-group]:checked')];if(!picks.length)throw new Error('请先勾选目录中的模型');for(const input of picks.filter(p=>!p.disabled)){const group=this.data.groups.find(g=>g.id===input.dataset.pickGroup);await this.api('/api/admin/model-profiles',{method:'POST',body:{group_id:group.id,model:input.value,protocol:group.protocol}});input.checked=false;}}
      if(d.testModel){this.testing.add(d.testModel);b.textContent='测试中…';message('正在测试，会发送一条简短模型请求；关闭页面不会撤回已发送的请求。');const r=await this.api(`/api/admin/model-profiles/${d.testModel}/test`,{method:'POST'});this.testing.delete(d.testModel);await this.load(false);message((r.ok?'测试通过：':'测试失败：')+r.message);return;}
      if(d.toggleModel)await this.api(`/api/admin/model-profiles/${d.toggleModel}`,{method:'PUT',body:{enabled:d.enabled==='true'}});
      if(d.saveRouting!==undefined){const body={};this.root.querySelectorAll('[data-route]').forEach(s=>body[s.dataset.route]=s.value);await this.api('/api/admin/model-routing',{method:'PUT',body});}
      if(d.saveModel){const f=this.root.querySelector('[data-profile-editor]'),v=n=>f.querySelector(`[name="${n}"]`);await this.api(`/api/admin/model-profiles/${d.saveModel}`,{method:'PUT',body:{name:v('profile_name').value,protocol:v('call_protocol').value,parameters:{temperature:v('temperature').value===''?null:Number(v('temperature').value),max_tokens:Number(v('max_tokens').value),timeout:Number(v('timeout').value),stream:v('stream').checked,reasoning:v('reasoning').value}}});await App.motion.closeDialog(this.root.querySelector('dialog'));}
      this.saved(d.saveModel?this.root.querySelector('[data-profile-editor] [data-unsaved]'):d.addModels!==undefined?this.root.querySelector('.model-catalog'):b.closest('[data-unsaved]'));await this.load(false);message('已保存。');if(d.saveModel)this.root.querySelector(`[data-edit-model="${d.saveModel}"]`)?.focus();
    }catch(err){message(err.message);}finally{if(d.testModel){this.testing.delete(d.testModel);b.textContent='测试一次（可能计费）';}this.busy=false;b.disabled=false;if(this.data&&this.root.querySelectorAll)this.selectionState();}
  }
};

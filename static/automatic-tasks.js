/* Shared named-task editor. API contracts are supplied by each task adapter. */
globalThis.AutomaticTasks = (()=>{
  const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  function fieldHTML(field){
    const common=`name="${esc(field.key)}" id="task-${esc(field.key)}" ${field.required?'required':''} ${field.min!==undefined?`min="${field.min}"`:''} ${field.max!==undefined?`max="${field.max}"`:''} ${field.step?`step="${field.step}"`:''} ${field.maxLength?`maxlength="${field.maxLength}"`:''}`;
    let input;
    if(field.type==='select')input=`<select ${common}>${field.options.map(([value,label])=>`<option value="${esc(value)}" ${String(field.value)===String(value)?'selected':''}>${esc(label)}</option>`).join('')}</select>`;
    else if(field.type==='textarea')input=`<textarea ${common} rows="4">${esc(field.value)}</textarea>`;
    else input=`<input ${common} type="${field.type||'text'}" value="${esc(field.value)}">`;
    return `<label class="f" data-task-field="${esc(field.key)}"><span>${esc(field.label)}</span>${input}${field.help?`<small>${esc(field.help)}</small>`:''}</label>`;
  }
  function rowHTML(item){
    return `<article class="job-row" data-motion-key="named-${esc(item.id)}"><div class="job-title"><h3>${esc(item.name)}</h3><span class="pill">${esc(item.state)}</span></div><dl class="task-facts">${item.facts.map(([key,value])=>`<div><dt>${esc(key)}</dt><dd>${esc(value??'尚未记录')}</dd></div>`).join('')}</dl>${item.error?`<p class="status note warn" role="status">${esc(item.error)}</p>`:''}<div class="studio-actions"><button class="ghost" data-task-edit="${esc(item.id)}" ${item.active?'disabled':''}>编辑</button><button class="ghost" data-task-toggle="${esc(item.id)}">${item.enabled?'停用后续轮次':'启用任务'}</button>${item.canRetry?`<button class="ghost" data-task-retry="${esc(item.id)}">核对后重试</button>`:''}${item.readHref?`<a class="ghost" href="${esc(item.readHref)}">阅读已生成章节</a>`:''}</div>${item.active?'<p class="meta">本轮尚未结束。已确认章节保留；如需修改冻结配置，请另建任务。停用会阻止后续发送。</p>':''}</article>`;
  }
  function mount(ctx,adapter){
    const {$,api,document,on,poll,signal}=ctx, root=$(adapter.selector);
    if(!root)return;
    let records=[],editing=null,busy=false,loading=false,editorVersion=0;
    root.innerHTML=`<div class="section-heading"><h2>${esc(adapter.title)}</h2><button class="solid" data-task-new>新增任务</button></div><p class="meta">${esc(adapter.description)}</p><p data-task-status class="status" role="status"></p><div data-task-list><p>正在读取任务…</p></div>`;
    const list=root.querySelector('[data-task-list]'), status=root.querySelector('[data-task-status]');
    const dialog=document.createElement('dialog');dialog.className='auto-dialog';dialog.setAttribute('aria-labelledby','namedTaskTitle');root.append(dialog);
    const alive=()=>!signal?.aborted;
    function confirmTask(message){
      // Keep paid/unknown-call confirmation in the page, including embedded browsers.
      const box=document.createElement('dialog');box.className='auto-dialog';box.setAttribute('aria-label','确认任务操作');
      box.innerHTML=`<h2>确认任务操作</h2><p>${esc(message)}</p><form method="dialog" class="studio-actions"><button class="ghost" value="cancel">取消</button><button class="solid" value="confirm">确认继续</button></form>`;
      root.append(box);
      return new Promise(resolve=>{on(box,'close',()=>{const accepted=box.returnValue==='confirm';box.remove();resolve(accepted&&alive());});App.motion.openDialog(box);});
    }
    async function refresh(){
      if(!alive()||busy||loading||dialog.open)return;loading=true;
      try{const result=await adapter.load(api);if(!alive()||busy||dialog.open)return;records=result;
        App.motion.patch(list,records.map(x=>rowHTML(adapter.present(x))).join('')||'<p class="empty-state">还没有任务。点击“新增任务”，为每个目标单独设置来源、模型和预算。</p>');status.textContent='';
      }catch(e){if(alive()&&e.name!=='AbortError')status.textContent=e.status===404?'此服务器尚未提供多任务接口，请先完成对应后端更新。':e.message;}
      finally{loading=false;}
    }
    async function open(record){
      status.textContent='';busy=true;
      try{const fields=await adapter.fields(record,api);if(!alive())return;
        editing=record;editorVersion++;
        dialog.innerHTML=`<form method="dialog"><button class="ghost dialog-close">关闭</button></form><h2 id="namedTaskTitle">${record?'编辑任务':'新增任务'}</h2><form data-task-editor data-unsaved><div class="settings-grid">${fields.map(fieldHTML).join('')}</div><p class="note">${esc(adapter.notice)}</p><p class="status" data-task-error role="status"></p><div class="studio-actions"><button class="ghost" type="submit" value="draft">保存并保持停用</button><button class="solid" type="submit" value="enable">保存并启用（可能计费）</button></div></form>`;
        const form=dialog.querySelector('[data-task-editor]');
        const update=()=>adapter.fieldState?.(form);
        on(form,'input',()=>{editorVersion++;update();});on(form,'change',update);update();
        on(form,'submit',async e=>{
          e.preventDefault();if(busy||!alive())return;
          const enabled=e.submitter?.value==='enable';
          if(enabled&&!await confirmTask(adapter.enableWarning))return;
          const values={};for(const field of fields){const el=form.elements.namedItem(field.key);if(!el.disabled)values[field.key]=field.type==='number'?Number(el.value):el.value;}
          const version=editorVersion;busy=true;form.querySelectorAll('button,input,select,textarea').forEach(el=>el.disabled=true);
          const error=form.querySelector('[data-task-error]');error.textContent='正在保存…';
          try{await adapter.save(api,editing,values,enabled);if(!alive())return;
            if(version===editorVersion){App.saved(dialog);App.motion.closeDialog(dialog);}
            status.textContent=enabled?'任务已启用，服务器将按计划和预算运行。':'任务已保存并停用。';
          }catch(err){if(alive())error.textContent=err.message;}
          finally{busy=false;if(alive()){form.querySelectorAll('button,input,select,textarea').forEach(el=>el.disabled=false);update();await refresh();}}
        });
        App.motion.openDialog(dialog);
      }catch(e){if(alive())status.textContent=e.message;}finally{busy=false;}
    }
    on(root,'click',async e=>{
      const button=e.target.closest('button');if(!button||button.disabled||busy)return;
      if(button.hasAttribute('data-task-new'))return open(null);
      const id=button.dataset.taskEdit||button.dataset.taskToggle||button.dataset.taskRetry;if(!id)return;
      const record=records.find(x=>String(adapter.present(x).id)===id);if(!record)return;
      const item=adapter.present(record);
      if(button.dataset.taskEdit)return open(record);
      if(button.dataset.taskRetry){
        if(!adapter.retry||!await confirmTask(item.requiresAcknowledgement?'上次模型调用结果未知。请先核对服务商记录；是否明确接受再次调用可能重复计费并重试？':'已检查所示原因，是否从已确认章节继续重试？'))return;
        busy=true;button.disabled=true;
        try{await adapter.retry(api,record,item.requiresAcknowledgement);}
        catch(err){if(alive())status.textContent=err.message;return;}
        finally{busy=false;if(alive())button.disabled=false;}
        await refresh();return;
      }
      if(!item.enabled&&!await confirmTask(adapter.enableWarning))return;
      busy=true;button.disabled=true;
      try{await adapter.toggle(api,record,!item.enabled);}
      catch(err){if(alive())status.textContent=err.message;return;}
      finally{busy=false;if(alive())button.disabled=false;}
      await refresh();
    });
    const ready=ctx.sessionReady||Promise.resolve();ready.then(()=>{if(alive())poll(refresh,{interval:5000,paused:()=>busy||dialog.open});}).catch(e=>{if(alive())status.textContent=e.message;});
    return {refresh,open};
  }
  return {mount,fieldHTML,rowHTML};
})();

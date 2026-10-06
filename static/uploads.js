App.mount(({ $, api, header, sessionReady, signal, on }) => {
  header('/uploads');
  let next='',loading=false,uploading=false,variantsBefore=null,variantsLoading=false;
  const status=$('#uploadStatus');
  async function load(more=false){
    if(loading)return;loading=true;$('#myUploads').setAttribute('aria-busy','true');
    try{const r=await api('/api/user/books'+(more?'?page='+encodeURIComponent(next):''));
      const html=r.books.map(b=>`<div class="upload-row"><div>${esc(b.name)}<small class="meta">上传者：${esc(b.uploader.username)} · ${esc(b.uploaded_at||'')} · ${b.size==null?'大小未知':Number(b.size).toLocaleString()+' 字节'}</small></div><button class="ghost" data-upload-preview="${esc(b.id)}">预览</button></div>`).join('');
      if(more)$('#myUploads').insertAdjacentHTML('beforeend',html);else $('#myUploads').innerHTML=html||'<p class="meta">还没有上传素材。</p>';
      next=r.next_page||'';$('#moreUploads').hidden=!next;
    }catch(e){if(!signal.aborted){status.textContent=e.message;if(!more)$('#myUploads').textContent='暂时无法读取，请稍后刷新。';}}
    finally{loading=false;$('#myUploads').setAttribute('aria-busy','false');}
  }
  async function variants(more=false){
    if(variantsLoading)return;variantsLoading=true;
    try{const r=await api('/api/user/variants'+(more?'?before='+variantsBefore:''));
      const states={pending:'待审核',approved:'已通过',rejected:'未通过'};
      const html=r.variants.map(v=>`<p>#${v.id} ${esc(v.name)} · ${esc(states[v.status]||v.status)} · 提交账号：${esc(v.submitted_by.username)}</p>`).join('');
      if(more)$('#myVariants').insertAdjacentHTML('beforeend',html);else $('#myVariants').innerHTML=html||'<p class="meta">还没有提交写法。</p>';
      variantsBefore=r.next_before;$('#moreVariants').hidden=!variantsBefore;
    }finally{variantsLoading=false;}
  }
  async function upload(form,action){
    if(uploading)return;uploading=true;const buttons=[...$('#bookUploadForm').querySelectorAll('button'),...$('#textUploadForm').querySelectorAll('button')];buttons.forEach(b=>b.disabled=true);
    try{await action();form.reset();App.saved(form);await load();}
    catch(e){if(!signal.aborted)status.textContent=e.message+' 已成功的文件会保留；重试会自动去重。';}
    finally{uploading=false;buttons.forEach(b=>b.disabled=false);}
  }
  on($('#bookUploadForm'),'submit',e=>{e.preventDefault();upload(e.target,async()=>{
    const files=[...$('#userBooks').files];if(!files.length)throw new Error('请选择 TXT');
    if(files.length>20)throw new Error('每批最多选择 20 本');
    for(const f of files)if(!/\.txt$/i.test(f.name)||!f.size||f.size>16*1024*1024)throw new Error(`${f.name}：请选择不超过 16 MiB 的非空 TXT`);
    for(let i=0;i<files.length;i++){
      if(signal.aborted)return;const f=files[i];status.textContent=`正在上传 ${i+1}/${files.length}：${f.name}`;
      const bytes=new Uint8Array(await f.arrayBuffer());let binary='';
      for(let j=0;j<bytes.length;j+=32768)binary+=String.fromCharCode(...bytes.subarray(j,j+32768));
      await api('/api/user/books',{method:'POST',body:{name:f.name,data:btoa(binary)}});
    }status.textContent=`已保存并校验 ${files.length} 本小说。`;
  });});
  on($('#textUploadForm'),'submit',e=>{e.preventDefault();upload(e.target,async()=>{
    const text=$('#userText').value;if(new TextEncoder().encode(text).length>16*1024*1024)throw new Error('文本超过 16 MiB');
    const title=$('#userTextName').value.trim();const r=await api('/api/user/texts',{method:'POST',body:{name:/\.txt$/i.test(title)?title:title+'.txt',text}});
    status.textContent=r.existing?'相同文本已保存在云端。':'文本已保存并校验。';
  });});
  on($('#refreshUploads'),'click',()=>load());on($('#moreUploads'),'click',()=>load(true));
  on($('#moreVariants'),'click',()=>variants(true).catch(e=>status.textContent=e.message));
  on($('#myUploads'),'click',async e=>{const b=e.target.closest('[data-upload-preview]');if(!b||b.disabled)return;b.disabled=true;
    try{const r=await api('/api/user/books/preview',{method:'POST',body:{file_id:b.dataset.uploadPreview}});$('#uploadPreview').hidden=false;$('#uploadPreview').textContent=`${r.name} · 识别 ${r.chapters} 章\n\n${r.preview}`;}
    catch(err){if(!signal.aborted)status.textContent=err.message;}finally{b.disabled=false;}
  });
  sessionReady.then(async()=>{
    const editor=new UserKeyEditor($('#personalKey'),api,on,signal);
    const results=await Promise.allSettled([load(),variants(),editor.load()]);
    if(!signal.aborted)for(const r of results)if(r.status==='rejected')status.textContent=r.reason.message;
  });
});

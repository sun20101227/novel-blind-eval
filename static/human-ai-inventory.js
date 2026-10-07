App.mount(({ $, api, header, sessionReady })=>{
  header('/long-context');
  const form=$('#inventoryForm'), status=$('#inventoryStatus'), root='/api/admin/human-ai/inventory';
  const esc=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  let busy=false;
  function render(data){
    const p=data.plan;
    for(const k of ['max_pending','interval_seconds','daily_calls','daily_tokens','profile_id'])form.elements.namedItem(k).value=p[k]??'';
    form.elements.namedItem('enabled').value=p.enabled?'yes':'no';
    form.elements.namedItem('window').value=p.schedule?'scheduled':'all';
    if(p.schedule)for(const k of ['start','end','utc_offset','weekdays'])form.elements.namedItem(k).value=k==='weekdays'?p.schedule[k].join(','):p.schedule[k];
    $('#inventoryAccounts').innerHTML=data.accounts.map(a=>`<label><input type="checkbox" name="owner" value="${esc(a.participant_id)}" ${p.owners.includes(a.participant_id)?'checked':''}>${esc(a.username)}</label>`).join('');
    const names=Object.fromEntries(data.accounts.map(a=>[a.participant_id,a.username]));
    $('#inventorySummary').textContent=`今日调用 ${data.usage.calls} 次 · 预留 ${data.usage.reserved_tokens} token\n${data.inventory.map(r=>`${names[r.owner]||'已移除账号'} · ${r.status} · ${r.count} 份`).join('\n')||'暂无库存'}`;
    status.textContent=p.enabled?'计划已启用，由服务端定时检查。':'计划已停用。';
  }
  async function load(){if(busy)return;busy=true;try{render(await api(root));}catch(e){status.textContent=e.message;}finally{busy=false;}}
  form.addEventListener('submit',async e=>{
    e.preventDefault();if(busy)return;
    const values=new FormData(form), body={enabled:values.get('enabled')==='yes',owners:values.getAll('owner'),profile_id:values.get('profile_id')||null,schedule:null};
    for(const k of ['max_pending','interval_seconds','daily_calls','daily_tokens'])body[k]=Number(values.get(k));
    if(values.get('window')==='scheduled')body.schedule={utc_offset:Number(values.get('utc_offset')),start:values.get('start'),end:values.get('end'),weekdays:String(values.get('weekdays')).split(/[,，\s]+/).filter(Boolean).map(Number)};
    busy=true;$('#inventorySave').disabled=true;
    try{render(await api(root,{method:'PUT',body}));}catch(err){status.textContent=err.message;}finally{busy=false;$('#inventorySave').disabled=false;}
  });
  $('#inventoryRefresh').addEventListener('click',load);
  sessionReady.then(load).catch(e=>{status.textContent=e.message;});
});

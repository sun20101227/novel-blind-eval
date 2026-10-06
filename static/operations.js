App.mount(({ $, api, document, header, sessionReady, poll, pollStatus, setTimeout, toast, on, signal }) => {
header('/operations');
const bytes = n => n < 1e6 ? (n / 1024).toFixed(1) + ' KB' : n < 1e9 ? (n / 1e6).toFixed(1) + ' MB' : (n / 1e9).toFixed(2) + ' GB';
const message = t => $('#message').textContent=t;
const dl = (kind,name) => '/api/admin/ops/download?'+new URLSearchParams({kind,name});
let refreshing=false, confirmTask=null;
function status(){return statusPoll.refresh();}
async function loadStatus(){
  const s=await api('/api/admin/ops/status');
  $('#events').innerHTML=(s.events||[]).map(e=>`<p class="meta">${esc(e.at)} ${esc(e.message)}</p>`).join('')||'<p class="meta">没有记录到服务错误。</p>';
  $('#status').innerHTML=`<div><span class="meta">可用磁盘</span><strong>${bytes(s.disk_free)}</strong></div><div><span class="meta">数据库</span><strong>${bytes(s.database_bytes)}</strong></div><div><span class="meta">账户 / 文章</span><strong>${s.counts.users} / ${s.counts.texts}</strong></div><div><span class="meta">已运行</span><strong>${Math.floor(s.uptime_seconds/60)} 分钟</strong></div>`;
  $('#restart').disabled=!s.supervised;
  $('#restoreState').textContent=s.restore?`最近一次恢复：${s.restore.ok?'成功，已退出旧会话':'失败，旧数据保留'} · ${s.restore.at}`:s.supervised?'自动重启已配置':'自动重启未配置；首次部署需要进程守护。';
  $('#gpuState').textContent=s.gpu_dependencies?'GPU 依赖已安装；实际显存和驱动会在任务开始时检查。':'本实例没有 GPU 训练依赖。可完成网站管理、训练集导出及成果续传；训练需首次部署 GPU 镜像。';
  const selected=$('#runSelect').value;
  $('#runSelect').innerHTML=s.runs.map(x=>`<option ${x===selected?'selected':''}>${esc(x)}</option>`).join('');
  const states={running:'运行中',complete:'完成',failed:'失败或已取消',interrupted:'中断'};
  $('#jobList').innerHTML=s.jobs.map(j=>`<article><div class="actions"><b>${esc(j.kind)}</b><span class="pill">${states[j.state]||esc(j.state)}</span><span class="meta">${esc(j.id)}</span>${j.state==='running'?`<button class="ghost" data-cancel="${j.id}">取消任务</button>`:''}</div><p class="meta">${esc(j.created_at)} ${esc(j.message||'')}</p><pre>${(j.lines||[]).map(esc).join('\n')}</pre></article>`).join('')||'<p class="meta">还没有任务。</p>';
}
function deletions(id,kind){document.querySelectorAll('#'+id+' .file-row').forEach(row=>{const name=new URL(row.querySelector('a').href).searchParams.get('name'),b=document.createElement('button');b.type='button';b.className='ghost';b.textContent='\u5220\u9664';b.onclick=()=>{if(confirm('\u5220\u9664 '+name+' ?'))perform(b,async()=>{await api('/api/admin/ops/delete',{method:'POST',body:{kind,name}});await refresh();});};row.append(b);});}
async function refresh(){
  if(refreshing)return;refreshing=true;
  try{
    const [book,train,backup]=await Promise.all(['books','train','backups'].map(k=>api('/api/admin/ops/files?kind='+k)));
    const checked=new Set([...document.querySelectorAll('[data-book]:checked')].map(x=>x.value));
    $('#bookList').innerHTML=book.files.map(f=>`<label class="file-row"><input data-book type="checkbox" value="${esc(f.name)}" ${checked.has(f.name)?'checked':''}><span>${esc(f.name)} <small class="meta">${bytes(f.bytes)}</small></span><a href="${dl('books',f.name)}">下载</a></label>`).join('')||'<p class="meta">尚未上传小说。</p>';
    $('#trainFiles').innerHTML=train.files.map(f=>`<div class="file-row"><span>${esc(f.name)}</span><a href="${dl('train',f.name)}">下载 ${bytes(f.bytes)}</a></div>`).join('')||'<p class="meta">导出任务完成后在这里下载。</p>';
    const chosen=$('#dataSelect').value;
    $('#dataSelect').innerHTML=train.files.filter(f=>f.name.endsWith('.jsonl')).map(f=>`<option value="${esc(f.name)}" ${f.name===chosen?'selected':''}>${esc(f.name)}</option>`).join('');
    $('#backupFiles').innerHTML=backup.files.map(f=>`<div class="file-row"><span>${esc(f.name)}</span><a href="${dl('backups',f.name)}">下载 ${bytes(f.bytes)}</a><button class="ghost" data-restore="${esc(f.name)}">恢复</button></div>`).join('')||'<p class="meta">还没有备份。</p>';
    deletions('bookList','books');deletions('backupFiles','backups');deletions('trainFiles','train');await status();message('已读取云端状态。');
  }catch(e){message(e.message);}finally{refreshing=false;}
}
async function perform(button,fn){button.disabled=true;try{await fn();}catch(e){message(e.message);}finally{button.disabled=false;}}
for(const [id,kind] of [['bookUpload','books'],['backupUpload','backups'],['trainUpload','train']]) $('#'+id).onsubmit=async e=>{e.preventDefault();const form=e.target,f=form.querySelector('input').files[0];if(!f)return;if(!f.size||f.size>100*1024*1024){message('文件大小需要在 1 字节至 100 MB 之间');return;}await perform(form.querySelector('button'),async()=>{await sessionReady;message('正在上传…');const upload_id=[...crypto.getRandomValues(new Uint8Array(16))].map(v=>v.toString(16).padStart(2,'0')).join('');for(let offset=0;offset<f.size;offset+=512*1024){const chunk=f.slice(offset,offset+512*1024);message(Math.round(100*offset/f.size)+'%');const r=await fetch('/api/admin/ops/upload?'+new URLSearchParams({kind,name:f.name,upload_id,offset,total:f.size}),{method:'POST',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':sessionState.csrf},credentials:'same-origin',body:chunk});const result=await r.json();if(!r.ok)throw new Error(result.error||'上传失败');}form.reset();await refresh();message('上传成功。');});};
const review=document.createElement('dialog');review.setAttribute('aria-labelledby','opsReviewTitle');
review.innerHTML='<h2 id="opsReviewTitle">核对任务后启动</h2><p class="workflow-review" data-review-text></p><p class="meta">本页预览不会启动任务。确认后按服务器配置执行；模型调用或 GPU 运行可能产生费用。</p><div class="actions"><button class="ghost" data-review-cancel>返回修改</button><button class="solid" data-review-start>确认启动</button></div>';
$('main').append(review);
function taskBody(form,id){const body=Object.fromEntries(new FormData(form));if(id==='bookTask'){body.books=[...document.querySelectorAll('[data-book]:checked')].map(x=>x.value);body.beats=form.elements.beats.checked;}if(id==='mergeTask')body.kind='merge';return body;}
async function reviewTask(body){
  const kinds={import:'导入续写情境', 'export-train':'导出训练集',sft:'SFT 训练',dpo:'DPO 训练',upload:'上传成果',download:'取回成果',merge:'合并模型'};
  review.querySelector('[data-review-text]').textContent =
    `任务：${kinds[body.kind] || body.kind}\n`
    + `${body.books ? '书籍范围：' + (body.books.join('、') || '服务端符合条件的训练数据') + '\n' : ''}`
    + `${body.n ? '每本最多抽取 ' + body.n + ' 章\n' : ''}`
    + `${body.model ? '模型：' + body.model + '\n' : ''}`
    + `${body.data ? '训练集：' + body.data + '\n' : ''}`
    + `${body.epochs ? '训练轮数：' + body.epochs + '\n' : ''}`
    + `${body.kind === 'import' || body.beats
      ? '将调用服务端已配置模型；有效章节与重试会影响实际调用数。'
      : '按所选任务执行，不自动启动额外文本生成。'}`;
  return new Promise(resolve=>{
    let accepted=false;review.querySelector('[data-review-start]').onclick=()=>{accepted=true;App.motion.closeDialog(review);};
    review.querySelector('[data-review-cancel]').onclick=()=>App.motion.closeDialog(review);
    review.addEventListener('close',()=>resolve(accepted&&!signal.aborted),{once:true});App.motion.openDialog(review);
  });
}
for(const id of ['bookTask','gpuTask','cloudTask','mergeTask']) $('#'+id).onsubmit=async e=>{e.preventDefault();const form=e.target;await perform(form.querySelector('button'),async()=>{
  const body=taskBody(form,id),signature=JSON.stringify(body);if(!await reviewTask(body))return;
  if(signature!==JSON.stringify(taskBody(form,id)))throw new Error('任务设置已变化，请重新预览');
  const r=await api('/api/admin/ops/jobs',{method:'POST',body});await status();message('任务已启动：'+r.id);
});};

$('#backup').onclick=()=>perform($('#backup'),async()=>{await api('/api/admin/backup',{method:'POST',body:{}});await refresh();message('备份完成，可直接下载。');});
$('#refresh').onclick=refresh;
function confirmAction(kind,name){confirmTask={kind,name};$('#confirmTitle').textContent=kind==='restore'?'恢复数据库备份':'重启网站';$('#confirmNote').textContent=kind==='restore'?`将恢复 ${name}。当前数据库会先备份。此后的账号、设置和投票将被替换；完成后需使用备份中的账号密码重新登录。`:'正在运行的任务需要先结束。网站将短暂离线，随后自动恢复。';$('#confirmError').textContent='';$('#confirmPassword').value='';App.motion.openDialog($('#confirmDialog'));$('#confirmPassword').focus();}
$('#restart').onclick=()=>confirmAction('restart');
$('#cancelConfirm').onclick=()=>App.motion.closeDialog($('#confirmDialog'));
$('#confirmForm').onsubmit=async e=>{e.preventDefault();const b=$('#confirmAction');b.disabled=true;try{await api('/api/admin/ops/'+confirmTask.kind,{method:'POST',body:{name:confirmTask.name,password:$('#confirmPassword').value}});App.motion.closeDialog($('#confirmDialog'));message('服务器正在重启，请稍候…');await new Promise(r=>setTimeout(r,3000));for(let i=0;i<60;i++){try{const r=await fetch('/api/config',{cache:'no-store'});if(r.ok){location.replace('/login?next=%2Foperations');return;}}catch(_){}await new Promise(r=>setTimeout(r,1000));}message('尚未恢复，请在云平台网页控制台查看实例状态。');}catch(e){$('#confirmError').textContent=e.message;}finally{b.disabled=false;}};
document.addEventListener('click',e=>{const b=e.target.closest('button');if(!b)return;if(b.dataset.restore)confirmAction('restore',b.dataset.restore);if(b.dataset.cancel)perform(b,async()=>{await api('/api/admin/ops/cancel',{method:'POST',body:{id:b.dataset.cancel}});message('已请求取消，未上传文件会保留。');});});
const sync=document.createElement('p');sync.className='meta';sync.setAttribute('role','status');$('#status').after(sync);
const statusPoll=poll(loadStatus,{paused:()=>!!document.querySelector('dialog[open]'),onState:s=>pollStatus(sync,s)});
refresh();

});

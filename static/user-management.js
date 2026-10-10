App.mount(({ $, api, header, signal, on, setTimeout }) => {
  header('/users');
  const active = () => !signal?.aborted;
  const esc = value => String(value ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
  const roleName = user => user.is_primary_admin ? '主管理员' : user.role === 'admin' ? '管理员' : '读者';
  let page = 1, auditPage = 1, listTurn = 0, auditTurn = 0, detailTurn = 0, receiptTurn = 0, target = null, pending = null, saving = false;
  let query = {q:'', role:'', state:''};
  const labels = {role:'调整角色', disabled:'更改启用状态', revoke_sessions:'撤销全部会话', force_password:'要求下次登录改密', reset_password:'重置密码'};
  const events = {'role.change':'角色已调整','user.disable':'账户已停用','user.enable':'账户已启用','sessions.revoke':'会话已撤销','password.force':'已要求改密','reset.issue':'已发起密码重置','reset.complete':'用户已设置新密码','reset.delivery_failed':'重置邮件发送失败'};

  async function loadUsers() {
    const turn = ++listTurn;
    $('#directoryRows').innerHTML = '';
    $('#directoryStatus').textContent = '正在加载全部账户中的匹配结果…';
    $('#directoryPrevious').disabled = $('#directoryNext').disabled = true;
    try {
      const data = await api('/api/admin/accounts?' + new URLSearchParams({...query,page:String(page),page_size:'25'}));
      if (!active() || turn !== listTurn) return;
      const pages = Math.max(1, Math.ceil(data.total / data.page_size));
      if (page > pages) {page = pages; return loadUsers();}
      $('#directoryStatus').textContent = data.total ? `找到 ${data.total} 个账户。` : '没有符合条件的账户，请调整搜索或筛选。';
      $('#directoryPage').textContent = `${page} / ${pages} 页`;
      $('#directoryPrevious').disabled = page <= 1;
      $('#directoryNext').disabled = page >= pages;
      $('#directoryRows').innerHTML = data.users.length ? '<table><thead><tr><th scope="col">账户</th><th scope="col">邮箱</th><th scope="col">角色与状态</th><th scope="col">操作</th></tr></thead><tbody>' + data.users.map(u => `<tr><th scope="row">${esc(u.username)}<div class="meta">#${esc(u.id)}</div></th><td>${esc(u.email || '未绑定')}<div class="meta">${u.verified?'已验证':'待验证'}</div></td><td>${roleName(u)} · ${u.disabled?'已停用':'已启用'}${u.must_change_password?'<div class="meta">需要改密</div>':''}</td><td><button type="button" class="ghost" data-detail="${esc(u.id)}">查看详情</button></td></tr>`).join('') + '</tbody></table>' : '';
    } catch (error) {
      if (active() && turn === listTurn) $('#directoryStatus').textContent = `账户加载失败：${error.message}。可重新加载。`;
    }
  }
  async function loadAudit() {
    const turn = ++auditTurn;
    $('#auditStatus').textContent = '正在加载审计…';
    $('#auditRows').innerHTML = '';
    $('#auditPrevious').disabled = $('#auditNext').disabled = true;
    try {
      const data = await api(`/api/admin/accounts/audit?page=${auditPage}&page_size=25`);
      if (!active() || turn !== auditTurn) return;
      const pages = Math.max(1, Math.ceil(data.total / data.page_size));
      $('#auditStatus').textContent = data.total ? `共 ${data.total} 条记录。` : '暂无可见操作记录。';
      $('#auditPage').textContent = `${auditPage} / ${pages} 页`;
      $('#auditPrevious').disabled = auditPage <= 1; $('#auditNext').disabled = auditPage >= pages;
      $('#auditRows').innerHTML = data.events.length ? '<table><thead><tr><th>时间</th><th>操作人</th><th>目标账户</th><th>结果</th></tr></thead><tbody>' + data.events.map(e=>`<tr><td>${esc(e.created_at)}</td><td>#${esc(e.actor_user_id)}</td><td>#${esc(e.target_user_id)}</td><td>${esc(events[e.action]||'账户变更')}</td></tr>`).join('')+'</tbody></table>' : '';
    } catch (error) {if(active() && turn === auditTurn) $('#auditStatus').textContent = `审计加载失败：${error.message}`;}
  }
  async function openDetail(id) {
    const turn = ++detailTurn;
    target = null; $('#accountDetailActions').innerHTML = ''; $('#accountDetailBody').innerHTML = '';
    $('#accountDetailStatus').textContent = '正在读取最新账户状态…';
    if (!$('#accountDetail').open) $('#accountDetail').showModal();
    try {
      const data = await api('/api/admin/accounts/' + encodeURIComponent(id));
      if (!active() || turn !== detailTurn) return;
      target = data.user;
      $('#accountDetailTitle').textContent = `${target.username} · #${target.id}`;
      $('#accountDetailBody').innerHTML = '<dl class="account-meta">' + [['角色',roleName(target)],['状态',target.disabled?'已停用':'已启用'],['邮箱',target.email||'未绑定'],['邮箱验证',target.verified?'已验证':'待验证'],['密码要求',target.must_change_password?'必须设置新密码':'正常'],['有效会话',target.active_sessions],['注册时间',target.created_at]].map(([k,v])=>`<dt>${k}</dt><dd>${esc(v)}</dd>`).join('') + '</dl>';
      $('#accountDetailActions').innerHTML = target.actions.map(action=>`<button type="button" class="ghost" data-action="${esc(action)}">${action==='disabled'?(target.disabled?'启用账户':'停用账户'):action==='role'?(target.role==='admin'?'撤销管理员':'设为管理员'):labels[action]}</button>`).join('');
      $('#accountDetailStatus').textContent = target.actions.length ? '变更前需要确认。账户状态变化时必须重新加载。' : '此账户受保护，当前会话没有可执行的管理操作。';
    } catch(error) {if(active() && turn === detailTurn) $('#accountDetailStatus').textContent = `详情加载失败：${error.message}`;}
  }
  $('#directorySearch').onsubmit = event => {event.preventDefault(); query={q:$('#directoryQuery').value.trim(),role:$('#directoryRole').value,state:$('#directoryState').value};page=1;loadUsers();};
  $('#directoryReload').onclick = loadUsers;
  $('#directoryPrevious').onclick = () => {page--;loadUsers();}; $('#directoryNext').onclick = () => {page++;loadUsers();};
  $('#auditReload').onclick = () => {auditPage=1;loadAudit();};
  $('#auditPrevious').onclick = () => {auditPage--;loadAudit();}; $('#auditNext').onclick = () => {auditPage++;loadAudit();};
  $('#directoryRows').onclick = event => {const button=event.target.closest('[data-detail]');if(button&&!saving)openDetail(button.dataset.detail);};
  $('#accountDetailClose').onclick = () => {detailTurn++;target=null;$('#accountDetail').close();};
  $('#accountDetail').oncancel = () => {detailTurn++;target=null;};
  $('#accountDetailActions').onclick = event => {
    const button=event.target.closest('[data-action]'), action=button?.dataset.action;
    if(saving||!target||!target.actions.includes(action))return;
    pending={id:target.id,action,revision:target.revision,confirm:true};
    if(action==='role')pending.value=target.role==='admin'?'reader':'admin';
    if(action==='disabled')pending.value=!target.disabled;
    $('#accountConfirmTitle').textContent = `${button.textContent}：${target.username}`;
    $('#accountConfirmNote').textContent = action==='reset_password'?'旧密码、所有登录会话、个人 API 密钥和旧验证码将立即失效。用户必须通过一次性链接设置新密码；链接 15 分钟后过期。':action==='force_password'?'撤销所有会话。用户下次用原密码登录后，必须先修改密码；个人 API 密钥在改密前不可使用。':action==='revoke_sessions'?'撤销所有登录会话和待用恢复链接。密码及个人 API 密钥保持有效；如怀疑凭据泄露，请使用重置密码。':action==='role'?'调整角色并撤销全部登录会话及待用恢复链接。用户需要重新登录，历史记录保留。':'更改账户启用状态并撤销全部会话及待用恢复链接，历史记录保留。停用期间不能登录。';
    $('#resetDeliveryField').hidden=action!=='reset_password';
    $('#resetDelivery').querySelector('option[value="email"]').disabled=!target.reset_email_available;
    $('#resetDelivery').value=target.reset_email_available?'email':'manual';
    $('#accountConfirm').showModal();
  };
  $('#accountCancel').onclick = () => {pending=null;$('#accountConfirm').close();};
  $('#accountConfirm').oncancel = () => {pending=null;};
  $('#accountCommit').onclick = async () => {
    if(!pending||saving)return;
    const {id,...body}=pending; pending=null;saving=true;
    if(body.action==='reset_password')body.delivery=$('#resetDelivery').value;
    $('#accountConfirm').close();$('#accountDetailActions').innerHTML='';$('#accountDetailStatus').textContent='正在提交，请勿重复操作…';
    let notice='', receipt=null;
    try {
      const result=await api('/api/admin/accounts/'+id,{method:'PUT',body});
      notice=result.message||(result.changed===false?'账户状态没有变化。':'操作已完成，账户状态已更新。');
      if(result.reset_url)receipt=result.reset_url;
    } catch(error) {notice=`操作未确认：${error.message}。请核对最新状态后再决定是否重试。`;}
    saving=false;
    if(!active())return;
    await openDetail(id);
    if(!active())return;
    $('#accountDetailStatus').textContent=notice; loadUsers(); loadAudit();
    if(receipt){const turn=++receiptTurn;$('#resetLink').value=receipt;$('#resetReceiptStatus').textContent='请在 15 分钟内完成重置。';$('#resetReceipt').showModal();setTimeout(()=>{if(turn!==receiptTurn)return;$('#resetLink').value='';$('#resetReceiptStatus').textContent='链接已到期，已清除。';},900000);}
  };
  const clearReceipt=()=>{receiptTurn++;$('#resetLink').value='';$('#resetReceipt').close();};
  $('#resetReceiptClose').onclick=clearReceipt;$('#resetReceipt').oncancel=clearReceipt;
  on(signal,'abort',()=>{target=null;pending=null;$('#resetLink').value='';});
  loadUsers(); loadAudit();
});

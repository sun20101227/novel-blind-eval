App.mount(({ $, api, document, header, sessionReady, on, signal }) => {
  header('/account');
  const form = $('#desktopApprove'), status = $('#desktopStatus');
  const active = () => !signal?.aborted;
  let busy = false;
  const messages = {
    login_required: '请先登录网站账号。', password_change_required: '请先在账户页修改密码，再回来授权。',
    invalid_user_code: '授权码无效、已处理或已过期，请在桌面端重新发起连接。',
    csrf_invalid: '登录状态已改变，请刷新页面后重试。', too_many_grants: '授权数量已达上限，请先撤销不再使用的设备。',
    server_configuration: '服务器尚未配置安全的公开地址，请联系管理员。'
  };
  const errorText = error => messages[error.message] || (error.status === 429 ? '尝试太频繁，请稍后重试。' :
    error.status >= 500 ? '账户服务暂不可用，请稍后刷新；已有登录未被清除。' : error.message);
  async function refresh() {
    try {
      const data = await api('/api/client/v1/grants');
      if (!active()) return;
      $('#desktopIdentity').textContent = `当前网站账号：${data.account.username}`;
      form.hidden = false;
      const target = $('#desktopGrants'); target.replaceChildren();
      if (!data.grants.length) { target.textContent = '暂无有效桌面授权。'; return; }
      for (const grant of data.grants) {
        const row = document.createElement('p'), text = document.createElement('span'), button = document.createElement('button');
        text.textContent = `${grant.client_name} · 到期 ${new Date(grant.expires_at).toLocaleString()} `;
        button.type = 'button'; button.className = 'ghost'; button.textContent = '撤销授权';
        on(button, 'click', async () => {
          button.disabled = true;
          try {
            await api('/api/client/v1/grants/revoke', {method: 'POST', body: {id: grant.id}});
            if (active()) status.textContent = '已撤销桌面授权，工作台需要重新连接。';
            await refresh();
          }
          catch (error) { if (active()) { status.textContent = errorText(error); button.disabled = false; } }
        });
        row.append(text, button); target.append(row);
      }
    } catch (error) { if (active()) status.textContent = errorText(error); }
  }
  async function decide(approve) {
    if (busy || !$('#desktopCode').reportValidity() || (approve && !form.reportValidity())) return;
    busy = true; $('#desktopAllow').disabled = true; $('#desktopDeny').disabled = true;
    try {
      await api('/api/client/v1/auth/approve', {method: 'POST', body: {user_code: $('#desktopCode').value, approve}});
      if (!active()) return;
      form.reset(); status.textContent = approve ? '授权已确认，请返回桌面工作台。' : '已拒绝此次授权。';
      await refresh();
    } catch (error) { if (active()) status.textContent = errorText(error); }
    finally { busy = false; if (active()) { $('#desktopAllow').disabled = false; $('#desktopDeny').disabled = false; } }
  }
  on($('#desktopCode'), 'input', event => { event.target.value = event.target.value.toUpperCase(); });
  on(form, 'submit', event => { event.preventDefault(); decide(true); });
  on($('#desktopDeny'), 'click', () => decide(false));
  on($('#desktopRefresh'), 'click', refresh);
  sessionReady.then(state => {
    if (!active()) return;
    if (!state.user) { $('#desktopIdentity').textContent = '请先登录网站账号，再填写桌面授权码。'; return; }
    if (state.user.must_change_password) { status.textContent = messages.password_change_required; return; }
    refresh();
  }).catch(error => { if (active()) status.textContent = errorText(error); });
});

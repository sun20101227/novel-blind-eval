// Shared by the token-based system settings and the account-based service settings.
class MailSettingsEditor {
  constructor(host, request) {
    this.host = host; this.request = request; host.dataset.mailEditor = ''; host.dataset.unsaved = '';
    host.innerHTML = `<h2>邮件与验证</h2>
      <label class="f"><span>注册／登录要求验证邮箱</span><select name="EMAIL_VERIFICATION_REQUIRED"><option value="1">开启（默认）</option><option value="0">关闭，注册后直接登录</option></select></label>
      <p class="meta">关闭后不会发送注册验证码，也不会把邮箱标为已验证。重新开启后，尚未验证的读者需要验证才能继续访问。绑定邮箱和找回密码始终需要验证码；关闭此开关不取消邀请口令。</p>
      <div class="row"><label class="f"><span>SMTP 服务器</span><input name="SMTP_HOST" placeholder="smtp.example.com"></label><label class="f"><span>端口</span><input name="SMTP_PORT" type="number" min="1" max="65535"></label></div>
      <label class="f"><span>连接加密</span><select name="SMTP_SECURITY"><option value="starttls">STARTTLS（通常 587）</option><option value="ssl">SSL（通常 465）</option></select></label>
      <label class="f"><span>SMTP 用户名</span><input name="SMTP_USER" autocomplete="off"></label>
      <label class="f"><span>SMTP 密码（留空保留）</span><input name="SMTP_PASSWORD" type="password" autocomplete="new-password"></label>
      <label class="meta"><input type="checkbox" data-clear="SMTP_PASSWORD"> 清除 SMTP 密码</label>
      <label class="f"><span>发件人邮箱</span><input name="SMTP_FROM" type="email"></label>
      <h3>验证码邮件格式</h3><p class="meta">注册、绑定邮箱和找回密码共用模板，{purpose} 会显示对应操作。支持 {site_name}、{username}、{code}、{minutes}、{purpose}；正文必须包含 {code}。</p>
      <label class="f"><span>正文格式</span><select name="EMAIL_TEMPLATE_FORMAT"><option value="text">纯文本</option><option value="html">HTML（附纯文本版本）</option></select></label>
      <label class="f"><span>主题</span><input name="EMAIL_TEMPLATE_SUBJECT" maxlength="200"></label>
      <label class="f"><span>正文模板</span><textarea name="EMAIL_TEMPLATE_BODY" rows="10" maxlength="20000" spellcheck="false"></textarea></label>
      <div class="actions"><button type="button" class="solid" data-mail-action="save">保存邮件设置</button><button type="button" class="ghost" data-mail-action="preview">预览当前模板</button></div>
      <section data-mail-preview hidden><h3 data-mail-subject></h3><pre data-mail-text style="white-space:pre-wrap;overflow-wrap:anywhere"></pre><iframe data-mail-html title="邮件预览" sandbox="" referrerpolicy="no-referrer" style="width:100%;height:320px;border:1px solid var(--rule)" hidden></iframe></section>
      <label class="f"><span>测试收件邮箱</span><input type="email" data-mail-recipient></label><button type="button" class="ghost" data-mail-action="test">用已保存模板发送测试邮件</button><p class="meta">预览不会发送邮件。测试验证码仅为示例，不能验证账户。</p><p role="status" data-mail-status></p>`;
    host.addEventListener('click', async e => {
      const button = e.target.closest('[data-mail-action]'); if(!button) return;
      e.preventDefault(); e.stopPropagation(); button.disabled = true;
      const status = host.querySelector('[data-mail-status]');
      try {
        const action = button.dataset.mailAction;
        if(action === 'save') {
          const result = await request('/api/admin/settings', {method:'PUT', body:this.body()});
          this.set(result); App.saved(host); status.textContent = '邮件设置已保存。';
        } else if(action === 'preview') {
          const r = await request('/api/admin/settings/mail-preview', {method:'POST', body:this.body()});
          host.querySelector('[data-mail-preview]').hidden = false;
          host.querySelector('[data-mail-subject]').textContent = r.subject;
          const plain = host.querySelector('[data-mail-text]'), frame = host.querySelector('[data-mail-html]');
          plain.hidden = r.format === 'html'; frame.hidden = r.format !== 'html'; plain.textContent = r.body;
          frame.srcdoc = '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; form-action \'none\'; base-uri \'none\'">' + (r.format === 'html' ? r.body : '');
          status.textContent = '已预览当前未保存的模板，未发送邮件。';
        } else {
          const email = host.querySelector('[data-mail-recipient]');
          if(!email.value || !email.reportValidity()) throw new Error('请输入测试收件邮箱');
          await request('/api/admin/settings/mail-test', {method:'POST', body:{email:email.value}});
          status.textContent = '测试邮件已发送，请检查收件箱和垃圾邮件。';
        }
      } catch(err) { status.textContent = err.message; }
      finally { button.disabled = false; }
    });
  }
  body() {
    const values = Object.fromEntries([...this.host.querySelectorAll('[name]')].map(el => [el.name, el.value]));
    values._clear = this.host.querySelector('[data-clear]').checked ? ['SMTP_PASSWORD'] : [];
    return values;
  }
  set(values) {
    for(const el of this.host.querySelectorAll('[name]')) {
      if(el.type === 'password') { el.value = ''; el.placeholder = values[el.name] ? '已配置，留空保留' : '尚未配置'; }
      else el.value = values[el.name] ?? '';
    }
    this.host.querySelector('[data-clear]').checked = false;
  }
  async load() { this.set(await this.request('/api/admin/settings')); }
}

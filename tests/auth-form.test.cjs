const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const {test} = require('node:test');
const vm = require('node:vm');

function form(verificationRequired = true, loginResult = {ok: true}, configOptions = {}) {
  const html = readFileSync(join(__dirname, '../static/login.html'), 'utf8');
  const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
  const elements = new Map(), calls = [], redirects = [], storage = new Map(), requestHeaders = [];
  let configAttempt = 0;
  const $ = selector => {
    if (!elements.has(selector)) elements.set(selector, {
      value: '', hidden: false, disabled: false, handlers: {},
      classList: {toggle() {}}, focus() {}, setAttribute() {},
      reportValidity() {return true;}, querySelectorAll() {return [];},
      addEventListener(event, fn) {this.handlers[event] = fn;},
    });
    return elements.get(selector);
  };
  const modes = ['login','register','verify'].map(mode => ({dataset:{mode},setAttribute(){}}));
  const localStorage = {
    getItem(key) { return storage.has(key) ? storage.get(key) : null; },
    setItem(key, value) {
      if(configOptions.storageUnavailable)throw new Error('Storage unavailable');
      storage.set(key, String(value));
    },
    removeItem(key) { storage.delete(key); },
  };
  const context = vm.createContext({$, localStorage, sessionState:{user:null,csrf:''}, document: {querySelectorAll: selector => selector==='[data-mode]' ? modes : []},
    location: {search: '?next=/', replace(path) {redirects.push(path);}}, URLSearchParams,
    api: async (path, options) => {
      if (path === '/api/config') {
        const configured = configOptions.sequence ? configOptions.sequence[Math.min(configAttempt++, configOptions.sequence.length - 1)] : configOptions;
        if (configured.error) {
          const error = new Error(configured.message || '配置读取失败');
          Object.assign(error, configured);
          throw error;
        }
        return {email_verification_required: verificationRequired, private: configured.private === true,
          storage_ready: configured.storage_ready};
      }
      calls.push({path, body: JSON.parse(JSON.stringify(options.body))});
      requestHeaders.push(JSON.parse(JSON.stringify(options.headers || {})));
      if (path === '/api/auth/login') return loginResult;
      if (path === '/api/auth/register' && configOptions.registerError) {
        const error = new Error(configOptions.registerError.message || '需要读者口令');
        Object.assign(error, configOptions.registerError);
        throw error;
      }
      if (path === '/api/auth/register' && configOptions.registerResult) return configOptions.registerResult;
      return {ok: true, verification_required: verificationRequired};
    },
  });
  context.App = {mount: controller => controller(context)};
  vm.runInContext(script, context);
  return {$, calls, redirects, storage, requestHeaders, ready: async()=>{await Promise.resolve(); await Promise.resolve(); await Promise.resolve();},
    mode: value => modes.find(b=>b.dataset.mode===value).onclick(), retry: () => $('#configRetryBtn').onclick(),
    submit: () => $('#authForm').handlers.submit({preventDefault() {}}),
    reset: action => action==='forgot' ? $('#sendReset').onclick() : $('#resetForm').onsubmit({preventDefault(){}})};
}

test('outage administrator login opens settings even when the requested page is the home page', async () => {
  const f = form(true, {maintenance: true, user: {role: 'admin'}});
  await f.ready();
  await f.submit();
  assert.deepEqual(f.redirects, ['/settings']);
});

test('full account sessions route readers and admins to usable pages during a Drive outage', async () => {
  for (const [role, destination] of [['reader', '/account'], ['admin', '/settings']]) {
    const f = form(false, {storage_ready: false, user: {role}});
    await f.ready();
    await f.submit();
    assert.deepEqual(f.redirects, [destination]);
  }
  const healthy = form(false, {storage_ready: true, user: {role: 'reader'}});
  await healthy.ready();
  await healthy.submit();
  assert.deepEqual(healthy.redirects, ['/']);
});

test('only accounts with a missing valid username are guided to complete their existing identity', async () => {
  for (const role of ['reader', 'admin']) {
    const missing = form(false, {storage_ready: true, user: {role, needs_username: true}});
    await missing.ready();
    await missing.submit();
    assert.deepEqual(missing.redirects, ['/account']);
    const existing = form(false, {storage_ready: true, user: {role, username: '已有名字', needs_username: false}});
    await existing.ready();
    await existing.submit();
    assert.deepEqual(existing.redirects, ['/']);
  }
  const recovery = form(false, {maintenance: true, user: {role: 'admin', needs_username: true}});
  await recovery.ready();
  await recovery.submit();
  assert.deepEqual(recovery.redirects, ['/settings']);
});

test('registration asks for the one arena username while login still accepts a full email address', async () => {
  const f = form(false);
  await f.ready();
  f.mode('register');
  assert.equal(f.$('#username').required, true);
  assert.equal(f.$('#username').minLength, 2);
  assert.equal(f.$('#username').maxLength, 32);
  assert.match(f.$('#nameLabel').textContent, /擂台/);
  f.mode('login');
  assert.equal(f.$('#username').maxLength, 254);
});

test('registration sends the password once; verification omits it even if autofilled', async () => {
  const f = form();
  await f.ready();
  f.mode('register');
  f.$('#username').value = 'reader';
  f.$('#email').value = 'reader@example.test';
  f.$('#password').value = 'test-registration-password';
  f.$('#code').value = 'stale-code';
  await f.submit();
  assert.deepEqual(f.calls[0], {path: '/api/auth/register', body: {
    username: 'reader', email: 'reader@example.test', password: 'test-registration-password'}});
  assert.equal(f.$('#password').value, '');
  f.$('#password').value = 'autofilled-password';
  f.$('#code').value = '123456';
  await f.submit();
  assert.deepEqual(f.calls[1], {path: '/api/auth/verify', body: {email: 'reader@example.test', code: '123456'}});
  assert.equal(f.$('#password').value, '');
});

test('private registration shows an invitation field and blocks an empty invitation before the request', async () => {
  const f = form(false, {}, {private: true});
  await f.ready();
  f.mode('register');
  assert.equal(f.$('#invitationField').hidden, false);
  assert.equal(f.$('#invitation').required, true);
  f.$('#username').value = 'reader';
  f.$('#email').value = 'reader@example.test';
  f.$('#password').value = 'test-password';
  await f.submit();
  assert.equal(f.calls.length, 0);
  assert.match(f.$('#message').textContent, /请输入邀请口令/);
  f.$('#invitation').value = 'invite-123';
  await f.submit();
  assert.equal(f.calls[0].path, '/api/auth/register');
  assert.equal(f.requestHeaders[0]['X-Access-Token'], 'invite-123');
  assert.equal(f.storage.get('novel-blind-eval_access'), 'invite-123');
  assert.equal(f.$('#invitation').value, '');
  assert.equal(f.calls[0].body.invitation, undefined);
});

test('public registration keeps the invitation field hidden', async () => {
  const f = form(false, {}, {private: false});
  await f.ready();
  f.mode('register');
  assert.equal(f.$('#invitationField').hidden, true);
  assert.equal(f.$('#invitation').disabled, true);
});

test('a failed config load explains the unknown registration policy and can be retried', async () => {
  const f = form(false, {}, {sequence: [{error: true, message: '网络不可用'}, {private: true}]});
  await f.ready();
  assert.equal(f.$('#configRetryBtn').hidden, false);
  f.mode('register');
  await f.submit();
  assert.equal(f.calls.length, 0);
  assert.match(f.$('#message').textContent, /确认注册要求/);
  await f.retry();
  f.mode('register');
  assert.equal(f.$('#invitationField').hidden, false);
  assert.equal(f.$('#configRetryBtn').hidden, true);
});

test('an invitation rejection leaves the form editable with a clear error', async () => {
  const f = form(false, {}, {private: true, registerError: {status: 403, message: '需要读者口令'}});
  await f.ready();
  f.mode('register');
  f.$('#invitation').value = 'wrong';
  await f.submit();
  assert.match(f.$('#message').textContent, /邀请口令不正确/);
  assert.equal(f.$('#invitation').value, 'wrong');
  assert.equal(f.storage.has('novel-blind-eval_access'), false);
});

test('registration sends the invitation header even when browser storage is unavailable', async () => {
  const f = form(false, {}, {private: true, storageUnavailable: true});
  await f.ready();
  f.mode('register');
  f.$('#invitation').value = 'synthetic-invitation';
  await f.submit();
  assert.equal(f.requestHeaders[0]['X-Access-Token'], 'synthetic-invitation');
  assert.match(f.$('#message').textContent, /账户已创建/);
});

test('repeated submit events cannot create a second registration while the first is pending', async () => {
  let finish;
  const registerResult = new Promise(resolve => {finish = resolve;});
  const f = form(false, {}, {private: true, registerResult});
  await f.ready();
  f.mode('register');
  f.$('#invitation').value = 'synthetic-invitation';
  const pending = f.submit();
  await f.submit();
  f.mode('login');
  assert.equal(f.calls.length, 1);
  assert.equal(f.$('#submitBtn').disabled, true);
  finish({ok: true, verification_required: false});
  await pending;
  assert.equal(f.$('#submitBtn').disabled, false);
  assert.match(f.$('#message').textContent, /账户已创建/);
});

test('requesting a reset code only sends email; resetting still sends the new password', async () => {
  const f = form();
  await f.ready();
  f.$('#resetEmail').value = 'reader@example.test';
  f.$('#resetPassword').value = 'test-new-password';
  f.$('#resetCode').value = '123456';
  await f.reset('forgot');
  assert.deepEqual(f.calls[0], {path: '/api/auth/forgot', body: {email: 'reader@example.test'}});
  await f.reset('reset');
  assert.deepEqual(f.calls[1], {path: '/api/auth/reset', body: {
    email: 'reader@example.test', code: '123456', password: 'test-new-password'}});
  assert.equal(f.$('#resetPassword').value, '');
});

test('login only sends username and password', async () => {
  const f = form();
  await f.ready();
  f.$('#username').value = 'reader';
  f.$('#password').value = 'test-password';
  f.$('#email').value = 'unused@example.test';
  f.$('#code').value = '123456';
  await f.submit();
  assert.deepEqual(f.calls[0], {path: '/api/auth/login', body: {username: 'reader', password: 'test-password'}});
});

test('registration with verification disabled still clears the password and returns to login', async () => {
  const f = form(false);
  await f.ready();
  f.mode('register');
  f.$('#username').value = 'reader';
  f.$('#email').value = 'reader@example.test';
  f.$('#password').value = 'test-password';
  await f.submit();
  assert.equal(f.calls[0].path, '/api/auth/register');
  assert.equal(f.$('#password').value, '');
  assert.equal(f.$('#submitBtn').textContent, '登录');
});

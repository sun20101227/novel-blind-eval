const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const {test} = require('node:test');
const vm = require('node:vm');

function form(verificationRequired = true, loginResult = {ok: true}, overrides = {}) {
  const html = readFileSync(join(__dirname, '../static/login.html'), 'utf8');
  const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
  const elements = new Map(), calls = [], redirects = [], lifetime = new AbortController();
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
  const context = vm.createContext({$, signal:lifetime.signal, sessionState:{user:null,csrf:''}, document: {querySelectorAll: selector => selector==='[data-mode]' ? modes : []},
    location: {search: '?next=/', replace(path) {redirects.push(path);}}, URLSearchParams,
    api: async (path, options) => {
      if (path === '/api/config') return overrides.config ? overrides.config() : {email_verification_required: verificationRequired};
      calls.push({path, body: JSON.parse(JSON.stringify(options.body))});
      if(overrides.api)return overrides.api(path, options);
      if (path === '/api/auth/login') return loginResult;
      return {ok: true, verification_required: verificationRequired};
    },
  });
  context.App = {mount: controller => controller(context)};
  vm.runInContext(script, context);
  return {$, calls, redirects, lifetime, mode: value => modes.find(b=>b.dataset.mode===value).onclick(),
    submit: () => $('#authForm').handlers.submit({preventDefault() {}}),
    reset: action => action==='forgot' ? $('#sendReset').onclick() : $('#resetForm').onsubmit({preventDefault(){}})};
}

test('outage administrator login opens settings even when the requested page is the home page', async () => {
  const f = form(true, {maintenance: true, user: {role: 'admin'}});
  await f.submit();
  assert.deepEqual(f.redirects, ['/settings']);
});

test('full account sessions route readers and admins to usable pages during a Drive outage', async () => {
  for (const [role, destination] of [['reader', '/account'], ['admin', '/settings']]) {
    const f = form(false, {storage_ready: false, user: {role}});
    await f.submit();
    assert.deepEqual(f.redirects, [destination]);
  }
  const healthy = form(false, {storage_ready: true, user: {role: 'reader'}});
  await healthy.submit();
  assert.deepEqual(healthy.redirects, ['/']);
});

test('only accounts with a missing valid username are guided to complete their existing identity', async () => {
  for (const role of ['reader', 'admin']) {
    const missing = form(false, {storage_ready: true, user: {role, needs_username: true}});
    await missing.submit();
    assert.deepEqual(missing.redirects, ['/account']);
    const existing = form(false, {storage_ready: true, user: {role, username: '已有名字', needs_username: false}});
    await existing.submit();
    assert.deepEqual(existing.redirects, ['/']);
  }
  const recovery = form(false, {maintenance: true, user: {role: 'admin', needs_username: true}});
  await recovery.submit();
  assert.deepEqual(recovery.redirects, ['/settings']);
});

test('registration asks for the one arena username while login still accepts a full email address', () => {
  const f = form(false);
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

test('requesting a reset code only sends email; resetting still sends the new password', async () => {
  const f = form();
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
  f.$('#username').value = 'reader';
  f.$('#password').value = 'test-password';
  f.$('#email').value = 'unused@example.test';
  f.$('#code').value = '123456';
  await f.submit();
  assert.deepEqual(f.calls[0], {path: '/api/auth/login', body: {username: 'reader', password: 'test-password'}});
});

test('registration with verification disabled still clears the password and returns to login', async () => {
  const f = form(false);
  f.mode('register');
  f.$('#username').value = 'reader';
  f.$('#email').value = 'reader@example.test';
  f.$('#password').value = 'test-password';
  await f.submit();
  assert.equal(f.calls[0].path, '/api/auth/register');
  assert.equal(f.$('#password').value, '');
  assert.equal(f.$('#submitBtn').textContent, '登录');
});

test('Google and configuration failures keep login and reset usable without exposing provider payloads', async () => {
  const failure = Object.assign(new Error('{"token":"synthetic-provider-secret","error":"Google"}'), {status: 503});
  const f = form(true, {}, {config: async () => {throw failure;}, api: async () => {throw failure;}});
  await f.submit();
  assert.match(f.$('#authAvailability').textContent, /无法读取站点状态/);
  assert.match(f.$('#message').textContent, /暂时无法完成账户请求/);
  assert.doesNotMatch(f.$('#message').textContent, /synthetic-provider-secret/);
  assert.equal(f.$('#submitBtn').disabled, false);
  f.$('#resetEmail').value = 'test@example.invalid';
  await f.reset('forgot');
  assert.match(f.$('#resetStatus').textContent, /暂时无法完成账户请求/);
  assert.equal(f.redirects.length, 0);
  const html = readFileSync(join(__dirname, '../static/login.html'), 'utf8');
  assert.doesNotMatch(html.match(/<p[^>]*id="maintenanceLink"[^>]*>/)[0], /hidden/);
});

test('late configuration does not erase a login error or typed credentials', async () => {
  let resolveConfig;
  const f = form(true, {}, {config: () => new Promise(r => resolveConfig = r), api: async () => {throw Object.assign(new Error('用户名或密码错误'), {status:401});}});
  f.$('#username').value = 'reader';f.$('#password').value = 'synthetic-password';
  await f.submit();
  resolveConfig({storage_ready:false, email_verification_required:false});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(f.$('#message').hidden, false);
  assert.equal(f.$('#message').textContent, '用户名或密码错误');
  assert.equal(f.$('#password').value, 'synthetic-password');
  assert.match(f.$('#authAvailability').textContent, /阅读和投票已暂停/);
});

test('double submit is single flight and a late login result cannot redirect after leaving', async () => {
  let finish;
  const f = form(true, {}, {api: () => new Promise(r => finish = r)});
  const pending = f.submit();await f.submit();
  assert.equal(f.calls.length, 1);
  f.lifetime.abort();finish({ok:true,user:{role:'admin'}});await pending;
  assert.equal(f.redirects.length, 0);
});

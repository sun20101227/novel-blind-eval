const assert=require('node:assert/strict');
const pause=ms=>new Promise(r=>setTimeout(r,ms));
module.exports=async function sessionChecks({browser,base,storageState}){
  const context=await browser.newContext({storageState}),a=await context.newPage(),b=await context.newPage();
  const results={},errors=[];
  for(const p of [a,b])p.on('pageerror',e=>errors.push(e.message));
  const sessionCookies=async()=> (await context.cookies()).filter(c=>c.name==='novel-blind-eval_session').map(c=>c.value);
  const user=page=>page.evaluate(()=>sessionState.user?.username);
  const loggedIn=async page=>{assert.ok(await user(page));assert.notEqual(new URL(page.url()).pathname,'/login');assert.deepEqual(await sessionCookies(),original);};
  let original;
  try{
    original=await sessionCookies();assert.equal(original.length,1);
    await a.goto(base+'/workspace',{waitUntil:'networkidle'});await loggedIn(a);
    for(const path of ['/jobs','/results','/settings','/workspace']){await a.evaluate(path=>App.navigate(path),path);await loggedIn(a);}
    results.spa='passed';
    await b.goto(base+'/jobs',{waitUntil:'networkidle'});await loggedIn(b);await b.reload({waitUntil:'networkidle'});await loggedIn(b);results.deep_link_reload='passed';
    await a.goBack();await a.waitForURL(base+'/settings');await loggedIn(a);await a.goForward();await a.waitForURL(base+'/workspace');await loggedIn(a);results.history='passed';
    await b.evaluate(()=>App.navigate('/results'));await loggedIn(a);await loggedIn(b);results.two_tabs='passed';
    // 503 must preserve both the confirmed account and cookie; it cannot be
    // treated as a successful auth response with user:null.
    await a.route('**/api/auth/me',r=>r.fulfill({status:503,json:{error:'synthetic unavailable'}}));
    await a.evaluate(()=>App.navigate('/jobs'));assert.equal(new URL(a.url()).pathname,'/workspace');await loggedIn(a);
    await a.waitForFunction(()=>document.querySelector('#toast')?.textContent.includes('无法确认登录'));
    await a.unroute('**/api/auth/me');await a.evaluate(()=>App.navigate('/jobs'));await loggedIn(a);results.navigation_503='preserved_and_recovered';
    // An initial failed session read must not poison later navigation forever.
    await b.route('**/api/auth/me',r=>r.fulfill({status:503,json:{error:'synthetic unavailable'}}));
    await b.reload({waitUntil:'networkidle'});assert.notEqual(new URL(b.url()).pathname,'/login');assert.deepEqual(await sessionCookies(),original);
    await b.unroute('**/api/auth/me');await b.evaluate(()=>App.navigate('/settings'));await loggedIn(b);
    await b.waitForSelector('#panel',{state:'visible'});results.initial_503='recovered';
    // Slow read models transport delay, not actual Drive persistence.
    await a.route('**/api/auth/me',async r=>{await pause(5500);await r.continue();});
    await a.evaluate(()=>App.navigate('/results'));await loggedIn(a);await a.unroute('**/api/auth/me');results.slow_auth_5500ms='passed';
    await loggedIn(b);
    // A real logout in one tab must revoke the other, regardless of in-memory UI.
    const csrf=await a.evaluate(()=>sessionState.csrf);
    const logout=await context.request.post(base+'/api/auth/logout',{headers:{'X-CSRF-Token':csrf},data:{}});assert.ok(logout.ok());
    await b.evaluate(()=>App.navigate('/workspace'));await b.waitForURL(/\/login\?/);results.real_logout='revoked_other_tab';
    assert.deepEqual(errors,[]);
    return results;
  }finally{await context.close();}
};

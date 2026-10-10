// Real app scripts -> loopback HTTP -> real host accounts / Store / recovery.
// Only the Drive transport is synthetic. The Python fixture forbids real models
// and external sockets. Set PYTHON to an executable and NODE_PATH for Playwright.
const {chromium}=require('playwright');
const {spawn}=require('node:child_process');
const {createInterface}=require('node:readline');
const fs=require('node:fs/promises');
const path=require('node:path');
const assert=require('node:assert/strict');
const root=path.resolve(process.env.ACCEPTANCE_SOURCE||path.join(__dirname,'..'));
const output=path.join(root,'outputs','google-outage-live');

(async()=>{
  await fs.mkdir(output,{recursive:true});
  const child=spawn(process.env.PYTHON||'python',['-B',path.join(root,'tests/test_google_outage_acceptance.py'),'--browser-fixture'],{
    cwd:root,env:{...process.env,STORAGE_BACKEND:'local',ADMIN_TOKEN:'test-token',PYTHONPATH:root,PYTHONIOENCODING:'utf-8'},stdio:['pipe','pipe','pipe']});
  const queue=[],readers=[],results=[];let diagnostics='',browser,fixtureExited=false;
  const exited=new Promise(resolve=>child.once('exit',(code,signal)=>{fixtureExited=true;resolve({code,signal});}));
  child.stderr.on('data',data=>{diagnostics+=data.toString();});
  createInterface({input:child.stdout}).on('line',line=>{
    const value=JSON.parse(line);const waiting=readers.shift();if(waiting)waiting(value);else queue.push(value);
  });
  async function next(){
    let timer;
    try{return await Promise.race([queue.length?Promise.resolve(queue.shift()):new Promise(resolve=>readers.push(resolve)),
      new Promise((_,reject)=>{timer=setTimeout(()=>reject(Error('Fixture response timeout: '+diagnostics.slice(-1000))),15000);})]);}
    finally{clearTimeout(timer);}
  }
  async function command(command){child.stdin.write(JSON.stringify({command})+'\n');assert.equal((await next()).ok,true);}
  try{
    const {port}=await next(),origin='http://127.0.0.1:'+port;
    browser=await chromium.launch({headless:true,channel:process.env.PLAYWRIGHT_CHANNEL||'chrome'});
    async function loginPage(page,user='admin',password='test-token'){
      await page.goto(origin+'/login?next=%2F');
      await page.locator('#username').fill(user);await page.locator('#password').fill(password);
      await page.locator('#authForm button[type="submit"]').click();
      await page.waitForURL(url=>url.pathname!=='/login',{timeout:7000});
    }
    const modes=process.env.ACCEPTANCE_SCENARIOS?process.env.ACCEPTANCE_SCENARIOS.split(','):
      ['guest-root','admin-offline-recovery','identity-busy-retry','reader-restricted'];
    for(const mode of modes){
      const context=await browser.newContext({viewport:{width:1360,height:900}}),page=await context.newPage(),errors=[];
      page.on('pageerror',error=>errors.push(error.message));
      await page.route('**/*',route=>new URL(route.request().url()).origin===origin?route.continue():route.abort());
      try{
        await command('offline');
        if(mode==='guest-root'||mode==='users-anonymous'){
          await page.goto(origin+(mode==='guest-root'?'/':'/users'));
          await page.locator('#authForm').waitFor({state:'visible',timeout:5000});
          assert.match(page.url(),/\/login\?next=/);
        }else if(mode==='users-navigation'||mode==='users-identity-busy'){
          await loginPage(page);
          if(mode==='users-identity-busy'){
            await command('hold_identity');
            const response=await page.goto(origin+'/users');
            assert.equal(response.status(),503);assert.match(response.headers()['content-type'],/text\/html/);
            await page.getByRole('link',{name:'重新验证',exact:true}).waitFor({state:'visible'});
            assert.ok((await context.cookies()).some(c=>c.name==='novel-blind-eval_session'));
            await command('release_identity');
            await page.getByRole('link',{name:'重新验证',exact:true}).click();
          }else{
            await page.locator('a[href="/users"]').first().click();
          }
          await page.locator('#directoryRows [data-detail]').first().waitFor({state:'visible',timeout:5000});
          await page.locator('#directoryQuery').fill('outage-reader');await page.locator('#directorySubmit').click();
          await page.waitForFunction(()=>document.querySelector('#directoryStatus').textContent.includes('找到 1 个'));
          await page.locator('#directoryRows [data-detail]').click();
          await page.locator('#accountDetailActions [data-action="role"]').waitFor({state:'visible'});
          await page.locator('#accountDetailClose').click();
          assert.equal((await page.request.get(origin+'/api/results')).status(),503);
        }else if(mode==='reset-public'||mode==='reset-error-retry'){
          if(mode==='reset-error-retry')await command('hold_identity');
          const response=await page.goto(origin+'/reset-password'+(mode==='reset-error-retry'?'#token='+'a'.repeat(43):''));
          assert.equal(response.status(),200);assert.match(response.headers()['content-type'],/text\/html/);
          assert.equal(new URL(page.url()).hash,'');
          if(mode==='reset-public'){
            assert.equal(await page.locator('#resetAccountForm').isVisible(),false);
            assert.match(await page.locator('#resetAccountStatus').innerText(),/缺少有效重置链接/);
          }else{
            const requests=[];page.on('request',req=>requests.push(req));
            await page.locator('#resetAccountPassword').fill('synthetic-new-password');
            await page.locator('#resetAccountRepeat').fill('synthetic-new-password');
            const rejected=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/auth/admin-reset'&&r.status()===503,{timeout:5000});
            await page.locator('#resetAccountSubmit').click();await rejected;
            await page.waitForFunction(()=>document.querySelector('#resetAccountStatus').textContent.includes('未确认'));
            assert.equal(await page.locator('#resetAccountSubmit').isEnabled(),true);
            assert.equal(await page.locator('#resetAccountPassword').inputValue(),'');
            assert.equal(await page.locator('#resetAccountRepeat').inputValue(),'');
            assert.ok(requests.every(req=>!req.url().includes('token=')&&!req.url().includes('/api/auth/me')));
            await command('release_identity');
          }
        }else if(mode==='reset-one-use'){
          await loginPage(page);await page.goto(origin+'/users');
          await page.locator('#directoryRows [data-detail]').first().waitFor({state:'visible'});
          await page.locator('#directoryQuery').fill('outage-reader');await page.locator('#directorySubmit').click();
          await page.waitForFunction(()=>document.querySelector('#directoryStatus').textContent.includes('找到 1 个'));
          await page.locator('#directoryRows [data-detail]').click();
          await page.locator('#accountDetailActions [data-action="reset_password"]').click();
          await page.locator('#resetDelivery').selectOption('manual');await page.locator('#accountCommit').click();
          await page.locator('#resetReceipt').waitFor({state:'visible'});
          const link=await page.locator('#resetLink').inputValue();
          assert.match(link,/#token=[A-Za-z0-9_-]{43}$/);
          await page.locator('#resetReceiptClose').click();assert.equal(await page.locator('#resetLink').inputValue(),'');
          const recipient=await browser.newContext();
          try{
            await recipient.addCookies([{name:'synthetic-ambient-cookie',value:'must-not-send',url:origin}]);
            const reset=await recipient.newPage();
            reset.on('pageerror',error=>errors.push(error.message));
            await reset.route('**/*',route=>new URL(route.request().url()).origin===origin?route.continue():route.abort());
            const requests=[];reset.on('request',req=>requests.push(req));
            await reset.goto(link);assert.equal(new URL(reset.url()).hash,'');
            await reset.locator('#resetAccountPassword').fill('new-browser-synthetic-password');
            await reset.locator('#resetAccountRepeat').fill('new-browser-synthetic-password');
            await reset.locator('#resetAccountSubmit').click();
            await reset.waitForFunction(()=>document.querySelector('#resetAccountForm').hidden);
            const mutation=requests.find(req=>req.method()==='POST');assert.ok(mutation);
            const mutationHeaders=await mutation.allHeaders();
            assert.equal(mutationHeaders.cookie,undefined);assert.equal(mutationHeaders.referer,undefined);
            assert.ok(requests.every(req=>!req.url().includes('token=')&&!req.url().includes('/api/auth/me')));
            await reset.screenshot({path:path.join(output,'reset-one-use-success.png'),fullPage:true});
            // Reopening only the fragment is a same-document navigation and
            // intentionally does not reinitialize the completed reset form.
            await reset.goto('about:blank');
            await reset.goto(link);
            await reset.locator('#resetAccountPassword').fill('second-browser-password');
            await reset.locator('#resetAccountRepeat').fill('second-browser-password');
            await reset.locator('#resetAccountSubmit').click();
            await reset.waitForFunction(()=>document.querySelector('#resetAccountStatus').textContent.includes('未确认'));
            await loginPage(reset,'outage-reader','new-browser-synthetic-password');
            assert.equal((await reset.request.get(origin+'/api/results')).status(),503);
            assert.equal((await reset.request.get(origin+'/api/admin/accounts')).status(),403);
          }finally{await recipient.close();}
        }else{
          await page.goto(origin+'/login?next=%2F');
          await page.locator('#username').fill(mode==='reader-restricted'?'outage-reader':'admin');
          await page.locator('#password').fill(mode==='reader-restricted'?'reader-password':'test-token');
          await page.locator('#authForm button[type="submit"]').click();
          await page.waitForURL(url=>url.pathname!=='/login',{timeout:7000});
          if(mode==='identity-busy-retry')await command('hold_identity');
          const blockedSession=mode==='identity-busy-retry'?page.waitForResponse(response=>
            new URL(response.url()).pathname==='/api/auth/me'&&response.status()===503,{timeout:5000}):null;
          await page.goto(origin+'/settings');
          if(mode==='identity-busy-retry'){
            // Wait for the actual bounded failure, not a particular loading
            // phrase: releasing early can let the initial request succeed.
            await blockedSession;
            await page.locator('#settingsRecovery').waitFor({state:'visible',timeout:5000});
            assert.equal(await page.locator('#panel').isVisible(),false);
            assert.ok((await context.cookies()).some(c=>c.name==='novel-blind-eval_session'));
            await command('release_identity');
            await page.locator('#settingsRetry').click({timeout:3000});
          }
          if(mode==='reader-restricted'){
            await page.locator('#login').waitFor({state:'visible',timeout:5000});
            assert.equal(await page.locator('#panel').isVisible(),false);
            assert.equal(await page.locator('[data-admin-link]:visible').count(),0);
          }else{
            await page.locator('#panel').waitFor({state:'visible',timeout:5000});
            assert.match(await page.locator('#accountNav').innerText(),/admin/);
            assert.ok(await page.locator('[data-admin-link]:visible').count()>0);
            await page.locator('#cancelStorageRecovery').click();
            await page.waitForFunction(()=>document.querySelector('#storageRecovery').textContent.includes('已暂停'));
            const me=await (await page.request.get(origin+'/api/auth/me')).json();
            assert.equal(me.user.username,'admin');assert.equal(me.storage_ready,false);
            await page.locator('#reconnect').click();
            await page.waitForFunction(()=>document.querySelector('#connectionBadge').textContent.includes('已连接'),{},{timeout:7000});
            assert.equal((await (await page.request.get(origin+'/api/admin/system')).json()).storage.ready,true);
            await command('offline');
            const response=await page.goto(origin+'/');
            assert.equal(response.status(),200);assert.match(response.headers()['content-type'],/text\/html/);
            assert.equal((await page.request.get(origin+'/api/results')).status(),503);
          }
        }
        assert.deepEqual(errors,[]);
        await page.screenshot({path:path.join(output,mode+'.png'),fullPage:true});
        results.push({mode,passed:true});
      }catch(error){
        await page.screenshot({path:path.join(output,mode+'.png'),fullPage:true}).catch(()=>{});
        results.push({mode,passed:false,error:String(error),pageErrors:errors});
      }finally{
        if(['identity-busy-retry','users-identity-busy','reset-error-retry'].includes(mode))await command('release_identity');
        await context.close();
      }
      console.log(mode+': '+(results.at(-1).passed?'passed':'FAILED'));
    }
  }finally{
    if(browser)await browser.close();
    if(!fixtureExited)child.stdin.end(JSON.stringify({command:'stop'})+'\n');
    let timer;
    try{
      const end=await Promise.race([exited,new Promise((_,reject)=>{timer=setTimeout(()=>reject(Error('Fixture shutdown timeout')),15000);})]);
      assert.equal(end.code,0,diagnostics.slice(-1000));
    }finally{clearTimeout(timer);if(!fixtureExited)child.kill();}
  }
  await fs.writeFile(path.join(output,'results.json'),JSON.stringify({results},null,2));
  process.exitCode=results.some(r=>!r.passed)?1:0;
})().catch(error=>{console.error(error);process.exitCode=1;});

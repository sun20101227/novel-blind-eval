// Real app scripts -> loopback HTTP -> real host accounts / Store / recovery.
// Only the Drive transport is synthetic. The Python fixture forbids real models
// and external sockets. Set PYTHON to an executable and NODE_PATH for Playwright.
const {chromium}=require('playwright');
const {spawn}=require('node:child_process');
const {createInterface}=require('node:readline');
const fs=require('node:fs/promises');
const path=require('node:path');
const assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..');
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
    for(const mode of ['guest-root','admin-offline-recovery','identity-busy-retry','reader-restricted']){
      const context=await browser.newContext({viewport:{width:1360,height:900}}),page=await context.newPage(),errors=[];
      page.on('pageerror',error=>errors.push(error.message));
      await page.route('**/*',route=>new URL(route.request().url()).origin===origin?route.continue():route.abort());
      try{
        await command('offline');
        if(mode==='guest-root'){
          await page.goto(origin+'/');
          await page.locator('#authForm').waitFor({state:'visible',timeout:5000});
          assert.match(page.url(),/\/login\?next=/);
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
        if(mode==='identity-busy-retry')await command('release_identity');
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

// Independent full-script browser acceptance. All HTTP is intercepted locally;
// no real identity, Google, model, or production request is possible.
// NODE_PATH must resolve Playwright. Optional PLAYWRIGHT_CHANNEL defaults chrome.
const {chromium}=require('playwright');
const fs=require('node:fs/promises');
const path=require('node:path');
const root=path.resolve(__dirname,'..');
const output=path.join(root,'outputs','google-outage-acceptance');
const origin='http://outage-acceptance.invalid';
const results=[];

(async()=>{
  await fs.mkdir(output,{recursive:true});
  const browser=await chromium.launch({headless:true,channel:process.env.PLAYWRIGHT_CHANNEL||'chrome'});
  try{
    for(const mode of ['auth-503','auth-timeout','config-timeout','admin-recovery','reader-denied','expired-denied']){
      const context=await browser.newContext({viewport:{width:1360,height:900}});
      await context.addCookies([{name:'novel-blind-eval_session',value:'synthetic-cookie',url:origin,httpOnly:true,sameSite:'Lax'}]);
      const page=await context.newPage(), calls=[], errors=[], blocked=[], checks=[], held=[];
      page.on('pageerror',error=>errors.push(error.message));
      let paused=false;
      const record=(name,passed,detail='')=>checks.push({name,passed,detail});
      await page.route('**/*',async route=>{
        const req=route.request(),url=new URL(req.url()),p=url.pathname;
        if(url.origin!==origin){blocked.push(url.origin);return route.abort();}
        if(p.startsWith('/static/')||p==='/settings'){
          const relative=p==='/settings'?'static/settings.html':p.slice(1);
          const file=path.resolve(root,relative);
          if(!file.startsWith(root+path.sep))throw Error('Unexpected static path');
          const type={'.html':'text/html','.css':'text/css','.js':'text/javascript','.woff2':'font/woff2'}[path.extname(file)];
          try{return await route.fulfill({status:200,contentType:type||'application/octet-stream',body:await fs.readFile(file)});}
          catch{return route.fulfill({status:404,body:'missing fixture resource'});}
        }
        calls.push({method:req.method(),path:p});
        const reply=(status,data)=>route.fulfill({status,contentType:'application/json',body:JSON.stringify(data)});
        if((p==='/api/auth/me'&&mode==='auth-timeout')||(p==='/api/config'&&mode==='config-timeout')){
          return new Promise(resolve=>held.push(()=>route.abort().catch(()=>{}).finally(resolve)));
        }
        if(p==='/api/auth/me'){
          if(mode==='auth-503')return reply(503,{error:'合成账户服务暂时不可用，请重试'});
          return reply(200,{user:mode==='expired-denied'?null:{username:'验收管理员',role:mode==='reader-denied'?'reader':'admin'},csrf:'synthetic-csrf',storage_ready:false});
        }
        if(p==='/api/config')return reply(200,{site_name:'故障验收',storage_backend:'drive',storage_ready:false});
        if(p==='/api/admin/system'){
          if(mode==='reader-denied'||mode==='expired-denied')return reply(mode==='reader-denied'?403:401,{error:'需要管理员账号'});
          return reply(200,{storage:{backend:'drive',ready:false,error:'无法连接 Google，稍后在网页重试',
            recovery:{state:paused?'paused':'waiting',attempts:1,maximum:5}},settings:null,updates:{},google_client_id:'',redirect_uri:origin+'/api/oauth/callback'});
        }
        if(p==='/api/admin/system/recovery/cancel'){
          if(req.headers()['x-csrf-token']!=='synthetic-csrf')return reply(403,{error:'CSRF missing'});
          paused=true;return reply(200,{ok:true,recovery:{state:'paused'}});
        }
        return reply(404,{error:'Unexpected fixture API'});
      });
      try{
        await page.goto(origin+'/settings');
        if(mode==='auth-timeout')await page.waitForTimeout(16200);
        else await page.waitForTimeout(700);
        const loading=await page.locator('#settingsLoading').textContent();
        const loadingVisible=await page.locator('#settingsLoading').isVisible();
        const panelVisible=await page.locator('#panel').isVisible();
        const text=await page.locator('body').innerText();
        const sidebar=await page.locator('#accountNav').innerText();
        if(mode.startsWith('auth-')){
          record('failure ends endless verification',!loadingVisible||!loading.includes('正在验证'),loading);
          record('failure offers visible retry or login',/重试|重新登录|登录 \/ 注册/.test(text));
          record('unknown identity never opens administrator panel',!panelVisible);
          record('unknown identity does not request protected status',!calls.some(c=>c.path==='/api/admin/system'));
          record('sidebar has explicit recovery state',sidebar.trim().length>0,sidebar);
        }else if(mode==='reader-denied'||mode==='expired-denied'){
          record('non-admin cannot open panel',!panelVisible);
          record('login/recovery UI becomes visible',await page.locator('#login').isVisible());
          record('no recovery mutation',!calls.some(c=>c.method==='POST'));
          record('no administrator navigation',await page.locator('[data-admin-link]:visible').count()===0);
        }else{
          record('admin rescue panel usable without Google/config',panelVisible,loading);
          record('admin identity visible independently of config',sidebar.includes('验收管理员'),sidebar);
          record('admin navigation available',await page.locator('[data-admin-link]:visible').count()>0);
          if(panelVisible){
            await page.locator('#cancelStorageRecovery').click();
            await page.waitForTimeout(150);
            record('recovery button sends authorized request',paused);
            record('recovery result visible',/已暂停/.test(await page.locator('#storageRecovery').innerText()));
          }
        }
        record('no unhandled page script errors',errors.length===0,errors.join('; '));
        record('session cookie preserved',(await context.cookies()).some(c=>c.name==='novel-blind-eval_session'&&c.value==='synthetic-cookie'));
        await page.screenshot({path:path.join(output,mode+'.png'),fullPage:true});
      }catch(error){record('scenario completed',false,error.stack);}
      finally{await Promise.all(held.map(release=>release()));await context.close();}
      results.push({mode,checks,calls,errors,blocked});
      console.log(mode+': '+checks.filter(c=>c.passed).length+'/'+checks.length+' checks passed');
    }
  }finally{await browser.close();}
  await fs.writeFile(path.join(output,'browser-results.json'),JSON.stringify({results},null,2));
  process.exitCode=results.some(r=>r.checks.some(c=>!c.passed))?1:0;
})().catch(error=>{console.error(error);process.exitCode=1;});

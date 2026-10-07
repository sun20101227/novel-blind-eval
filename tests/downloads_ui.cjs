// Optional browser regression: NODE_PATH must contain Playwright. No real services.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const root = path.resolve(__dirname, '..');

(async()=>{
  const browser = await chromium.launch({headless:true, channel:process.env.PLAYWRIGHT_CHANNEL || 'chrome'});
  try{
    const page = await browser.newPage({viewport:{width:1440,height:1000}});
    const errors=[];page.on('pageerror',e=>errors.push(e.message));
    let configured=true, items=[], submitted=null, importCalls=0;
    let sources=[{id:'first',name:'合成来源',revision:1,adapter:'collector-discover-v1',enabled:false,rights_scope:'合成素材',category:'hot',interval_seconds:3600,max_batch:1},
      {id:'second',name:'另一来源'+ '长名称'.repeat(20),revision:1,adapter:'collector-discover-v1',enabled:false,rights_scope:'合成素材',category:'cold',interval_seconds:3600,max_batch:1}];
    await page.route('**/*', async route=>{
      const req=route.request(), url=new URL(req.url()), p=url.pathname;
      let data={};
      if(p.startsWith('/static/') || ['/settings','/library'].includes(p)){
        const file=path.join(root, p.startsWith('/static/')?p.slice(1):`static${p}.html`);
        const ext=path.extname(file), types={'.html':'text/html','.js':'text/javascript','.css':'text/css','.woff2':'font/woff2'};
        return route.fulfill({status:200,contentType:types[ext]||'application/octet-stream',body:await fs.readFile(file)});
      }
      if(p==='/api/auth/me')data={user:{username:'界面测试',role:'admin'},csrf:'synthetic'};
      else if(p==='/api/config')data={site_name:'novel-blind-eval',storage_backend:'drive',preview:true};
      else if(p==='/api/admin/system')data={storage:{backend:'drive',ready:true},settings:null,updates:{},redirect_uri:'http://localhost/callback'};
      else if(p==='/api/admin/model-groups')data={groups:[],profiles:[],routing:{},default_url:'https://api.yachiyo8000.cn'};
      else if(p==='/api/admin/system/downloads/check')data={engine:'so-novel',ready:true,revision:'76150db',allowed_hosts:['books.example']};
      else if(p==='/api/admin/system/downloads'){
        if(req.method()==='POST'){
          submitted=req.postDataJSON();
          items=submitted.books.map((b,i)=>({...b,id:String(i),status:'queued',attempts:0,message:'等待采集'}));
          data={items:items.map(t=>({id:t.id,existing:false}))};
        }else data={configured,enabled:true,items,discovery:{state:'ready',sources},counts:Object.fromEntries(['queued','running','saved','failed'].map(s=>[s,items.filter(t=>t.status===s).length]))};
      }else if(p.startsWith('/api/admin/system/downloads/discovery/sources')){
        const parts=p.split('/'), body=req.postDataJSON(), action=parts.at(-1);
        const old=sources.find(s=>s.id===parts.at(-2));
        if(action==='copy')sources.push({...old,id:body.id,name:body.name,enabled:false,revision:1});
        else if(action==='archive'){old.enabled=false;old.archived_at=new Date().toISOString();old.revision++;}
        else if(req.method()==='POST')sources.push({...body,revision:1});
        else {const index=sources.findIndex(s=>s.id===action);sources[index]={...body,revision:body.revision+1};}
        data={state:'ready',sources};
      }else if(/\/downloads\/[^/]+\/(retry|cancel)$/.test(p)){
        const parts=p.split('/'), t=items.find(x=>x.id===parts.at(-2));t.status=parts.at(-1)==='retry'?'queued':'cancelled';data={ok:true};
      }else if(p==='/api/admin/system/books')data={books:[{id:'file-1',name:'合成测试作品.txt'}]};
      else if(p==='/api/admin/system/books/preview')data={name:'合成测试作品.txt',chapters:6,preview:'第一章 夜归\n这是用于界面验证的合成文本。'};
      else if(p==='/api/admin/system/import'){importCalls++;data={job_id:1};}
      return route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(data)});
    });
    await page.goto('http://localhost:18888/settings#downloads');
    await page.locator('#downloadSubmit:not([disabled])').waitFor();
    await page.locator('#downloadSourceSelect').selectOption('second');
    await page.locator('#downloadSourceName').fill('只改第二来源');
    await page.locator('#downloadDiscoverySave').click();
    await page.waitForFunction(()=>document.querySelector('#downloadNotice').textContent.includes('已保存'));
    assert.equal(sources[0].name,'合成来源');assert.equal(sources[1].name,'只改第二来源');
    await page.locator('#downloadSourceCopy').click();
    await page.waitForFunction(()=>document.querySelector('#downloadNotice').textContent.includes('已复制'));
    assert.equal(sources.length,3);assert.equal(sources[2].enabled,false);
    await page.locator('#downloadSourceArchive').click();
    await page.waitForFunction(()=>document.querySelector('#downloadNotice').textContent.includes('已归档'));
    assert.ok(sources[2].archived_at);assert.equal(sources.length,3);
    await page.locator('#downloadSourceSelect').selectOption('first');
    await page.locator('#downloadCheck').click();
    await page.waitForFunction(()=>document.querySelector('#downloadBadge').textContent==='采集服务可用');
    await page.locator('#downloadUrls').fill('测试一 | https://books.example/1\nhttps://books.example/2');
    await page.locator('#downloadSubmit').click();
    assert.equal(submitted,null,'Rights confirmation is required');
    await page.locator('#downloadRights').check();
    await page.locator('#downloadSubmit').click();
    await page.locator('.download-task').first().waitFor();
    assert.equal(submitted.books.length,2);
    assert.equal(submitted.books[0].title,'测试一');
    assert.equal(importCalls,0,'Downloads must not start model imports');
    await page.locator('[data-download-action="cancel"]').first().click();
    await page.waitForFunction(()=>document.querySelector('[data-state="cancelled"]'));
    await page.locator('[data-download-action="retry"]').first().click();
    await page.waitForFunction(()=>document.querySelectorAll('[data-state="queued"]').length===2);
    items=[
      {id:'a',title:'合成测试作品',url:'https://books.example/novel/1',status:'saved',attempts:1,message:'已保存云盘；请预览确认后导入',file_id:'file-1',bytes:58243,chapters:6},
      {id:'b',title:'另一部小说',url:'https://books.example/novel/2',status:'running',attempts:1,message:'正在采集，单本最多等待 10 分钟'},
      {id:'c',title:'需要重试的作品',url:'https://books.example/novel/3',status:'failed',attempts:1,message:'书源未被采集服务允许'},
      {id:'d',title:'<img src=x onerror=alert(1)>',url:'https://books.example/novel/4',status:'queued',attempts:0,message:'等待采集'}];
    await page.locator('#downloadRefresh').click();
    await page.locator('[data-state="saved"]').waitFor();
    assert.equal(await page.locator('#downloadTasks img').count(),0,'Book titles must be escaped');
    const output=path.join(root,'outputs/download-ui');await fs.mkdir(output,{recursive:true});
    await page.evaluate(()=>{document.activeElement.blur();window.scrollTo(0,0);});
    await page.screenshot({path:path.join(output,'desktop.png'),fullPage:true});
    for(const width of [320,390,768]){
      await page.setViewportSize({width,height:900});
      await page.evaluate(()=>{document.activeElement.blur();window.scrollTo(0,0);});
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false,`No overflow at ${width}px`);
      await page.screenshot({path:path.join(output,`width-${width}.png`),fullPage:true});
    }
    await page.locator('[data-download-preview]').click();
    await page.locator('#downloadPreview:not([hidden])').waitFor();
    await page.locator('[data-download-import]').click();
    await page.locator('#importDownloaded').waitFor({state:'visible'});
    assert.equal(importCalls,0);
    await page.locator('#importDownloaded').click();
    await page.waitForFunction(()=>document.querySelector('#bookStatus').textContent.includes('任务 #1'));
    assert.equal(importCalls,1);
    configured=false;
    await page.goto('http://localhost:18888/settings#downloads');
    await page.waitForFunction(()=>document.querySelector('#downloadSubmit').disabled);
    assert.deepEqual(errors,[]);
    console.log('PASS: desktop/tablet/mobile, submit, rights, cancel/retry, escaping, preview, explicit import, missing configuration');
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});

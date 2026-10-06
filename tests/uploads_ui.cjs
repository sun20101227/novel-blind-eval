// Optional browser regression. Only synthetic content and intercepted requests.
const {chromium}=require('playwright');
const fs=require('node:fs/promises'),path=require('node:path'),assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..');
(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.PLAYWRIGHT_CHANNEL||'chrome'});
  try{
    const page=await browser.newPage({viewport:{width:1440,height:1000}}),errors=[],requests=[];
    page.on('pageerror',e=>errors.push(e.message));
    let books=[],keyExists=false,failed=false;
    await page.route('**/*',async route=>{
      const req=route.request(),p=new URL(req.url()).pathname;
      if(p.startsWith('/static/')||['/uploads','/account','/submit'].includes(p)){
        const file=path.join(root,p.startsWith('/static/')?p.slice(1):`static${p}.html`),ext=path.extname(file);
        return route.fulfill({contentType:{'.html':'text/html','.js':'text/javascript','.css':'text/css','.woff2':'font/woff2'}[ext]||'application/octet-stream',body:await fs.readFile(file)});
      }
      let data={};requests.push([req.method(),p]);
      if(p==='/api/auth/me')data={user:{id:12,username:'测试读者',email:'test@example.invalid',role:'reader'},csrf:'synthetic'};
      else if(p==='/api/config')data={site_name:'novel-blind-eval',storage_backend:'drive'};
      else if(p==='/api/user/books'){
        if(failed)return route.fulfill({status:503,contentType:'application/json',body:JSON.stringify({error:'合成云盘暂不可用'})});
        if(req.method()==='POST'){const b=req.postDataJSON();data={id:'book-'+books.length,name:b.name,size:1000,uploader:{username:'测试读者',user_id:12},uploaded_at:'2026-10-06T12:00:00Z'};books.push(data);}else data={books,next_page:''};
      }else if(p==='/api/user/texts'){data={id:'text',existing:false};books.push({id:'text',name:req.postDataJSON().name,size:100,uploader:{username:'测试读者',user_id:12}});}
      else if(p==='/api/user/books/preview')data={name:'测试正文',chapters:1,preview:'<img src=x onerror=alert(1)>这是一段合成文本。'};
      else if(p==='/api/user/variants')data={variants:[{id:1,name:'长写法名称'.repeat(20),status:'pending',submitted_by:{username:'测试读者'}}]};
      else if(p==='/api/user/api-key/regenerate'){keyExists=true;data={exists:true,key:'nbe_user_SYNTHETIC_ONLY',masked_key:'nbe_user_…ONLY',created_at:new Date().toISOString()};}
      else if(p==='/api/user/api-key'){if(req.method()==='DELETE')keyExists=false;data={exists:keyExists,masked_key:keyExists?'nbe_user_…ONLY':'',created_at:new Date().toISOString()};}
      return route.fulfill({contentType:'application/json',body:JSON.stringify(data)});
    });
    await page.goto('http://localhost:18888/uploads');
    await page.locator('#myUploads').getByText('还没有上传素材。').waitFor();
    await page.locator('#userBooks').setInputFiles([{name:'长小说名称'.repeat(25)+'.txt',mimeType:'text/plain',buffer:Buffer.from('合成内容')},{name:'<img src=x>.txt',mimeType:'text/plain',buffer:Buffer.from('另一篇合成内容')}]);
    await page.locator('#bookUploadForm button').click();
    await page.waitForFunction(()=>document.querySelectorAll('.upload-row').length===2);
    assert.equal(await page.locator('#myUploads img').count(),0);
    await page.locator('[data-upload-preview]').first().click();await page.locator('#uploadPreview:not([hidden])').waitFor();
    assert.equal(await page.locator('#uploadPreview img').count(),0);
    await page.locator('#userTextName').fill('素材');await page.locator('#userText').fill('用于自动化验证的合成正文');
    await page.locator('#textUploadForm button').click();await page.waitForFunction(()=>document.querySelectorAll('.upload-row').length===3);
    const output=path.join(root,'outputs/user-uploads-ui');await fs.mkdir(output,{recursive:true});
    for(const width of [320,390,768,1440]){
      await page.setViewportSize({width,height:1000});await page.evaluate(()=>{document.activeElement.blur();window.scrollTo(0,0)});
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false,`Overflow at ${width}`);
      await page.screenshot({path:path.join(output,`${width}.png`),fullPage:true});
    }
    await page.locator('[data-personal-generate]').click();await page.locator('[data-personal-reveal]:not([hidden])').waitFor();
    const old=await page.locator('[data-personal-value]').elementHandle();
    assert.equal(await old.inputValue(),'nbe_user_SYNTHETIC_ONLY');
    await page.evaluate(()=>window.testNavigationMarker=123);
    await page.evaluate(()=>App.navigate('/account'));
    await page.locator('#identity').getByText('测试读者',{exact:false}).waitFor();
    assert.equal(await page.evaluate(()=>window.testNavigationMarker),123,'Navigation should not reload the document');
    assert.equal(await old.inputValue(),'','Detached credential must be cleared');
    assert.equal(await page.evaluate(()=>JSON.stringify({...localStorage,...sessionStorage}).includes('nbe_user_')),false);
    await page.locator('a[href="/uploads"]').last().click();await page.locator('#userText').waitFor();
    await page.locator('#userText').fill('尚未保存');page.once('dialog',d=>d.dismiss());
    await page.evaluate(()=>App.navigate('/account'));assert.ok(page.url().endsWith('/uploads'));
    page.once('dialog',d=>d.accept());await page.evaluate(()=>App.navigate('/account'));await page.locator('#identity').waitFor();
    await page.locator('a[href="/uploads"]').last().click();failed=true;await page.locator('#refreshUploads').click();
    await page.locator('#uploadStatus').getByText('合成云盘暂不可用').waitFor();
    assert.equal(requests.filter(([,p])=>p.startsWith('/api/admin/')||p.includes('/automation/')).length,0);
    assert.deepEqual(errors,[]);
    console.log('PASS: upload/text, long names, XSS escaping, 320/390/768/1440, SPA, secret clearing, unsaved edits, visible failure, no admin calls');
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});

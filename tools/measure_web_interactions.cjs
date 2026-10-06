// Browser integration fixture used by measure_web_loading.cjs with PERF_INTERACTIONS=1.
// Synthetic responses only: never creates a model job or calls a paid service.
const assert=require('node:assert/strict');
const pause=ms=>new Promise(r=>setTimeout(r,ms));
module.exports=async function exercise({browser,base,storageState,output}){
  const result={},context=await browser.newContext({storageState}),page=await context.newPage(),errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  const jobs=Array.from({length:100},(_,i)=>({id:i+1,scheme_name:'长名称测试方案 '+i+' · '.repeat(20),status:'finished',done:300,total:300,failed:0,message:'已保存检查点',steps:Array.from({length:300},(_,j)=>({premise_id:j+1,stage:'写作',created_at:'2026-10-06T00:00:00Z'}))}));
  let calls=0,active=0,peak=0,mode='ok';const times=[];
  await page.route('**/api/admin/jobs',async route=>{
    calls++;active++;peak=Math.max(peak,active);times.push(Date.now());
    await pause(mode==='slow'?1200:50);
    active--;if(mode==='busy')await route.fulfill({status:503,headers:{'Retry-After':'12'},json:{error:'测试：服务繁忙'}});
    else await route.fulfill({json:{jobs}});
  });
  await page.addInitScript(()=>{window.__longTasks=[];new PerformanceObserver(l=>l.getEntries().forEach(e=>window.__longTasks.push(e.duration))).observe({type:'longtask',buffered:true});});
  try{
    mode='slow';await page.goto(base+'/workspace',{waitUntil:'domcontentloaded'});
    await page.waitForSelector('#studioSummary .studio-stats');
    result.summary_before_jobs=await page.locator('#jobs .job-row').count()===0;if(process.env.PERF_STRESS_BASELINE!=='1')assert.ok(result.summary_before_jobs);
    await page.waitForSelector('#jobs .job-row');await page.evaluate(()=>document.fonts.ready);
    result.initial_rows=await page.locator('#jobs > .job-row').count();
    result.initial_dom_nodes=await page.locator('*').count();
    result.initial_long_tasks_ms=await page.evaluate(()=>window.__longTasks);
    if(process.env.PERF_STRESS_BASELINE==='1')return result;
    assert.equal(result.initial_rows,20);
    result.collapsed_step_nodes=await page.locator('[data-steps] p').count();assert.equal(result.collapsed_step_nodes,0);
    const latencies=[];
    for(let i=0;i<10;i++){
      await page.evaluate(()=>{window.__interaction=null;document.querySelector('[data-job-detail] summary').addEventListener('click',e=>requestAnimationFrame(()=>requestAnimationFrame(()=>window.__interaction=performance.now()-e.timeStamp)),{once:true});});
      await page.locator('[data-job-detail] summary').first().click();await page.waitForFunction(()=>window.__interaction!==null);
      latencies.push(await page.evaluate(()=>window.__interaction));
    }
    await page.locator('[data-job-detail] summary').first().click();
    await page.waitForFunction(()=>document.querySelectorAll('[data-job-detail] [data-steps] p').length===100);
    await page.getByRole('button',{name:/显示更多步骤/}).click();await page.waitForFunction(()=>document.querySelectorAll('[data-job-detail] [data-steps] p').length===200);
    await page.getByRole('button',{name:'显示更多任务',exact:true}).click();assert.equal(await page.locator('#jobs > .job-row').count(),40);
    result.click_to_two_frames_ms=latencies;result.long_tasks_ms=await page.evaluate(()=>window.__longTasks);result.dom_nodes=await page.locator('*').count();
    for(const width of [320,390,768,1440]){
      await page.setViewportSize({width,height:1000});await page.evaluate(()=>document.fonts.ready);
      const overflow=await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1);assert.equal(overflow,false,'overflow at '+width);
      await page.evaluate(()=>window.scrollTo(0,0));
      if(output)await page.screenshot({path:output+'-'+width+'.png',fullPage:false});
    }
    // Latest navigation wins while the first template is still in flight.
    await page.route('**/results',async route=>{await pause(600);await route.continue().catch(()=>{});});
    await page.evaluate(()=>window.__shellMarker='kept');
    await page.evaluate(async()=>{const old=App.navigate('/results');await new Promise(r=>setTimeout(r,30));await App.navigate('/jobs');await old;});
    assert.equal(new URL(page.url()).pathname,'/jobs');assert.equal(await page.evaluate(()=>window.__shellMarker),'kept');
    result.rapid_navigation='passed';await page.unroute('**/results');
    await page.waitForSelector('#jobs > .job-row');
    // Repeated refresh must share the slow flight.
    await pause(1500);peak=active;
    const before=calls;
    await page.evaluate(()=>{for(let i=0;i<20;i++)document.querySelector('[data-refresh-jobs]').click();});
    await pause(1500);assert.ok(calls-before<=1);assert.equal(peak,1);result.peak_parallel_jobs_reads=peak;
    // Background completion must not overwrite user edits in the open dialog.
    await page.locator('[data-auto-open]').click();await page.waitForSelector('dialog[open] #autoName');
    await page.locator('#autoName').fill('保留编辑测试');const editCalls=calls;await pause(6000);
    assert.equal(await page.locator('#autoName').inputValue(),'保留编辑测试');assert.equal(calls,editCalls);
    await page.evaluate(()=>{App.saved();document.querySelector('dialog').close();});
    mode='busy';const busyStart=calls;
    await page.locator('[data-refresh-jobs]').click();await page.waitForFunction(()=>document.querySelector('#jobs').previousElementSibling.textContent.includes('服务繁忙'));
    await pause(10500);assert.equal(calls,busyStart+1);mode='ok';
    await page.waitForFunction(()=>document.querySelector('#jobs').previousElementSibling.textContent.startsWith('已更新'),{},{timeout:12000});
    result.retry_after_gap_ms=times.at(-1)-times.at(-2);assert.ok(result.retry_after_gap_ms>=12000);
    result.failure_recovery='passed';
    await page.evaluate(()=>App.navigate('/about'));const afterLeave=calls;await pause(6000);assert.equal(calls,afterLeave);result.departed_page_polling='stopped';
    assert.deepEqual(errors,[]);
    // Real login HTTP against the local demo after a slow reader delay. Virtual
    // browser time exercises any accidental client expiry without waiting minutes.
    result.delayed_login=[];
    for(const delay of [5500,300000]){
      const login=await browser.newContext(),tab=await login.newPage();await tab.clock.install();
      await tab.goto(base+'/login',{waitUntil:'networkidle'});await tab.clock.fastForward(delay);
      let submits=0;tab.on('request',r=>{if(new URL(r.url()).pathname==='/api/auth/login')submits++;});
      await tab.locator('#username').fill('admin');await tab.locator('#password').fill('admin');await tab.locator('#submitBtn').click();
      await tab.waitForURL(base+'/');assert.equal(submits,1);result.delayed_login.push({browser_delay_ms:delay,submits,passed:true});await login.close();
    }
    return result;
  }finally{await context.close();}
};

// Optional local benchmark. Requires Playwright + Chrome, never production data.
// NODE_PATH=/path/to/node_modules node tools/measure_web_loading.cjs output.json [runs=3]
const {chromium}=require('playwright');
const {spawn,execFileSync}=require('node:child_process');
const fs=require('node:fs/promises'),os=require('node:os'),path=require('node:path');
const pause=ms=>new Promise(resolve=>setTimeout(resolve,ms));
(async()=>{
  const root=path.resolve(__dirname,'..'), temp=await fs.mkdtemp(path.join(os.tmpdir(),'nbe-loading-'));
  const port=Number(process.env.PERF_PORT||18999),base=`http://127.0.0.1:${port}`;
  let serverRoot=root;
  if(process.env.PERF_BASELINE_REF){
    const archive=path.join(temp,'baseline.zip');serverRoot=path.join(temp,'baseline');
    execFileSync('git',['archive','--format=zip','-o',archive,process.env.PERF_BASELINE_REF],{cwd:root});
    execFileSync(process.env.PYTHON||'python',['-c','import sys,zipfile; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])',archive,serverRoot]);
  }
  const child=spawn(process.env.PYTHON||'python',['-u','run.py','--demo','--host','127.0.0.1','--port',String(port)],{
    cwd:serverRoot,env:{...process.env,STORAGE_BACKEND:'local',ADMIN_TOKEN:'synthetic-benchmark',DATA_DIR:temp,
      DB_PATH:path.join(temp,'demo.db'),ACCESS_TOKEN:'',LLM_BASE_URL:'',LLM_API_KEY:'',RATE_LIMIT_PER_MIN:'100000'},stdio:['ignore','pipe','pipe']});
  let log='';child.stdout.on('data',d=>log+=d);child.stderr.on('data',d=>log+=d);
  let browser;
  try{
    let ready=false;
    for(let i=0;i<100;i++){if(child.exitCode!==null)throw new Error(log);try{const r=await fetch(base+'/api/health');if(r.ok){ready=true;break;}}catch{}await pause(100);}
    if(!ready)throw new Error('Local benchmark server failed to start');
    browser=await chromium.launch({headless:true,channel:process.env.PLAYWRIGHT_CHANNEL||'chrome'});
    const results=[],runs=Number(process.argv[3]||3);
    const loginContext=await browser.newContext();
    const login=await loginContext.request.post(base+'/api/auth/login',{data:{username:'admin',password:'admin'}});
    if(!login.ok())throw new Error('Synthetic administrator login failed: '+login.status());
    const storageState=await loginContext.storageState();await loginContext.close();
    const paths=process.env.PERF_PATHS?.split(',')||['/login','/','/read','/results','/workspace','/jobs','/settings'];
    for(const target of paths)for(let run=0;run<runs;run++){
      const context=await browser.newContext({viewport:{width:1440,height:1000},...(target==='/login'?{}:{storageState})});
      const page=await context.newPage(),errors=[];page.on('pageerror',e=>errors.push(e.message));
      await page.addInitScript(()=>{
        window.__webPerf={lcp_ms:0,long_tasks:[]};
        new PerformanceObserver(list=>{for(const e of list.getEntries())window.__webPerf.lcp_ms=e.startTime;}).observe({type:'largest-contentful-paint',buffered:true});
        new PerformanceObserver(list=>{for(const e of list.getEntries())window.__webPerf.long_tasks.push({start_ms:e.startTime,duration_ms:e.duration});}).observe({type:'longtask',buffered:true});
      });
      const cdp=await context.newCDPSession(page);
      await cdp.send('Network.enable');
      await cdp.send('Network.emulateNetworkConditions',{offline:false,latency:40,downloadThroughput:512*1024,uploadThroughput:512*1024});
      for(const visit of ['cold','warm']){
        await page.goto(base+target,{waitUntil:'networkidle'});
        if(new URL(page.url()).pathname!==target)throw new Error('Unexpected redirect for '+target+': '+page.url());
        await page.evaluate(()=>document.fonts.ready);
        const data=await page.evaluate(()=>{
          const all=performance.getEntriesByType('resource');
          const statics=all.filter(r=>new URL(r.name).pathname.startsWith('/static/'));
          const nav=performance.getEntriesByType('navigation')[0];
          return {fcp_ms:Math.round(performance.getEntriesByName('first-contentful-paint')[0]?.startTime||0),
            lcp_ms:Math.round(window.__webPerf.lcp_ms),long_tasks:window.__webPerf.long_tasks,
            dom_nodes:document.querySelectorAll('*').length,
            load_ms:Math.round(nav.loadEventEnd),requests:all.length+1,
            static_requests:statics.length,static_network_requests:statics.filter(r=>r.transferSize>0).length,
            static_transfer_bytes:statics.reduce((n,r)=>n+r.transferSize,0),
            resources:statics.map(r=>({path:new URL(r.name).pathname,transfer:r.transferSize,encoded:r.encodedBodySize,start_ms:Math.round(r.startTime),end_ms:Math.round(r.responseEnd)})),
            api:all.filter(r=>new URL(r.name).pathname.startsWith('/api/')).map(r=>({path:new URL(r.name).pathname,start_ms:Math.round(r.startTime),end_ms:Math.round(r.responseEnd)}))};
        });
        if(errors.length)throw new Error(errors.join('\n'));
        results.push({path:target,run,visit,...data});
        const {resources,...summary}=results.at(-1);console.log(JSON.stringify(summary));
      }
      await context.close();
    }
    // Exercise the persistent shell too, rather than only hard navigations.
    const context=await browser.newContext({storageState}),page=await context.newPage(),errors=[];
    page.on('pageerror',e=>errors.push(e.message));
    await page.goto(base+'/workspace',{waitUntil:'networkidle'});
    await page.evaluate(()=>window.__perfShell='kept');
    for(const destination of ['/jobs','/results','/workspace']){
      await page.evaluate(url=>App.navigate(url),destination);
      await page.waitForLoadState('networkidle');
      const state=await page.evaluate(()=>({marker:window.__perfShell,fonts:document.querySelectorAll('link[data-app-fonts]').length,
        versioned:!!document.querySelector('meta[name="app-fonts"]')}));
      if(state.marker!=='kept'||(state.versioned&&state.fonts!==1))throw new Error('Shell/font lifetime regression');
    }
    if(errors.length)throw new Error(errors.join('\n'));
    await context.close();
    const interactions=process.env.PERF_INTERACTIONS==='1'?await require('./measure_web_interactions.cjs')({browser,base,storageState,output:process.argv[2]}):null;
    const sessions=process.env.PERF_SESSIONS==='1'?await require('./measure_web_sessions.cjs')({browser,base,storageState}):null;
    const output={baseline_ref:process.env.PERF_BASELINE_REF||null,browser:browser.version(),latency_ms:40,throughput_bytes_per_second:512*1024,runs,spa_navigation:'passed',interactions,sessions,results};
    await fs.writeFile(process.argv[2]||path.join(temp,'result.json'),JSON.stringify(output,null,2));
  }finally{
    await browser?.close();child.kill();await new Promise(resolve=>child.exitCode!==null?resolve():child.once('exit',resolve));
    const resolved=path.resolve(temp),prefix=path.resolve(os.tmpdir())+path.sep;
    if(!resolved.startsWith(prefix)||!path.basename(resolved).startsWith('nbe-loading-'))throw new Error('Unexpected benchmark cleanup directory');
    await fs.rm(resolved,{recursive:true,force:true});
  }
})().catch(e=>{console.error(e);process.exitCode=1;});

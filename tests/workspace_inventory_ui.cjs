// Optional browser regression. Synthetic APIs; no production/paid requests.
const {chromium}=require('playwright'),assert=require('node:assert/strict'),fs=require('node:fs/promises'),path=require('node:path');
const root=path.resolve(__dirname,'..');
const states={completed:3,generating:2,failed:1,paused:1,uncertain:1,cancelled:1,unknown:0};
const inventory={standard:{state:'ok',articles:12,possible_pairs:18,tasks:states,personal:{state:'known',available:3,articles:4}},human_ai:{state:'ok',scope:'server_public',generated:7,available:null,pending_validation:7,prepared:7,plan_prepared:5,other_prepared:2,plan_mode:'multiple',plan_count:2,archived_plan_count:0,tasks:states,personal:{state:'needs_validation',available:null,pending_validation:1}},long_form:{state:'ok',scope:'server_public',available:null,pending_validation:2,groups:3,versions:7,standalone_versions:1,generated_chapters:15,published_groups:2,group_states:{...states,completed:1,generating:1,failed:1,paused:0,uncertain:0,cancelled:0},version_states:states,personal:{state:'needs_validation',available:null,pending_validation:1}}};
// Frozen 80fb083 contract: persisted waiting must render execution.running.
const longTask={id:'contract-task',name:'进度契约测试',enabled:true,status:'waiting',spec:{source_mode:'model',max_runs:1,turns:3,interval_seconds:3600,max_calls:8,max_tokens:200000,daily_calls:20,daily_tokens:500000},progress:{runs:1,run_id:1,completed_turns:1,turns:3,calls:2,reserved_tokens:100},execution:{state:'running',phase:'chapter',current_chapter:2,reason_code:'model_wait',reason:'等待模型结果',action:'保留已确认章节',model_wait_includes_response:true,can_retry:false,requires_acknowledgement:false},error_code:'',last_success_at:'2026-10-07T00:00:00Z',content_url:'/api/admin/long-context/tasks/contract-task/content'};
(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.PLAYWRIGHT_CHANNEL||'chrome'});
  try{
    const page=await browser.newPage({viewport:{width:1440,height:1000}}),errors=[];
    page.on('pageerror',e=>errors.push(e.message));
    let fail=false,empty=false,inventoryCalls=0,canEdit=false,legacyInventoryCalls=0;
    const pages={'/workspace':'workspace','/jobs':'jobs','/human-ai-inventory':'human-ai-inventory','/long-context':'long-context','/long-arena':'long-arena','/':'arena'};
    await page.route('**/*',async route=>{
      const p=new URL(route.request().url()).pathname;
      if(p.startsWith('/static/')||pages[p]){
        const file=path.join(root,p.startsWith('/static/')?p.slice(1):`static/${pages[p]}.html`);
        return route.fulfill({status:200,contentType:{'.html':'text/html','.js':'text/javascript','.css':'text/css','.woff2':'font/woff2'}[path.extname(file)]||'application/octet-stream',body:await fs.readFile(file)});
      }
      let data={};
      if(p==='/api/auth/me')data={user:{username:'界面测试管理员',role:'admin'},csrf:'synthetic',can_manage_accounts:true};
      else if(p==='/api/config')data={site_name:'novel-blind-eval',storage_backend:'drive',preview:true};
      else if(p==='/api/admin/workspace/inventory'){
        inventoryCalls++;
        if(fail)return route.fulfill({status:503,contentType:'application/json',body:JSON.stringify({error:'模拟失败'})});
        data=empty?{standard:{...inventory.standard,articles:0,possible_pairs:0},human_ai:{...inventory.human_ai,generated:0,available:0,pending_validation:0,prepared:0,plan_prepared:0,other_prepared:0},long_form:{...inventory.long_form,available:0,pending_validation:0,groups:0,versions:0,generated_chapters:0}}:inventory;
      }
      else if(p==='/api/admin/workspace')data={models:1,premises:4,texts:999,configured:true,experiments:[]};
      else if(p==='/api/admin/jobs')data={jobs:[],limits:{}};
      else if(p==='/api/admin/generation-schedules')data={schedules:[],runs:[]};
      else if(p==='/api/admin/long-context/tasks')data={tasks:[longTask],limits:{}};
      else if(p==='/api/admin/long-context/tasks/contract-task/content')data={name:longTask.name,progress:longTask.progress,stories:[{label:'已确认版本',chapters:[{chapter:1,content:'合成的已保存章节，验证工作台入口。'}]}]};
      else if(p==='/api/admin/human-ai/inventory'){legacyInventoryCalls++;data={error:'默认计划接口不得用于全站统计'};}
      else if(p==='/api/admin/human-ai/plans')data={can_edit:canEdit,default_plan_id:'default',plans:['default','second'].map(id=>({scope:'server_public',target_mode:'global_shared',public_inventory:{scope:'server_public',generated:0,available:0,pending_validation:0,generating:0,failed:0,uncertain:0,budget_wait:0,healthy_reserved:0},capacity:{plan_max:12,all_human_ai_max:24},plan_mode:'multiple',service_state:'disabled',plan:{id,name:id==='default'?'默认计划':'第二个独立计划',revision:1,archived:false,enabled:false,target_inventory:12,max_pending:3,interval_seconds:30,daily_calls:40,daily_tokens:200000,owners:[],extraction_snapshot:{model:'合成提炼模型'}},accounts:[],inventory:[],tasks:[],conflicts:[],usage:{calls:0,reserved_tokens:0}}))};
      else if(p==='/api/admin/long-context/reviews')data={reviews:[]};
      else if(p==='/api/admin/long-context/dashboard')data={strategies:[],runs:[]};
      else if(p==='/api/long-context/next')data={done:true};
      else if(p==='/api/admin/model-groups')data={profiles:[],groups:[]};
      else if(p==='/api/admin/overview')data={premises:[],variants:[]};
      else if(p==='/api/admin/batches')data={batches:[]};
      return route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(data)});
    });
    const output=path.join(root,'outputs/workspace-inventory');await fs.mkdir(output,{recursive:true});
    const loaded=()=>page.locator('[data-inventory-status]').filter({hasText:'已更新'}).waitFor();
    for(const name of ['workspace','jobs']){
      await page.goto('http://localhost:18888/'+name);await loaded();
      assert.equal(await page.locator('[data-inventory-card]').count(),3);
      assert.ok(!(await page.locator('main').innerText()).includes('999'));
      if(name==='jobs'){
        const task=page.locator('[data-motion-key="named-contract-task"]');await task.waitFor();
        assert.equal(await task.locator('.pill').innerText(),'运行中');
        assert.ok((await task.innerText()).includes('续写第 2 章'));
        assert.ok((await task.innerText()).includes('1/3 章'));
      }
      for(const width of [320,390,768,1440]){
        await page.setViewportSize({width,height:1000});
        assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false,`${name} at ${width}`);
        await page.locator('[data-workspace-inventory]').screenshot({path:path.join(output,`${name}-${width}.png`)});
      }
    }
    await page.locator('.inventory-entry a[href="/jobs#ordinary-supply"]').click();
    await page.locator('#ordinary-supply').waitFor();
    await page.evaluate(()=>window.navigationSentinel='same-document');
    // Actual SPA transition between the two pages must not reload the document.
    await page.locator('a[href="/workspace"]').first().click();await loaded();
    assert.equal(await page.evaluate(()=>window.navigationSentinel),'same-document');
    await page.locator('[data-auto-open]').first().click();await page.locator('#autoName').fill('尚未保存的计划名称');
    const count=inventoryCalls;
    await page.evaluate(()=>document.querySelector('[data-inventory-refresh]').click());
    await page.waitForFunction(()=>document.querySelector('[data-inventory-status]').textContent.includes('已更新'));
    assert.equal(await page.locator('#autoName').inputValue(),'尚未保存的计划名称');
    assert.ok(inventoryCalls>count);
    page.once('dialog',d=>d.accept());await page.locator('.dialog-close').click();
    fail=true;await page.locator('[data-inventory-refresh]').click();
    await page.locator('[data-inventory-status]').filter({hasText:'读取失败'}).waitFor();
    assert.equal(await page.locator('.inventory-metric').filter({hasText:'统计暂不可用'}).count(),3);
    await page.locator('[data-workspace-inventory]').screenshot({path:path.join(output,'error.png')});
    fail=false;empty=true;await page.locator('[data-inventory-refresh]').click();await loaded();
    assert.equal(await page.locator('.inventory-metric strong').first().innerText(),'0');empty=false;
    // Follow actual links and assert target DOM exists (not just a matching URL).
    await page.locator('.inventory-entry a[href="/human-ai-inventory#inventoryForm"]').click();
    await page.locator('#inventoryForm').waitFor();assert.ok(page.url().endsWith('/human-ai-inventory#inventoryForm'));
    await page.locator('#inventoryPermission').filter({hasText:'只读查看'}).waitFor();
    assert.equal(await page.locator('#inventoryFields').evaluate(el=>el.disabled),true);
    assert.equal(await page.locator('#inventoryForm [name="profile_id"]').isDisabled(),true);
    assert.equal(await page.locator('#inventoryPlan option').count(),2);
    assert.equal(await page.locator('#inventoryNew').isDisabled(),true);
    assert.ok((await page.locator('main').innerText()).includes('每个计划独立配置'));
    assert.ok((await page.locator('#inventoryModels').innerText()).includes('合成提炼模型'));
    await page.goto('http://localhost:18888/human-ai-inventory?plan=second#inventoryForm');
    await page.waitForFunction(()=>document.querySelector('#inventoryPlan').value==='second');
    assert.equal(await page.locator('[name="name"]').inputValue(),'第二个独立计划');
    canEdit=true;await page.reload();
    await page.locator('#inventoryPermission').filter({hasText:'可新增'}).waitFor();
    await page.locator('#inventoryNew').click();
    assert.equal(await page.locator('#inventorySave').innerText(),'创建计划');
    assert.equal(await page.locator('#inventoryForm [name="enabled"]').inputValue(),'no');
    assert.equal(legacyInventoryCalls,0);
    // This only verifies entry and unsaved draft creation; no plan is submitted.

    await page.goto('http://localhost:18888/workspace');await loaded();
    await page.locator('[data-inventory-card="long_form"] a[href="/long-context"]').click();
    await page.locator('#createComparison').waitFor();
    await page.goto('http://localhost:18888/workspace');await loaded();
    await page.locator('[data-inventory-card="long_form"] a[href="/jobs#long-tasks"]').click();
    await page.locator('[data-motion-key="named-contract-task"] a').click();
    await page.locator('#taskContent').filter({hasText:'合成的已保存章节'}).waitFor();
    assert.ok(page.url().endsWith('/long-context?task=contract-task#task-content'));
    await page.locator('#task-content').screenshot({path:path.join(output,'confirmed-chapter.png')});
    await page.goto('http://localhost:18888/workspace');await loaded();
    await page.locator('[data-inventory-card="long_form"] a[href="/long-arena"]').click();
    await page.locator('#reviewStatus').filter({hasText:'暂时没有'}).waitFor();
    await page.goto('http://localhost:18888/workspace');await loaded();
    await page.locator('[data-inventory-card="human_ai"] a[href="/"]').click();
    await page.locator('[data-mode="human_ai"]').waitFor();
    assert.deepEqual(errors,[]);
    console.log('PASS: both pages at 320/390/768/1440px, SPA, edit preservation, error/empty, inventory/long/reader destinations; 80fb083 execution/confirmed chapter; 7457c08 plan list/deep link/read-only/new draft. Synthetic APIs, no real worker. Screenshots: outputs/workspace-inventory');
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});

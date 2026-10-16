const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
function moduleUnderTest(){const ctx={};vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../static/workspace-inventory.js'),'utf8')+'\nglobalThis.inventory=WorkspaceInventory;',ctx);return ctx.inventory;}
test('unknown/error/loading keep three categories and actual inventory management entry',()=>{
  const ui=moduleUnderTest();
  for(const loading of [true,false]){
    const html=ui.render(null,loading);
    assert.equal((html.match(/data-inventory-card=/g)||[]).length,3);
    assert.ok(html.includes(loading?'正在读取':'统计暂不可用'));
    assert.ok(html.includes('/human-ai-inventory#inventoryForm'));
    assert.ok(html.includes('/long-context'));
    assert.ok(html.includes('/long-arena'));
    assert.ok(!html.includes('<strong>0</strong>'));
  }
});
test('different units, current account uncertainty and multi-plan permissions remain explicit',()=>{
  const html=moduleUnderTest().render({standard:{state:'ok',articles:5,possible_pairs:8,personal:{state:'known',available:1,articles:2}},human_ai:{state:'ok',scope:'server_public',generated:3,prepared:3,plan_prepared:2,other_prepared:1,plan_mode:'multiple',plan_count:3,archived_plan_count:1,personal:{state:'needs_validation',available:null,pending_validation:1}},long_form:{state:'ok',groups:1,group_states:{completed:1},versions:2,generated_chapters:6,standalone_versions:0,published_groups:1,personal:{state:'no_reader'}}});
  for(const text of ['5</strong> 篇','8 种','3</strong> 场已生成公共内容','1</strong> 组已生成对照','2 个生成版本','6 章（各版本累计）','当前账号可用','待核验','没有读者身份','普通管理员只读','管理员 API 密钥可配置','全部计划 2 场','其他准备 1 场','3 个计划','默认计划只是其中一部分'])assert.ok(html.includes(text),text);
  assert.ok(!html.includes('null'));assert.ok(!html.includes('undefined'));assert.ok(!html.includes('新增计划'));
});
test('unintegrated singleton and unknown capabilities are not advertised as multiple plans',()=>{
  const ui=moduleUnderTest();
  const html=ui.render({human_ai:{state:'ok',plan_mode:'singleton',plan_prepared:2,other_prepared:1}});
  assert.ok(html.includes('旧版单例 待核验 场'));assert.ok(html.includes('需先集成多计划版本'));assert.ok(!html.includes('全部计划'));
  assert.ok(ui.render({human_ai:{state:'ok'}}).includes('库存计划能力待核验'));
});
test('two readers see the same public counts while their read history differs',()=>{
  const ui=moduleUnderTest(),stock={state:'ok',scope:'server_public',generated:7,available:null,plan_mode:'multiple',plan_prepared:7,other_prepared:0,plan_count:2,archived_plan_count:0,tasks:{completed:7,generating:2,failed:3,uncertain:1}};
  const a=ui.render({human_ai:{...stock,personal:{state:'known',available:0}}});
  const b=ui.render({human_ai:{...stock,personal:{state:'needs_validation',pending_validation:7}}});
  assert.equal(a.split('inventory-personal')[0],b.split('inventory-personal')[0]);
  assert.match(a,/7<\/strong> 场已生成公共内容/);assert.match(a,/<dt>可评测<\/dt><dd>待核验 场/);
  assert.match(a,/已领取不消耗库存/);assert.doesNotMatch(a,/归属于准备账号|未领取/);
});
test('missing global eligibility never falls back to private counts, publications or legacy prepared',()=>{
  const html=moduleUnderTest().render({human_ai:{state:'ok',prepared:888,personal:{state:'known',available:777}},long_form:{state:'ok',groups:333,published_groups:222,group_states:{completed:111},personal:{state:'known',available:99}}});
  assert.doesNotMatch(html,/888|777<\/strong> 场已生成/);
  assert.equal((html.match(/<dt>可评测<\/dt><dd>待核验/g)||[]).length,2);
  assert.match(html,/111<\/strong> 组已生成/);assert.match(html,/222 组已送评/);
});
test('empty confirmed public pool is zero; malformed or absent numbers stay unknown',()=>{
  const ui=moduleUnderTest();
  const html=ui.render({human_ai:{state:'ok',scope:'server_public',generated:0,available:0,tasks:{generating:0,failed:0}}});
  assert.match(html,/0<\/strong> 场已生成公共内容/);assert.match(html,/<dt>可评测<\/dt><dd>0 场/);
  for(const n of [null,undefined,-1,NaN,Infinity,'7']){
    const bad=ui.render({human_ai:{state:'ok',scope:'server_public',generated:n,available:n}});
    assert.match(bad,/待核验<\/strong> 场已生成/);assert.doesNotMatch(bad,/>null|>undefined|>NaN|>Infinity/);
  }
});
test('inventory refresh is single flight and never writes after leaving the page',async()=>{
  const pending=[],controller=new AbortController();let writes=0;
  const grid={set innerHTML(s){writes++;}},notice={},button={};
  const root={set innerHTML(s){},querySelector:s=>s==='.inventory-grid'?grid:s==='[data-inventory-refresh]'?button:notice};
  const task=moduleUnderTest().setup({$:()=>root,api:()=>new Promise(resolve=>pending.push(resolve)),signal:controller.signal,on(){}});
  for(let i=0;i<20;i++)task.refresh();
  assert.equal(pending.length,1);assert.equal(button.disabled,true);
  const before=writes;controller.abort();pending[0]({});await new Promise(r=>setImmediate(r));
  assert.equal(writes,before);task.refresh();assert.equal(pending.length,1);
});
test('failed refresh discards stale counts and can be retried without a timer',async()=>{
  let fail=true,calls=0;const controller=new AbortController(),grid={},notice={},button={};
  const root={querySelector:s=>s==='.inventory-grid'?grid:s==='[data-inventory-refresh]'?button:notice};
  const task=moduleUnderTest().setup({$:()=>root,api:async()=>{calls++;if(fail)throw new Error('SECRET error');return {};},signal:controller.signal,on(){}});
  await task.refresh();assert.ok(grid.innerHTML.includes('统计暂不可用'));assert.ok(!grid.innerHTML.includes('SECRET'));assert.equal(button.disabled,false);
  fail=false;await task.refresh();assert.equal(calls,2);assert.ok(notice.textContent.includes('已更新'));controller.abort();
});

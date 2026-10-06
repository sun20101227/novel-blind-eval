const {test}=require('node:test');
const assert=require('node:assert/strict');
const {readFileSync}=require('node:fs');
const {join}=require('node:path');
const vm=require('node:vm');

function fixture(){
  const html=readFileSync(join(__dirname,'../static/results.html'),'utf8');
  const source=html.slice(html.indexOf('const detailViews='),html.indexOf('document.addEventListener("click", e => { const tr'));
  let complete,finishExit,requests=0,rows=[];
  const context={VARS:{},esc:s=>s,api:()=>{requests++;return new Promise(resolve=>complete=resolve);},
    document:{createElement:()=>({hidden:false})},
    App:{motion:{enter:()=>Promise.resolve(true),exit:()=>new Promise(resolve=>finishExit=resolve)}}};
  vm.runInNewContext(source,context);
  const tr={isConnected:true,dataset:{id:'1'},setAttribute(k,v){this[k]=v;},after(row){rows.push(row);}};
  return {tr,rows,toggle:()=>context.toggleDetail(tr),complete:()=>complete({items:[]}),finish:()=>finishExit(true),requests:()=>requests};
}

test('repeated clicks share one pending highlight request and honor the final visibility',async()=>{
  const f=fixture(),pending=f.toggle();await f.toggle();
  assert.equal(f.requests(),1);f.complete();await pending;
  assert.equal(f.rows.length,1);assert.equal(f.rows[0].hidden,true);
  await f.toggle();assert.equal(f.rows[0].hidden,false);assert.equal(f.requests(),1);
});

test('a stale close cannot hide a detail that was reopened',async()=>{
  const f=fixture(),pending=f.toggle();f.complete();await pending;
  const closing=f.toggle();await f.toggle();f.finish();await closing;
  assert.equal(f.rows[0].hidden,false);assert.equal(f.tr['aria-expanded'],'true');
});

test('filtering away a row while its request is pending creates no detached detail',async()=>{
  const f=fixture(),pending=f.toggle();f.tr.isConnected=false;f.complete();await pending;
  assert.equal(f.rows.length,0);
});

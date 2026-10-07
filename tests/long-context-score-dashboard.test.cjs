const {test}=require('node:test');
const {readFileSync}=require('node:fs');
const {join}=require('node:path');
const html=readFileSync(join(__dirname,'../static/long-context.html'),'utf8');
test('long context dashboard renders strategy, logic, consistency and recovery metrics',()=>{
  for(const text of ['策略对比','因果性','人物动机','伏笔回收','时间线 / 设定','前后文连续性','失败恢复','重试告警','/api/admin/long-context/dashboard'])
    if(!html.includes(text)) throw new Error(`missing ${text}`);
});
test('long context dashboard does not render raw source or model fields',()=>{
  for(const text of ['source_digest','model_snapshot','compressed_context','hidden-prompt','hidden-response'])
    if(html.includes(text)) throw new Error(`raw field exposed: ${text}`);
});

test('administrator refresh shows chapter and overall new evidence separately',async()=>{
  const assert=require('node:assert/strict'),vm=require('node:vm');
  const script=html.match(/<script>(App\.mount[\s\S]*?)<\/script>/)[1];
  const nodes={},calls=[];
  const $=id=>nodes[id]??={innerHTML:'',textContent:'',events:{},addEventListener(k,f){this.events[k]=f;}};
  let fresh=0;
  vm.runInNewContext(script,{LongTasks:{setup(){}},App:{mount:f=>f({$,header(){},toast:assert.fail,
    document:{addEventListener(){}},sessionReady:Promise.resolve(),
    api:async path=>{calls.push(path);return path.endsWith('/reviews')?{reviews:[{
      review_id:'fresh-review',axis:'strategy',status:'awaiting_reviews',minimum_readers:1,split:'training',
      chapters:{independent_readers:fresh,paired_delta:fresh?1:null},
      overall:{independent_readers:fresh,paired_delta:fresh?-1:null},
      usable_for_training:Boolean(fresh),old_sample_score:999
    }]}:{strategies:[],runs:[]};}
  })}});
  await new Promise(resolve=>setImmediate(resolve));
  assert.match($('#reviewSupply').innerHTML,/逐章完整读者 0 · 整体读者 0/);
  assert.doesNotMatch($('#reviewSupply').innerHTML,/999/);
  fresh=1;await $('#refresh').events.click();
  assert.match($('#reviewSupply').innerHTML,/逐章完整读者 1 · 整体读者 1/);
  assert.match($('#reviewSupply').innerHTML,/逐章配对差 1\.00 · 整体配对差 -1\.00/);
  assert.match($('#reviewSupply').innerHTML,/新开发反馈已满足读者门槛/);
  assert.equal(calls.filter(x=>x.endsWith('/reviews')).length,2);
});

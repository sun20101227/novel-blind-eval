const {test}=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm');
const {readFileSync}=require('node:fs');
const script=readFileSync(require('node:path').join(__dirname,'../static/long-arena.js'),'utf8');
const dimensions=['causality','motivation','foreshadowing','timeline'];
const pair={id:'opaque-issue',chapter:1,a:{previous:'<early>',content:'<script>alert(1)</script>'},b:{previous:'前文',content:'乙正文'}};
const flush=()=>new Promise(resolve=>setImmediate(resolve));
function setup(api){
  const nodes={};
  const $=id=>nodes[id]??=( {hidden:false,disabled:false,textContent:'',innerHTML:'',events:{},addEventListener(name,fn){this.events[name]=fn;}} );
  const errors=[];
  vm.runInNewContext(script,{App:{mount:fn=>fn({$,api,header:()=>{},sessionReady:Promise.resolve(),toast:x=>errors.push(x)})},FormData:class{constructor(form){this.fields=form.fields;}get(k){return this.fields[k]??null;}}});
  return {nodes,$,errors};
}
test('reader receives an escaped anonymous pair and sends numeric scores only',async()=>{
  const calls=[];
  const fx=setup(async(path,options)=>{calls.push({path,...options});return path.endsWith('/next')?pair:{counted:true};});
  await flush();
  assert.match(fx.$('#reviewPair').innerHTML,/&lt;script&gt;/);
  assert.doesNotMatch(fx.$('#reviewPair').innerHTML,/<script>/);
  assert.equal(fx.$('#chapterTitle').textContent,'第 1 章');
  const form=fx.$('#reviewForm');form.fields={};
  for(const side of ['a','b'])for(const dim of dimensions)form.fields[`${side}_${dim}`]='4';
  await form.events.submit({preventDefault(){},currentTarget:form});
  assert.equal(calls[1].path,'/api/long-context/vote');
  assert.deepEqual(Object.keys(calls[1].body),['id','a','b']);
  assert.equal(calls[1].body.a.causality,4);
  assert.equal(form.hidden,true);
  await form.events.submit({preventDefault(){},currentTarget:form});
  assert.equal(calls.length,2);
});
test('incomplete scores are rejected locally and failed submit retains the issue for retry',async()=>{
  let votes=0;
  const fx=setup(async path=>{if(path.endsWith('/next'))return pair;votes++;throw Error('网络中断');});
  await flush();
  const form=fx.$('#reviewForm');form.fields={};
  await form.events.submit({preventDefault(){},currentTarget:form});
  assert.equal(votes,0);
  for(const side of ['a','b'])for(const dim of dimensions)form.fields[`${side}_${dim}`]='3';
  await form.events.submit({preventDefault(){},currentTarget:form});
  assert.equal(votes,1);
  assert.equal(fx.$('#reviewSubmit').disabled,false);
  assert.equal(form.hidden,false);
});
test('overall ballot labels and completion describe the complete story',async()=>{
  const fx=setup(async path=>path.endsWith('/next')?{...pair,scope:'overall',chapter:0}:{counted:true});
  await flush();
  assert.equal(fx.$('#chapterTitle').textContent,'整体故事对照');
  assert.match(fx.$('#reviewPair').innerHTML,/整体故事剧情评分/);
  assert.doesNotMatch(fx.$('#reviewPair').innerHTML,/本章/);
  const form=fx.$('#reviewForm');form.fields={};
  for(const side of ['a','b'])for(const dim of dimensions)form.fields[`${side}_${dim}`]='4';
  await form.events.submit({preventDefault(){},currentTarget:form});
  assert.equal(fx.$('#reviewStatus').textContent,'整体评分已保存，可以继续下一组。');
});

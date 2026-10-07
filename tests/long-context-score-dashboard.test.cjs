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

const {test}=require('node:test');
const assert=require('node:assert/strict');
const {readFileSync}=require('node:fs');
const {join}=require('node:path');
const vm=require('node:vm');

test('download handoff previews only; explicit confirmation imports with the selected parameters',async()=>{
  const nodes=new Map(), calls=[];let click;
  const $=id=>{if(!nodes.has(id))nodes.set(id,{dataset:{},hidden:true,value:'',textContent:''});return nodes.get(id);};
  $('#novelCount').value='3';$('#novelGenre').value='悬疑';
  const context={$,URLSearchParams,location:{search:'?import_file=file%2Fone'},esc:s=>s,
    document:{addEventListener:(type,handler)=>{if(type==='click')click=handler;}},header(){},toast(){},sessionReady:Promise.resolve(),
    api:async(path,options)=>{calls.push({path,body:options?.body});
      if(path.endsWith('/preview'))return {name:'合成作品.txt',chapters:6};
      if(path.endsWith('/books'))return {books:[]};
      if(path.endsWith('/import'))return {job_id:42};
      throw Error(path);
    }};
  context.App={mount:fn=>fn(context),motion:{enter(){}},saved(){}};
  vm.runInNewContext(readFileSync(join(__dirname,'../static/library.js'),'utf8'),context);
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(calls.filter(c=>c.path.endsWith('/import')).length,0);
  assert.equal(calls.find(c=>c.path.endsWith('/preview')).body.file_id,'file/one');
  assert.equal($('#downloadedImport').hidden,false);
  const button=$('#importDownloaded');
  await click({target:{closest:()=>button}});
  const imports=calls.filter(c=>c.path.endsWith('/import'));
  assert.equal(imports.length,1);
  assert.deepEqual(JSON.parse(JSON.stringify(imports[0].body)),{file_id:'file/one',n:3,genre:'悬疑'});
  assert.match($('#bookStatus').textContent,/#42/);
});

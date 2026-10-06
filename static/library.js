App.mount(({ $, api, document, header, sessionReady, toast }) => {
header('/library');
const adminApi=api;
const importFile=new URLSearchParams(location.search).get('import_file');
async function prepareDownloaded(){
  if(!importFile)return;
  const r=await adminApi('/api/admin/system/books/preview',{method:'POST',body:{file_id:importFile}});
  $('#downloadedInfo').textContent=`${r.name} · ${r.chapters} 章。请先设置上方的抽取章节数和题材，确认后才会调用模型导入。`;
  $('#importDownloaded').dataset.bookImport=importFile;$('#downloadedImport').hidden=false;App.motion.enter($('#downloadedImport'));
}

let booksNext='', booksLoading=false;
async function loadBooks(more=false){
  if(booksLoading)return;
  booksLoading=true;
  try{
    const r=await adminApi('/api/admin/system/books'+(more?'?page='+encodeURIComponent(booksNext):''));
    const sources={legacy_unknown:'历史来源未知',admin_api:'管理员 API',admin_token:'管理口令',automation:'自动化供稿',download:'下载队列',system:'系统',user_api:'个人 API',user_web:'用户网页',admin_web:'管理员网页'};
    const html=r.books.map(book=>{const u=book.uploader||{};return `<div class="file-row"><span>${esc(book.name)}<small>上传者：${esc(u.username?u.username+'（账户 #'+u.user_id+'）':sources[u.source]||'历史来源未知')} · ${esc(sources[u.source]||'历史来源未知')}${book.uploaded_at?' · '+esc(book.uploaded_at):''}</small></span><button class="ghost" data-book-preview="${esc(book.id)}">预览</button><button class="ghost" data-book-import="${esc(book.id)}">从云盘导入</button></div>`;}).join('');
    if(more)$('#cloudBooks').insertAdjacentHTML('beforeend',html);else $('#cloudBooks').innerHTML=html||'<p>还没有上传小说。</p>';
    booksNext=r.next_page||'';$('#moreBooks').hidden=!booksNext;
  }finally{booksLoading=false;}
}
async function encodedFile(input, max){
  const f=$(input).files[0];if(!f)throw new Error("请先选择文件");
  if(!f.size || f.size>max)throw new Error("文件为空或超过大小限制");
  const bytes=new Uint8Array(await f.arrayBuffer());let binary="";
  for(let i=0;i<bytes.length;i+=32768)binary+=String.fromCharCode(...bytes.subarray(i,i+32768));
  return {name:f.name,data:btoa(binary)};
}

document.addEventListener('click',async e=>{const b=e.target.closest('button');if(!b||b.disabled)return;b.disabled=true;try{if(b.id==="importNovel" || b.id==='uploadNovel'){

      const upload=await encodedFile("#novelFile",16*1024*1024);
      const file=await adminApi('/api/admin/system/books',{method:'POST',body:upload});
      $("#novelFile").value="";App.saved();$('#bookStatus').textContent='TXT 已保存并校验，可随时从云盘读取。';await loadBooks();
      if(b.id==='importNovel'){const r=await adminApi('/api/admin/system/import',{method:'POST',body:{file_id:file.id,n:Number($('#novelCount').value),genre:$('#novelGenre').value}});$('#bookStatus').textContent=`正在从云盘导入，任务 #${r.job_id}`;}
    }else if(b.dataset.bookImport){const r=await adminApi('/api/admin/system/import',{method:'POST',body:{file_id:b.dataset.bookImport,n:Number($('#novelCount').value),genre:$('#novelGenre').value}});$('#bookStatus').textContent=`正在从云盘导入，任务 #${r.job_id}`;
    }else if(b.dataset.bookPreview){const r=await adminApi('/api/admin/system/books/preview',{method:'POST',body:{file_id:b.dataset.bookPreview}});$('#bookPreview').hidden=false;$('#bookPreview').textContent=`${r.name} · ${r.chapters} 章 · ${r.bytes} 字节\n\n${r.preview}`;App.motion.enter($('#bookPreview'));
    }else if(b.id==='refreshBooks'){await loadBooks();
    }else if(b.id==='moreBooks'){await loadBooks(true);
    } }catch(err){$('#bookStatus').textContent=err.message;}finally{b.disabled=false;}});
sessionReady.then(()=>Promise.all([loadBooks(),prepareDownloaded()])).catch(e=>$('#bookStatus').textContent=e.message);
});

window.UserKeyEditor ||= class {
  constructor(root, api, on, signal){
    Object.assign(this,{root,api,signal,busy:false});
    on(root,'click',e=>this.click(e));
    signal.addEventListener('abort',()=>this.clear(),{once:true});
  }
  clear(){this.root.querySelector('[data-personal-value]').value='';this.root.querySelector('[data-personal-reveal]').hidden=true;}
  async load(){this.clear();const r=await this.api('/api/user/api-key');if(this.signal.aborted)return;
    this.exists=r.exists;this.root.querySelector('[data-personal-info]').textContent=r.exists?`${r.masked_key} · ${new Date(r.created_at).toLocaleString()}`:'尚未生成个人密钥';
    this.root.querySelector('[data-personal-revoke]').disabled=!r.exists;
    this.root.querySelector('[data-personal-generate]').textContent=r.exists?'重置个人密钥':'生成个人密钥';
  }
  async click(e){
    const b=e.target.closest('button');if(!b||b.disabled||this.busy)return;
    const d=b.dataset,status=this.root.querySelector('[data-personal-status]');
    if(d.personalClose!==undefined){this.clear();this.root.querySelector('[data-personal-generate]').focus();return;}
    this.busy=true;b.disabled=true;status.textContent='';
    try{
      if(d.personalCopy!==undefined){await navigator.clipboard.writeText(this.root.querySelector('[data-personal-value]').value);status.textContent='已复制。';return;}
      if(d.personalGenerate!==undefined){
        if(this.exists&&!confirm('重置后旧个人密钥立即失效，继续？'))return;
        this.clear();const r=await this.api('/api/user/api-key/regenerate',{method:'POST',body:{}});
        if(this.signal.aborted)return;
        this.exists=true;this.root.querySelector('[data-personal-info]').textContent=`${r.masked_key} · ${new Date(r.created_at).toLocaleString()}`;
        this.root.querySelector('[data-personal-revoke]').disabled=false;
        b.textContent='重置个人密钥';
        const field=this.root.querySelector('[data-personal-value]');field.value=r.key;
        this.root.querySelector('[data-personal-reveal]').hidden=false;field.focus();field.select();
      }
      if(d.personalRevoke!==undefined){
        if(!confirm('撤销个人密钥后，使用它的上传程序将失效，继续？'))return;
        this.clear();await this.api('/api/user/api-key',{method:'DELETE'});await this.load();
        if(!this.signal.aborted)status.textContent='个人密钥已撤销。';
      }
    }catch(err){if(!this.signal.aborted)status.textContent=err.message;}
    finally{this.busy=false;b.disabled=d.personalRevoke!==undefined&&!this.exists;}
  }
};

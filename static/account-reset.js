(() => {
  const form=document.querySelector('#resetAccountForm'), status=document.querySelector('#resetAccountStatus'), button=document.querySelector('#resetAccountSubmit');
  let token=new URLSearchParams(location.hash.slice(1)).get('token')||'', saving=false;
  // Keep the ticket only in memory; remove it before any subsequent navigation.
  history.replaceState(null,'',location.pathname);
  if(!/^[A-Za-z0-9_-]{43}$/.test(token)){form.hidden=true;status.textContent='缺少有效重置链接。请使用管理员交给你的完整链接，或申请重新发送。';token='';}
  form.onsubmit=async event=>{
    event.preventDefault();if(saving||!token||!form.reportValidity())return;
    const password=document.querySelector('#resetAccountPassword'), repeat=document.querySelector('#resetAccountRepeat');
    if(password.value!==repeat.value){status.textContent='两次输入的密码不一致。';repeat.focus();return;}
    saving=true;button.disabled=true;status.textContent='正在保存…';
    try {
      const response=await fetch('/api/auth/admin-reset',{method:'POST',credentials:'omit',cache:'no-store',referrerPolicy:'no-referrer',headers:{'Content-Type':'application/json'},body:JSON.stringify({token,password:password.value})});
      const result=await response.json();
      if(!response.ok)throw new Error(result.error||'重置失败');
      token='';form.hidden=true;status.textContent=result.message||'新密码已保存，请重新登录。';
    }catch(error){status.textContent=`未确认重置成功：${error.message}。链接可能已过期或已使用；可先尝试新密码登录，或请管理员重新发起。`;}
    finally{password.value='';repeat.value='';saving=false;button.disabled=false;}
  };
  addEventListener('pagehide',()=>{token='';});
})();

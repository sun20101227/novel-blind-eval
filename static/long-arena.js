App.mount(({ $, api, header, sessionReady, toast }) => {
  header('/long-arena');
  const dimensions = [['causality','因果性'],['motivation','人物动机'],['foreshadowing','伏笔回收'],['timeline','时间线 / 设定']];
  const esc = value => String(value ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
  let current = null, busy = false;
  async function next() {
    if (busy) return;
    busy = true; $('#reviewNext').disabled = true;
    try {
      const item = await api('/api/long-context/next', {method:'POST', body:{}});
      current = item.done ? null : item;
      $('#reviewForm').hidden = !current;
      $('#reviewStatus').textContent = current ? '两篇的模型与策略身份保持隐藏。' : '暂时没有新章节可评。已提交的评分已保存，可稍后回来。';
      if (!current) return;
      $('#chapterTitle').textContent = item.scope === 'overall' ? '整体故事对照' : `第 ${item.chapter} 章`;
      $('#reviewSubmit').textContent = item.scope === 'overall' ? '提交整体评分' : '提交本章评分';
      const scopeLabel = item.scope === 'overall' ? '整体故事' : '本章';
      $('#reviewPair').innerHTML = ['a','b'].map(side => `<section class="review-side"><h2>故事 ${side.toUpperCase()}</h2><details open><summary>必要前文</summary><div class="review-prose">${esc(item[side].previous)}</div></details><h3>${scopeLabel}</h3><div class="review-prose">${esc(item[side].content)}</div><fieldset class="review-scores"><legend>${scopeLabel}剧情评分（0–5）</legend>${dimensions.map(([key,label])=>`<label>${label}<select name="${side}_${key}" required><option value="">请选择</option>${[0,1,2,3,4,5].map(n=>`<option value="${n}">${n}</option>`).join('')}</select></label>`).join('')}</fieldset></section>`).join('');
      $('#reviewSubmit').disabled = false;
    } catch (error) { $('#reviewStatus').textContent = error.message; }
    finally { busy = false; $('#reviewNext').disabled = false; }
  }
  $('#reviewNext').addEventListener('click', next);
  $('#reviewForm').addEventListener('submit', async event => {
    event.preventDefault();
    if (!current || busy) return;
    const form = new FormData(event.currentTarget), body = {id:current.id, a:{}, b:{}};
    for (const side of ['a','b']) for (const [key] of dimensions) {
      const raw = form.get(`${side}_${key}`), value = Number(raw);
      if (raw === null || raw === '' || !Number.isInteger(value) || value < 0 || value > 5) { toast('请完成两篇的四项评分'); return; }
      body[side][key] = value;
    }
    busy = true; $('#reviewSubmit').disabled = true;
    try {
      await api('/api/long-context/vote', {method:'POST', body});
      $('#reviewStatus').textContent = current.scope === 'overall' ? '整体评分已保存，可以继续下一组。' : '本章评分已保存，可以继续下一章。';
      current = null; $('#reviewForm').hidden = true;
    } catch (error) { toast(error.message); $('#reviewSubmit').disabled = false; }
    finally { busy = false; }
  });
  sessionReady.then(next).catch(error => { $('#reviewStatus').textContent = error.message; });
});

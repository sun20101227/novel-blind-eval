// 阅读批注：选中文字出一条小工具条（像 AI / 像人写的 / 写批注），批注留在正文里高亮，
// 右侧批注栏列出全部批注，可以随时改类型、改评语、删除。揭晓后再显示其他读者的批注。
// 页面脚本每次切页都会重新执行，这里不能有顶层 let/const。
window.Annotations = window.Annotations || (() => {
  const KINDS = [["ai", "像 AI"], ["human", "像人写的"], ["note", "批注"]];
  const NAME = Object.fromEntries(KINDS);
  const paras = t => String(t || "").split(/\n\s*\n|\n/).map(x => x.trim()).filter(Boolean);
  const esc = s => String(s ?? "").replace(/[&<>"']/g, ch => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[ch]));
  const svg = d => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">${d}</svg>`;
  const ICON = {note: '<path d="M5 5h14v10H9l-4 4z"/>', close: '<path d="M6 6l12 12M18 6 6 18"/>',
    comment: '<path d="M5 5h14v10H9l-4 4z"/><path d="M12 7.5v5M9.5 10h5"/>',
    ai: '<path d="m12 4 1.6 3.9L17.5 9.5l-3.9 1.6L12 15l-1.6-3.9L6.5 9.5l3.9-1.6Z"/><path d="M18 15.5v4M16 17.5h4"/>',
    human: '<path d="M19.5 4.5c-6 .7-10.6 4.8-12.7 11L5 20l4.5-1.8c6.2-2.1 10.3-6.7 11-12.7z"/><path d="M8.5 15.5 14 10"/>'};
  const offsetIn = (p, node, off) => { const r = document.createRange(); r.setStart(p, 0); r.setEnd(node, off); return r.toString().length; };

  // 其他读者的批注：同一段文字、同一类型合并成一张卡片
  function group(list){
    const out = new Map();
    for(const o of list || []){
      if(!o || !o.quote || !NAME[o.kind]) continue;
      const id = `${o.key}\u0000${o.kind}\u0000${o.quote}`;
      const g = out.get(id) || {key: o.key, quote: o.quote, kind: o.kind, n: 0, tags: new Set(), comments: []};
      g.n++; (o.tags || []).forEach(t => g.tags.add(t)); if(o.comment) g.comments.push(o.comment);
      out.set(id, g);
    }
    return [...out.values()].sort((a, b) => b.n - a.n);
  }

  // 只读的其他读者批注列表，揭晓弹窗里也用
  function othersHTML(list, label){
    return group(list).map(g => `<div class="ann-card ann-card-other"><div class="ann-card-head"><span class="ann-kind ann-${g.kind}">${NAME[g.kind]}</span>` +
      (label ? `<span class="ann-side">${esc(label(g.key))}</span>` : "") + (g.n > 1 ? `<span class="meta">${g.n} 位读者</span>` : "") +
      `</div><blockquote class="ann-quote-static">${esc(g.quote)}</blockquote>` +
      (g.tags.size ? `<div class="ann-tagline">${[...g.tags].map(esc).join(" · ")}</div>` : "") +
      g.comments.slice(0, 5).map(c => `<p class="ann-comment">${esc(c)}</p>`).join("") + `</div>`).join("");
  }

  function create({sources, host, slot, on, signal, toast = () => {}, tags = () => ({good: [], bad: []}), label = k => k,
                   max = 30, defaultOpen = false, wide = 1100, minContent = 0}){
    const multi = sources.length > 1, text = {};
    const wideMQ = matchMedia(`(min-width:${wide}px)`), coarse = matchMedia("(pointer:coarse)");
    let mine = [], groups = [], spansOther = [], revealed = false, locked = false;
    let active = null, editing = -1, draft = null, open = false, pending = null, undo = null, undoTimer = 0;

    const panel = document.createElement("aside"); panel.className = "ann-panel"; panel.hidden = true; panel.setAttribute("aria-label", "批注");
    const tab = document.createElement("button"); tab.type = "button"; tab.className = "ann-tab"; tab.setAttribute("aria-expanded", "false");
    const bar = document.createElement("div"); bar.className = "ann-bar"; bar.hidden = true;
    bar.setAttribute("role", "toolbar"); bar.setAttribute("aria-label", "标注选中的文字");
    // 和 Claude 的选中工具条一样：图标按钮分组，悬停或聚焦立刻出提示
    // 触屏没有悬停提示，图标旁边直接显示文字
    const tool = (k, icon, tip, label) => `<button type="button" data-k="${k}" data-tip="${tip}" aria-label="${tip}">${svg(icon)}<span class="ann-bar-label">${label}</span></button>`;
    bar.innerHTML = tool("note", ICON.comment, "写批注", "写批注") + `<span class="ann-bar-sep" aria-hidden="true"></span>` +
      tool("ai", ICON.ai, "标为像 AI", "像 AI") + tool("human", ICON.human, "标为像人写的", "像人写的");
    // 有还没随投票提交的批注时，离开页面要先确认（接入 App 现有的“未保存内容”拦截）
    const sentinel = document.createElement("input"); sentinel.type = "hidden"; sentinel.dataset.unsaved = "";
    host.append(panel, tab, bar, sentinel);
    let dirty = false;
    function syncDirty(){
      const d = mine.length > 0 && !locked; if(d === dirty) return; dirty = d;
      // App 是 app.js 顶层的 const，不挂在 window 上
      if(d) sentinel.dispatchEvent(new Event("input", {bubbles: true})); else (typeof App !== "undefined" ? App : window.App)?.saved?.(sentinel);
    }
    // 窄屏时批注按钮放进页面的状态行（slot），不悬浮在正文上挡住别的按钮
    const placeTab = () => { const inline = !!slot && !wideMQ.matches; tab.classList.toggle("ann-tab-inline", inline); if(tab.parentElement !== (inline ? slot : host)) (inline ? slot : host).append(tab); };
    placeTab();

    // 宽屏时：剩下的正文宽度够才把正文推开，不够就浮在右边，免得擂台两栏被挤成一行十几个字
    const PANEL = 340;
    const sideW = () => innerWidth > 1000 ? (document.documentElement.classList.contains("sidebar-collapsed") ? 64 : 232) : 0;
    const canPush = () => wideMQ.matches && innerWidth - sideW() - PANEL >= minContent;
    const dock = () => {
      const push = open && canPush();
      document.documentElement.classList.toggle("ann-docked", push);
      panel.classList.toggle("ann-floating", open && wideMQ.matches && !push);
    };
    signal?.addEventListener("abort", () => document.documentElement.classList.remove("ann-docked"));
    function setOpen(v){ open = v; panel.hidden = !v; tab.setAttribute("aria-expanded", String(v)); dock(); renderTab(); }
    function renderTab(){
      const n = mine.length + groups.length;
      tab.innerHTML = `${svg(ICON.note)}<span>批注</span>${n ? `<b>${n}</b>` : ""}`;
      tab.setAttribute("aria-label", `打开批注栏，共 ${n} 条`);
      tab.hidden = open && wideMQ.matches || !Object.keys(text).length;
    }

    /* ---------- 正文 ---------- */
    function locateOthers(){
      spansOther = [];
      groups.forEach((g, gi) => {
        const ps = paras(text[g.key]);
        for(let p = 0; p < ps.length; p++){
          const s = ps[p].indexOf(g.quote);
          if(s >= 0){ spansOther.push({key: g.key, p, s, e: s + g.quote.length, kind: g.kind, ref: "other:" + gi}); break; }
        }
      });
    }
    function renderText(){
      for(const src of sources){
        if(!(src.key in text)){ src.el.innerHTML = ""; continue; }
        const spans = [...mine.map((h, i) => ({...h, own: true, ref: "own:" + i})), ...spansOther].filter(h => h.key === src.key);
        src.el.innerHTML = paras(text[src.key]).map((p, pi) => {
          const hs = spans.filter(h => h.p === pi);
          const pts = [...new Set([0, p.length, ...hs.flatMap(h => [h.s, h.e])])].sort((a, b) => a - b);
          let html = "";
          for(let k = 0; k < pts.length - 1; k++){
            const a = pts[k], b = pts[k + 1], t = esc(p.slice(a, b)), cov = hs.filter(h => h.s <= a && h.e >= b);
            const pick = cov.filter(h => h.own).pop() || cov.pop();
            html += pick ? `<mark class="ann-mark ann-${pick.kind}${pick.own ? "" : " ann-other"}${active === pick.ref ? " ann-active" : ""}" data-ref="${pick.ref}">${t}</mark>` : t;
          }
          return `<p data-p="${pi}">${html}${hs.length ? `<button type="button" class="ann-count" data-para="${pi}" aria-label="这一段有 ${hs.length} 条批注">${hs.length}</button>` : ""}</p>`;
        }).join("");
      }
    }

    /* ---------- 批注栏 ---------- */
    function card(h, i){
      const ref = "own:" + i, side = multi ? `<span class="ann-side">${esc(label(h.key))}</span>` : "";
      const quote = `<button type="button" class="ann-quote" data-go="${ref}" title="在正文里找到这句">${esc(h.quote)}</button>`;
      if(i === editing){
        const set = draft.kind === "ai" ? tags().bad : draft.kind === "human" ? tags().good : [];
        return `<div class="ann-card editing" data-ref="${ref}">${side ? `<div class="ann-card-head">${side}</div>` : ""}${quote}` +
          `<div class="ann-kinds" role="group" aria-label="批注类型">${KINDS.map(([k, n]) => `<button type="button" data-kind="${k}" aria-pressed="${draft.kind === k}">${n}</button>`).join("")}</div>` +
          (set.length ? `<div class="ann-tags">${set.map(t => { const on = draft.tags.includes(t); return `<button type="button" class="chip" data-tag="${esc(t)}" aria-pressed="${on}" ${!on && draft.tags.length >= 3 ? "disabled" : ""}>${esc(t)}</button>`; }).join("")}` +
            `<span class="meta ann-tag-hint">${draft.tags.length >= 3 ? "最多选 3 个，取消一个才能换" : "标签可选，最多 3 个"}</span></div>` : "") +
          `<textarea rows="3" maxlength="500" placeholder="写下你的看法（可不填）" aria-label="评语">${esc(draft.comment)}</textarea>` +
          `<div class="ann-actions"><span class="meta">Ctrl+Enter 保存</span><span class="grow"></span><button type="button" class="ghost" data-act="cancel">取消</button><button type="button" class="solid" data-act="save">保存</button></div></div>`;
      }
      return `<div class="ann-card${active === ref ? " active" : ""}" data-ref="${ref}"><div class="ann-card-head"><span class="ann-kind ann-${h.kind}">${NAME[h.kind]}</span>${side}</div>${quote}` +
        (h.tags.length ? `<div class="ann-tagline">${h.tags.map(esc).join(" · ")}</div>` : "") +
        `<p class="ann-comment">${h.comment ? esc(h.comment) : '<span class="meta">没写评语</span>'}</p>` +
        (locked ? "" : `<div class="ann-actions"><button type="button" class="link" data-act="edit">编辑</button><button type="button" class="link" data-act="del">删除</button></div>`) + `</div>`;
    }
    function renderPanel(){
      const others = revealed ? `<h3>其他读者<span class="meta">${groups.length}</span></h3>` +
        (groups.length ? groups.map(otherCard).join("") : `<p class="meta">还没有其他读者在这里留下批注。</p>`) : "";
      panel.innerHTML = `<div class="ann-head"><h2>批注<span class="meta">${mine.length + groups.length}</span></h2>` +
        `<button type="button" class="ann-close" data-act="close" aria-label="收起批注栏">${svg(ICON.close)}</button></div><div class="ann-body">` +
        (undo ? `<div class="ann-undo" role="status"><span>已删除一条批注</span><button type="button" class="link" data-act="undo">撤销</button></div>` : "") +
        (locked ? `<p class="meta ann-note">已随投票提交，不能再修改。</p>` : "") + (revealed ? `<h3>我的<span class="meta">${mine.length}</span></h3>` : "") +
        (mine.length ? mine.map(card).join("") : `<p class="meta ann-empty">${locked ? "这一篇你没有留下批注。" : "选中正文里的一句话，会出现一条小工具条：标“像 AI”“像人写的”，或者写批注。"}</p>`) +
        others + `</div>`;
    }
    function otherCard(g, gi){
      const ref = "other:" + gi;
      return `<div class="ann-card ann-card-other${active === ref ? " active" : ""}" data-ref="${ref}"><div class="ann-card-head"><span class="ann-kind ann-${g.kind}">${NAME[g.kind]}</span>` +
        (multi ? `<span class="ann-side">${esc(label(g.key))}</span>` : "") + (g.n > 1 ? `<span class="meta">${g.n} 位读者</span>` : "") +
        `</div><button type="button" class="ann-quote" data-go="${ref}">${esc(g.quote)}</button>` +
        (g.tags.size ? `<div class="ann-tagline">${[...g.tags].map(esc).join(" · ")}</div>` : "") +
        g.comments.slice(0, 5).map(c => `<p class="ann-comment">${esc(c)}</p>`).join("") + `</div>`;
    }
    function render(){ renderText(); renderPanel(); renderTab(); syncDirty(); }
    // 批注按钮不在屏幕上（手机上滚下去了）而且批注栏收着时，用短提示告诉读者已经记上
    function notify(msg, always = false){
      const r = tab.getBoundingClientRect(), seen = !tab.hidden && r.width > 0 && r.bottom > 0 && r.top < innerHeight;
      if(always || (!open && !seen)) toast(msg);
    }

    function setActive(ref, {reveal = false, scrollText = false} = {}){
      active = ref; render();
      if(reveal && !open) setOpen(true);
      panel.querySelector(`[data-ref="${ref}"]`)?.scrollIntoView({block: "nearest"});
      if(scrollText) host.querySelector(`mark[data-ref="${ref}"]`)?.scrollIntoView({block: "center", behavior: matchMedia("(prefers-reduced-motion:reduce)").matches ? "auto" : "smooth"});
    }
    function startEdit(i){
      editing = i; draft = {...mine[i], tags: [...mine[i].tags]}; active = "own:" + i;
      if(!open) setOpen(true);
      render();
      const ta = panel.querySelector("textarea"); ta?.focus(); ta?.setSelectionRange(ta.value.length, ta.value.length);
      panel.querySelector(".ann-card.editing")?.scrollIntoView({block: "nearest"});
    }
    function save(){
      if(editing < 0) return;
      const ta = panel.querySelector("textarea"); if(ta) draft.comment = ta.value.trim();
      mine[editing] = {...draft}; editing = -1; draft = null; render();
    }
    function cancel(){ editing = -1; draft = null; render(); }

    /* ---------- 选中文字 → 小工具条 ---------- */
    function hideBar(){ bar.hidden = true; pending = null; }
    function onSelect(){
      setTimeout(() => {
        if(locked) return hideBar();
        const sel = getSelection();
        if(!sel.rangeCount || sel.isCollapsed) return hideBar();
        const rg = sel.getRangeAt(0), el = n => (n.nodeType === 1 ? n : n.parentElement);
        const pa = el(rg.startContainer)?.closest("p[data-p]"), src = pa && sources.find(s => s.el.contains(pa));
        if(!src) return hideBar();
        const pi = +pa.dataset.p, pt = paras(text[src.key])[pi] || "";
        let s = offsetIn(pa, rg.startContainer, rg.startOffset);
        const pb = el(rg.endContainer)?.closest("p[data-p]");
        let e = Math.min(pb === pa ? offsetIn(pa, rg.endContainer, rg.endOffset) : pt.length, pt.length);   // 跨段只取第一段
        while(s < e && /\s/.test(pt[s])) s++;
        while(e > s && /\s/.test(pt[e - 1])) e--;
        if(e - s < 2) return hideBar();
        pending = {key: src.key, p: pi, s, e, quote: pt.slice(s, e), cut: pb !== pa};
        // 对齐选区第一行的开头（和 Claude 一样）；手机上系统的复制菜单在选区上方，工具条放到选区下方
        const lines = [...rg.getClientRects()].filter(x => x.width > 0), first = lines[0] || rg.getBoundingClientRect(), r = rg.getBoundingClientRect();
        const shown = !bar.hidden;
        bar.hidden = false;
        const h = bar.offsetHeight, w = bar.offsetWidth;
        let top = coarse.matches ? r.bottom + 10 : first.top - h - 8;
        if(top < 8) top = r.bottom + 8;
        if(top + h > innerHeight - 8) top = Math.max(8, first.top - h - 8);
        bar.style.top = top + "px";
        bar.style.left = Math.min(Math.max(8, first.left - 4), innerWidth - w - 8) + "px";
        if(!shown){ bar.classList.remove("ann-bar-in"); void bar.offsetWidth; bar.classList.add("ann-bar-in"); }
      }, 10);
    }
    bar.addEventListener("mousedown", e => e.preventDefault());        // 点工具条不能把选区清掉
    bar.addEventListener("click", e => {
      const k = e.target.closest("[data-k]")?.dataset.k; if(!k || !pending) return;
      const {cut, ...h} = pending;
      getSelection().removeAllRanges(); hideBar();
      // 同一句已经标过：不再重复加一条，改类型或定位到原来那条
      const dup = mine.findIndex(x => x.key === h.key && x.p === h.p && x.s === h.s && x.e === h.e);
      if(dup >= 0){
        if(k === "note") return startEdit(dup);
        if(mine[dup].kind === k) notify("这句已经标过了", true);
        else { mine[dup] = {...mine[dup], kind: k, tags: []}; notify(`已改为“${NAME[k]}”`, true); }
        return setActive("own:" + dup);
      }
      if(mine.length >= max){ toast(`每篇最多 ${max} 条批注`); return; }
      mine.push({...h, kind: k, tags: [], comment: ""});
      const i = mine.length - 1;
      if(cut) toast("一次只能标一段，已记下第一段");
      if(k === "note") startEdit(i);
      else {
        active = "own:" + i; render(); tab.classList.remove("ann-pulse"); void tab.offsetWidth; tab.classList.add("ann-pulse");
        if(!cut) notify(`已标为“${NAME[k]}”，可在批注栏修改`);
      }
    });
    for(const src of sources){
      src.el.addEventListener("mouseup", onSelect);
      src.el.addEventListener("touchend", onSelect);
      src.el.addEventListener("keyup", e => { if(e.shiftKey) onSelect(); });
      src.el.addEventListener("click", e => {
        if(!getSelection().isCollapsed) return;
        const m = e.target.closest("mark[data-ref]"); if(m) return setActive(m.dataset.ref, {reveal: true});
        const c = e.target.closest(".ann-count");
        if(c){
          const p = +c.dataset.para, hit = [...mine.map((h, i) => ({...h, ref: "own:" + i})), ...spansOther].find(h => h.key === src.key && h.p === p);
          if(hit) setActive(hit.ref, {reveal: true});
        }
      });
    }
    on(document, "mousedown", e => { if(!bar.hidden && !bar.contains(e.target)) hideBar(); });
    on(document, "selectionchange", () => { if(!bar.hidden && getSelection().isCollapsed) hideBar(); });
    on(window, "scroll", () => { if(!bar.hidden) hideBar(); }, {passive: true});
    on(document, "keydown", e => {
      if(e.key !== "Escape") return;
      if(!bar.hidden){ e.preventDefault(); hideBar(); getSelection().removeAllRanges(); }
      else if(open && !document.documentElement.classList.contains("ann-docked") && !panel.contains(e.target)){ setOpen(false); tab.focus(); }
    });
    on(wideMQ, "change", () => { placeTab(); dock(); renderTab(); });
    on(window, "resize", dock, {passive: true});
    on(document, "click", e => { if(e.target.closest?.(".sidebar-toggle")) setTimeout(dock, 0); });   // 侧栏收起/展开后可用宽度变了

    tab.addEventListener("click", () => { setOpen(!open); if(open) panel.querySelector(".ann-close")?.focus(); });
    panel.addEventListener("input", e => { if(e.target.tagName === "TEXTAREA" && draft) draft.comment = e.target.value; });
    panel.addEventListener("keydown", e => {
      if(e.target.tagName !== "TEXTAREA") return;
      if(e.key === "Enter" && (e.ctrlKey || e.metaKey)){ e.preventDefault(); save(); }
      else if(e.key === "Escape"){ e.preventDefault(); e.stopPropagation(); cancel(); }
    });
    panel.addEventListener("click", e => {
      const b = e.target.closest("button"), cardEl = e.target.closest(".ann-card");
      const ref = cardEl?.dataset.ref, i = ref?.startsWith("own:") ? +ref.slice(4) : -1;
      if(b?.dataset.act === "close"){ setOpen(false); tab.focus(); return; }
      if(b?.dataset.go) return setActive(b.dataset.go, {scrollText: true});
      if(b?.dataset.act === "edit" && !locked) return startEdit(i);
      if(b?.dataset.act === "del" && !locked){
        undo = {item: mine[i], at: i}; mine.splice(i, 1); active = null; editing = -1; draft = null;
        clearTimeout(undoTimer); undoTimer = setTimeout(() => { undo = null; renderPanel(); }, 6000);
        render(); panel.querySelector('[data-act="undo"]')?.focus(); return;
      }
      if(b?.dataset.act === "undo" && undo && !locked){
        const at = Math.min(undo.at, mine.length); mine.splice(at, 0, undo.item); undo = null; clearTimeout(undoTimer);
        return setActive("own:" + at);
      }
      if(b?.dataset.act === "save") return save();
      if(b?.dataset.act === "cancel") return cancel();
      if(b?.dataset.kind && draft){ const ta = panel.querySelector("textarea"); if(ta) draft.comment = ta.value; draft.kind = b.dataset.kind; draft.tags = []; render(); return; }
      if(b?.dataset.tag && draft){
        const t = b.dataset.tag, ta = panel.querySelector("textarea"); if(ta) draft.comment = ta.value;
        if(!draft.tags.includes(t) && draft.tags.length >= 3) return;
        draft.tags = draft.tags.includes(t) ? draft.tags.filter(x => x !== t) : [...draft.tags, t]; render(); return;
      }
      if(ref && editing < 0 && !b) setActive(ref, {scrollText: true});
    });

    return {
      // 换一篇：传入 {key: 正文}
      load(contents){
        Object.keys(text).forEach(k => delete text[k]); Object.assign(text, contents);
        mine = []; groups = []; spansOther = []; revealed = false; locked = false; active = null; editing = -1; draft = null;
        undo = null; clearTimeout(undoTimer);
        hideBar(); setOpen(defaultOpen && canPush()); render();
      },
      clear(){ this.load({}); setOpen(false); },
      items(){ return mine.map(({key, quote, kind, tags, comment}) => ({key, quote, kind, tags: [...tags], comment})); },
      flush(){ if(editing >= 0) save(); hideBar(); },
      lock(){ this.flush(); locked = true; undo = null; clearTimeout(undoTimer); render(); },
      setOthers(list){ revealed = true; groups = group(list); locateOthers(); render(); },
      refresh(){ render(); },
      busy(){ return !bar.hidden || editing >= 0; },
    };
  }
  return {create, othersHTML};
})();

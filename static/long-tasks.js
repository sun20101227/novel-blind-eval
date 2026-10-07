/* Adapter for docs/NAMED_AUTOMATIC_TASKS.md; no client-side job scheduler. */
globalThis.LongTasks = (()=>{
  const root='/api/admin/long-context/tasks';
  const sources={public_library:'自动书库取材',model:'模型自动选题与开篇',manual:'手动题材与前文'};
  const statuses={waiting:'等待计划',running:'本轮执行中',paused:'已停用',budget_wait:'等待预算',needs_review:'需要人工核对',completed:'授权轮数已完成',archived:'已归档'};
  const defaults={source_mode:'model',source:'',topic:'',task:'接着前文写下一章，保持人物、因果、伏笔和时间线一致。',profile_id:'',strategy:'rolling_summary',split:'training',turns:3,context_limit:8000,output_tokens:2000,max_calls:8,max_tokens:200000,daily_calls:20,daily_tokens:500000,interval_seconds:3600,max_runs:1,schedule:null};
  const strategies=[['full','完整上下文'],['tail','保留末段'],['rolling_summary','滚动摘录摘要'],['hierarchical','分层压缩'],['character_memory','人物记忆'],['event_memory','事件记忆'],['retrieval','相关片段检索']];
  const date=value=>value?new Date(typeof value==='number'?value*1000:value).toLocaleString():'尚无';
  strategies.push(['model_summary','模型摘要（计费）'],['model_character_memory','模型人物记忆（计费）'],['model_event_memory','模型事件记忆（计费）']);
  function present(row){
    const s=row.spec||{},p=row.progress||{},schedule=s.schedule,e=row.execution;
    const active=row.status==='running'||Boolean(p.run_id&&p.completed_turns<p.turns);
    const stateLabels={queued:'排队中',running:'运行中',waiting:'等待条件',paused:'已暂停',budget_wait:'等待预算',failed:'失败待处理',completed:'已完成'};
    const phases={source:'选择来源',topic:'生成题材与开篇',chapter:`续写第 ${e?.current_chapter||1} 章`,memory:'整理本章模型记忆',storage:'确认保存模型结果与章节',completed:'正文已保存'};
    return {id:row.id,name:row.name,enabled:row.enabled,active,state:e?stateLabels[e.state]||e.state:statuses[row.status]||row.status||'尚未运行',error:e?`${e.reason}。${e.action}`:row.error,
      canRetry:e?.can_retry,requiresAcknowledgement:e?.requires_acknowledgement,
      readHref:p.completed_turns>0?'/long-context?task='+encodeURIComponent(row.id)+'#task-content':null,
      facts:[['来源',sources[s.source_mode]||s.source_mode],['模型',row.model_label||s.model_snapshot?.model||s.profile_id||'任务创建时冻结的默认生成模型'],
        ['当前阶段',e?(phases[e.phase]||e.phase)+(e.model_wait_includes_response?' · 等待模型名额或回复':''):'旧服务端尚未提供阶段，请更新服务端'],
        ['诊断代码',row.error_code||e?.reason_code||'无'],
        ['计划',schedule?`${schedule.start}–${schedule.end} · UTC${schedule.utc_offset>=0?'+':''}${schedule.utc_offset/60} · 周 ${(schedule.weekdays||[]).map(x=>['一','二','三','四','五','六','日'][x]).join('、')}`:`间隔 ${s.interval_seconds} 秒`],
        ['进度',`已启动 ${p.runs||0}/${s.max_runs} 轮 · 本轮 ${p.completed_turns||0}/${p.turns||s.turns} 章`],
        ['预算',`每轮 ${s.max_calls} 次 / ${s.max_tokens} token；每日 ${s.daily_calls} 次 / ${s.daily_tokens} token`],
        ['累计消耗',`${p.calls||0} 次调用 · 预留 ${p.reserved_tokens||0} token`],
        ['下次检查',row.status==='completed'?'授权轮数已完成':row.enabled?(row.next_due?date(row.next_due):'下次调度检查'):'停用'],['最近成功',row.last_success_at===undefined?'服务端尚未提供记录':date(row.last_success_at)]]};
  }
  function fields(row,profiles){
    const s={...defaults,...row?.spec},window=s.schedule;
    const modelOptions=[['','创建时冻结当前默认生成模型'],...profiles.filter(p=>p.available).map(p=>[p.id,p.name||p.id])];
    if(s.profile_id&&!modelOptions.some(x=>x[0]===s.profile_id))modelOptions.push([s.profile_id,'已绑定模型 '+s.profile_id]);
    const values={...s,name:row?.name||'新的长篇自动任务',schedule_type:window?'window':'interval',start:window?.start||'22:00',end:window?.end||'06:00',utc_offset:(window?.utc_offset??480)/60,weekdays:(window?.weekdays||[0,1,2,3,4,5,6]).join(',')};
    const definitions=[
      {key:'name',label:'任务名称',required:true,maxLength:80},
      {key:'source_mode',label:'题材与前文来源',type:'select',options:Object.entries(sources),help:'书库模式需要合格的共享小说片段；没有来源会明确停止，不会自动改为模型选题。'},
      {key:'topic',label:'选题方向（可留空）',maxLength:1000,help:'模型模式可留空，由模型选择题材并生成开篇；另计一次调用。'},
      {key:'source',label:'手动前文',type:'textarea',required:true,maxLength:20000},
      {key:'task',label:'续写要求',type:'textarea',required:true,maxLength:2000},
      {key:'profile_id',label:'生成模型',type:'select',options:modelOptions},
      {key:'strategy',label:'上下文策略',type:'select',options:strategies},
      {key:'split',label:'用途',type:'select',options:[['training','开发研究（可用于反馈改进）'],['evaluation','留出评测（不得用于调优）']]},
      {key:'turns',label:'每轮章节数',type:'number',min:1,max:8,required:true},
      {key:'max_runs',label:'授权总轮数',type:'number',min:1,required:true,help:'达到上限即停止；这不是无限自动生成。'},
      {key:'output_tokens',label:'每章输出 token 上限',type:'number',min:100,max:8000,required:true},
      {key:'context_limit',label:'上下文字符上限',type:'number',min:200,max:60000,required:true,help:'完整上下文最多 60000 字；其余策略最多 8000 字。'},
      {key:'max_calls',label:'每轮调用上限（含选题）',type:'number',min:1,max:32,required:true,help:'普通续写至少每章一次；模型选题另加一次，模型记忆和双臂对照还需额外调用。'},
      {key:'max_tokens',label:'每轮 token 上限',type:'number',min:100,max:2000000,required:true},
      {key:'daily_calls',label:'本任务每日调用上限',type:'number',min:1,max:10000,required:true},
      {key:'daily_tokens',label:'本任务每日 token 上限',type:'number',min:1000,max:10000000,required:true},
      {key:'interval_seconds',label:'两轮间隔（秒）',type:'number',min:1,max:604800,required:true},
      {key:'schedule_type',label:'运行时段',type:'select',options:[['interval','按间隔运行'],['window','仅在指定时间窗口运行']]},
      {key:'start',label:'窗口开始',type:'time',required:true},
      {key:'end',label:'窗口结束（可跨午夜）',type:'time',required:true},
      {key:'utc_offset',label:'UTC 时差（小时）',type:'number',min:-12,max:14,step:0.25,required:true},
      {key:'weekdays',label:'每周执行日',help:'0–6 对应周一至周日，逗号分隔。',required:true}
    ];
    Object.assign(values,{review_enabled:s.review_policy?.enabled?'yes':'no',review_strategy:s.review_policy?.strategy||'full',review_scope:s.review_policy?.scope||'both',minimum_readers:s.review_policy?.minimum_readers||3,max_pending:s.review_policy?.max_pending||2,memory_profile_id:s.memory_profile_id||'',memory_output_tokens:s.memory_output_tokens||1000});
    definitions.push({key:'memory_profile_id',label:'模型记忆使用的模型',type:'select',options:modelOptions},
      {key:'memory_output_tokens',label:'每次记忆输出 token 上限',type:'number',min:100,max:4000,required:true},
      {key:'review_enabled',label:'自动生成对照并送评',type:'select',options:[['no','关闭，只生成当前策略'],['yes','启用，另生成一条对照并匿名送评']]},
      {key:'review_strategy',label:'对照上下文策略',type:'select',options:strategies},
      {key:'review_scope',label:'真人评测范围',type:'select',options:[['both','逐章及整体'],['chapter','逐章'],['overall','整体']]},
      {key:'minimum_readers',label:'独立读者门槛',type:'number',min:1,max:100,required:true},
      {key:'max_pending',label:'本计划最多待评对照组',type:'number',min:1,max:8,required:true,help:'达到上限后停止新对照；完成评测并关闭旧对照后可恢复。预算包含两条故事线、记忆提炼和选题。'});
    return definitions.map(f=>({...f,value:values[f.key]}));
  }
  function payload(values,row,enabled){
    const s=Object.fromEntries(Object.entries(defaults).map(([key,value])=>[key,row?.spec?.[key]??value]));
    for(const key of Object.keys(defaults))if(key in values)s[key]=values[key];
    s.source=s.source_mode==='manual'?s.source:'';
    s.topic=s.source_mode==='model'?s.topic:'';
    s.memory_profile_id=values.memory_profile_id||null;
    s.memory_output_tokens=Number(values.memory_output_tokens||1000);
    s.review_policy=values.review_enabled==='yes'?{enabled:true,strategy:values.review_strategy,scope:values.review_scope,minimum_readers:Number(values.minimum_readers),max_pending:Number(values.max_pending)}:null;
    if(s.review_policy?.strategy===s.strategy)throw new Error('对照策略须与当前策略不同');
    s.schedule=values.schedule_type==='window'?{start:values.start,end:values.end,utc_offset:Math.round(Number(values.utc_offset)*60),weekdays:String(values.weekdays).split(/[,，\s]+/).filter(Boolean).map(Number)}:null;
    if(s.schedule&&(!s.schedule.weekdays.length||s.schedule.weekdays.some(x=>!Number.isInteger(x)||x<0||x>6)))throw new Error('每周执行日须使用 0–6，逗号分隔。');
    return {name:values.name.trim(),enabled,spec:s};
  }
  function setup(ctx){
    const host=ctx.$('[data-long-tasks]');if(!host)return;
    let key='',keyBody='',limits=null;
    const adapter={selector:'[data-long-tasks]',title:'长篇自动任务',description:'每个具名任务独立设置来源、模型、计划与预算。服务器持续运行，达到授权轮数或预算后停止。',
      notice:'保存为停用不会启动模型。启用后可能立即调用付费模型，按 UTC 换日。选择自动送评将生成同源对照，预算包含两条故事线及记忆提炼；无可用来源时等待处理。真人新票与诊断指标分开，结果不会自动成为正式写法。',
      enableWarning:'启用后服务器可能立即调用收费模型，并按计划运行至轮数或预算上限。确认已核对来源、模型和预算？',present,
      async load(api){const r=await api(root);limits=r.limits;return r.tasks;},
      async fields(row,api){key='';keyBody='';const r=await api('/api/admin/model-groups');return fields(row,r.profiles||[]);},
      fieldState(form){const mode=form.elements.namedItem('source_mode').value,window=form.elements.namedItem('schedule_type').value==='window';
        for(const [name,show] of Object.entries({source:mode==='manual',topic:mode==='model',start:window,end:window,utc_offset:window,weekdays:window})){
          const el=form.elements.namedItem(name);el.disabled=!show;el.closest('label').hidden=!show;
        }
      },
      async save(api,row,values,enabled){const body=payload(values,row,enabled);
        if(row)return api(root+'/'+encodeURIComponent(row.id),{method:'PUT',body});
        const signature=JSON.stringify(body);if(signature!==keyBody){key=crypto.randomUUID();keyBody=signature;}
        return api(root,{method:'POST',body:{...body,request_key:key}});
      },
      toggle:(api,row,enabled)=>api(root+'/'+encodeURIComponent(row.id),{method:'PUT',body:{enabled}}),
      retry:(api,row,acknowledge)=>api(root+'/'+encodeURIComponent(row.id)+'/retry',{method:'POST',body:{acknowledge_uncertain:Boolean(acknowledge)}})
    };
    const originalPresent=adapter.present;
    adapter.present=row=>{const item=originalPresent(row);if(limits)item.facts.push(['共享每日上限',`${limits.daily_calls??'—'} 次 / ${limits.daily_tokens??'—'} token（UTC）`]);return item;};
    return AutomaticTasks.mount(ctx,adapter);
  }
  return {setup,present,fields,payload};
})();

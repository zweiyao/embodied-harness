import {formatRunMetrics,formatRunTimes} from './run-metrics.js?v=experiment-metrics-20261103';
import {el,renderTools,environmentName} from './tool-picker.js?v=all-tools-20261030';
import {groupRuns} from './run-folders.js?v=run-folders-20261116';
const $=id=>document.getElementById(id);
const request=async url=>{const r=await fetch(url);if(!r.ok)throw Error(`请求失败 ${r.status}`);return r.json();};
const link=(title,url)=>{const a=el('a',title);a.href=url;return a;};
const jsonSection=(title,value)=>{const d=el('details');d.append(el('summary',title),el('pre',value==null?'未记录':JSON.stringify(value,null,2)));return d;};
const asset=(id,path)=>`/api/runs/${id}/artifact/${path.split('/').map(encodeURIComponent).join('/')}`;
const replayLink=id=>link('逐轮回放 →',asset(id,'replay.html'));
function eventView(record){const d=el('details');const p=record.payload||record;d.append(el('summary',`${record.time||''} ${record.kind||p.type||'记录'} ${p.name||p.tool||''}`),el('pre',JSON.stringify(p,null,2)));return d;}
function deleteButton(run){
  const button=el('button','永久删除','delete-run');button.type='button';
  button.onclick=async()=>{
    if(!window.confirm(`永久删除这条实验记录？\n\n记录 ID：${run.id}\n远程目录：${run.path}\n\n将彻底删除该目录内的配置、日志、观测和录像，无法撤销。`))return;
    button.disabled=true;
    try{
      const response=await fetch(`/api/runs/${encodeURIComponent(run.id)}`,{method:'DELETE',headers:{'Content-Type':'application/json'},body:JSON.stringify({confirm_run_id:run.id})});
      const result=await response.json();if(!response.ok)throw Error(result.error||`删除失败 ${response.status}`);
      if(new URLSearchParams(location.search).has('id')){location.assign('/runs');return;}
      $('status').classList.remove('error');await load();
    }catch(error){$('status').textContent=error.message;$('status').classList.add('error');button.disabled=false;}
  };
  return button;
}
async function showRun(id){
  const run=await request(`/api/runs/${id}`),root=$('content');root.replaceChildren();
  const h=el('section');h.append(el('h2',`${run.config.model} · ${id}`));
  h.append(link('← 返回实验文件夹','/runs'),deleteButton(run));
  if(run.has_replay)h.append(replayLink(run.id));
  h.append(el('p',`任务指令（instruct）：${run.instruction||'未记录'}`,'task-instruction'));
  const outcome=run.outcome;h.append(el('p',`官方成功：${outcome.environment_success==null?'未记录':outcome.environment_success?'是':'否'} · ${outcome.status||'旧记录 / 未记录结束状态'} · 放置稳定性：${outcome.stable_placement||'未独立验证'}`));
  h.append(el('p',formatRunTimes(run),'note'),el('p',formatRunMetrics(outcome),'statline'),el('p','交互轮次按记录的模型响应次数统计，不等于工具调用次数。缺失用量不计作零；异常结束时可能只包含已返回的用量。','note'));
  if(outcome.error)h.append(el('pre',outcome.error));
  h.append(el('p',`远程目录：${run.path}`,'evidence-line'));
  const copy=el('button',run.config.task?.tools?'复制配置到下一次实验':'旧记录未保存工具名单，请从开始页配置');copy.disabled=!run.config.task?.tools;copy.onclick=()=>{sessionStorage.setItem('rpent.copyRun',JSON.stringify({...run.config,...run.config.task}));location.assign('/');};h.append(copy, jsonSection('本轮实际配置与工具版本',run.manifest.tools?run.manifest:run.config),jsonSection('结束状态与用量',run.outcome));root.append(h);
  const videos=run.files.filter(path=>path.endsWith('.mp4')&&!path.includes('.mp4/'));
  if(videos.length){for(const path of videos){const figure=el('figure'),video=el('video');video.controls=true;video.preload='metadata';video.src=asset(id,path);figure.append(video,el('figcaption',path));root.append(figure);}}
  else{root.append(el('p','未记录动作录像；无动作的实验请查看初始观测。','note'));}
  if(run.files.includes('states.json')){
    const states=await request(asset(id,'states.json')),section=el('section');section.append(el('h2','动作与观测'));
    const buttons=el('div',null,'step-list'),body=el('div');section.append(buttons,body);root.append(section);
    const select=step=>{body.replaceChildren();const n=step.step_idx;body.append(el('h3',`第 ${n} 步 · ${step.command?.action||'初始状态'}`),jsonSection('参数、结果和状态',step));
      const images=el('div',null,'images');for(const path of run.files.filter(p=>/\.png\/\d+\.png$/.test(p)&&Number(p.split('/').at(-1).split('.')[0])===n)){const figure=el('figure'),img=el('img');img.src=asset(id,path);img.alt=`第 ${n} 步 ${path.split('/').at(-2)}`;img.loading='lazy';figure.append(img,el('figcaption',img.alt));images.append(figure);}body.append(images);
      const clip=run.files.find(p=>p.includes('.mp4/')&&Number(p.split('/').at(-1).split('.')[0])===n);if(clip){const v=el('video');v.controls=true;v.preload='metadata';v.src=asset(id,clip);body.append(v);}
    };
    for(const step of states.steps||[]){const b=el('button',`${step.step_idx} ${step.command?.action||'初始'}`,'quiet');b.onclick=()=>select(step);buttons.append(b);}if(states.steps?.length)select(states.steps.at(-1));
  }
  const logs=el('section');logs.append(el('h2','模型与工具过程'));root.append(logs);
  if(run.files.includes('events.jsonl')){
    const response=await fetch(asset(id,'events.jsonl')),text=await response.text(),events=[];for(const line of text.split('\n')){try{if(line)events.push(JSON.parse(line));}catch{}}
    const counts={};for(const e of events)if(e.kind==='tool_request')counts[e.payload.name]=(counts[e.payload.name]||0)+1;logs.append(jsonSection('实际工具调用次数',counts));
    const mode=el('select');for(const [v,t] of [['tools','工具调用与完整返回'],['model','模型请求和响应'],['all','全部事件']])mode.append(new Option(t,v));const rows=el('div');
    const render=()=>{rows.replaceChildren();for(const e of events.filter(e=>mode.value==='all'||(mode.value==='tools'?e.kind.startsWith('tool_'):e.kind.startsWith('model_')||e.kind.startsWith('sdk_'))))rows.append(eventView(e));};mode.onchange=render;logs.append(mode,rows);render();
  }else{logs.append(el('p','旧实验没有增量事件日志，可查看原生 transcript。'));}
  const files=el('details');files.append(el('summary',`全部留档文件 · ${run.files.length}`));for(const name of run.files){const p=el('p');p.append(link(name,asset(id,name)));files.append(p);}root.append(files);
}
function runCard(run){
  const success=run.outcome?.environment_success;
  const result=success===true?['任务成功','success']:success===false?['任务失败','failure']:['成功状态未记录','unknown'];
  const card=el('article',null,'run-card'),left=el('div');left.append(el('h3',run.config.model||'模型未记录'),el('p',`任务指令（instruct）：${run.instruction||'未记录'}`,'task-instruction'),el('p',result[0],`run-result ${result[1]}`),el('p',`${new Date(run.updated*1000).toLocaleString()} · ${run.outcome.status||'旧记录 / 状态未记录'}`,'note'));
  left.append(el('p',formatRunMetrics(run.outcome),'statline'));const actions=el('div',null,'run-actions');actions.append(link('查看过程 →',`/runs?id=${run.id}`));if(run.has_replay)actions.append(replayLink(run.id));actions.append(deleteButton(run));card.append(left,actions);return card;
}
function showFolders(runs,setup){
  const root=$('content');root.replaceChildren();
  const environments=groupRuns(runs,setup.profiles,setup.robot);
  if(!runs.length)root.append(el('p','暂无实验记录。','note'));
  for(const environment of environments){
    const folder=el('details',null,'run-folder'),body=el('div',null,'folder-body');
    const count=environment.tasks.reduce((total,task)=>total+task.runs.length,0);
    folder.open=environments.length===1;
    folder.append(el('summary',`${environment.label} · ${environment.tasks.length} 个任务 · ${count} 条记录`),body);
    for(const task of environment.tasks){
      const child=el('details',null,'run-folder');child.append(el('summary',`${task.label} · ${task.runs.length} 条记录`));
      let loaded=false;
      child.addEventListener('toggle',()=>{if(child.open&&!loaded){child.append(...task.runs.map(runCard));loaded=true;}});
      body.append(child);
    }
    root.append(folder);
  }
  $('status').textContent=`${runs.length} 次实验 · ${environments.length} 个环境 · 任务内按时间倒序`;
}
async function load(){
  if(location.pathname==='/tools'){
    const {tools,selectable=true,scope,robot}=await request('/api/tools');
    $('title').textContent='工具库 · 全部组件';
    $('intro').textContent=`${robot ? `当前环境：${environmentName(robot)}。` : ''}${scope ? `${scope} ` : ''}按来源和已接入环境查看控制、感知与辅助工具。每次实验在开始页勾选本环境可用工具；其他环境的工具保留简介、源码和不可选原因。新版本不会自动启用。`;
    $('runsNav').hidden=!selectable;
    renderTools($('content'),tools,[],false);$('status').textContent=`${tools.length} 个工具版本 · 目录只读查看${selectable?'，前往开始页选择本轮工具':'，当前服务未启用工具选择'}`;
  }else{
    $('title').textContent='实验记录';$('intro').textContent='按环境和任务展开文件夹，查看每轮实际配置、动作、观测和模型过程。成功标志与实际放置证据分开记录。';
    const id=new URLSearchParams(location.search).get('id');if(id){await showRun(id);$('status').textContent='历史实验 · 记录详情';return;}
    const historyUrl=document.querySelector('meta[name="rpent-run-history"]')?.content;
    if(historyUrl){location.replace(historyUrl);return;}
    const [{runs},setup]=await Promise.all([request('/api/runs'),request('/api/setup')]);showFolders(runs,setup);
  }
}
load().catch(e=>{$('status').textContent=e.message;$('status').classList.add('error');});

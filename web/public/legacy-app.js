const LOCAL_API_URL='http://localhost:11434';    // 本机 Ollama
const CLOUD_PROXY_URL='http://127.0.0.1:11435';  // 本机云端兼容代理（带 Key、转协议、限流回落）
let API=CLOUD_PROXY_URL;
// 本地模型清单只此一份，MODELS 永远是它的副本。
// （以前是先写 MODELS 再 slice 出 LOCAL_MODELS，一旦某次加载时 MODELS 已被
//   换成云端那一项，快照就跟着被污染，退不回本地时下拉一直是"云端"。）
// ctx = 该模型推荐的上下文窗口上限（tokens），用于拨杆档位收敛和面板分母。
const LOCAL_PRESET=[{id:'qwen4-quality',short:'⚡ 质量档',full:'Qwen4-35B-A3B 质量档（NVFP4 · 32K · 支持看图）',ctx:32768},{id:'qwen4-speed',short:'⚡ 速度档',full:'Qwen4-35B-A3B 速度档（STQ 2.75bpw · 128K · 纯文本）',ctx:131072},{id:'qwen4-uncensored',short:'⚡ 无审查档',full:'Qwen4-35B-A3B 无审查档（32K · 支持看图）',ctx:32768}];
const MODELS=LOCAL_PRESET.slice();
let MODEL='qwen4-quality',displayMode='balanced',replyLang='zh-CN';
let cloudOn=false;                  // 配置里的 enabled：开关拨没拨过去（mode=cloud 时为 true）
let cloudMode='cloud';              // 主模型模式：cloud=云端 API | local=本机 Basalt 8090
let cloudEnabled=false;             // 数据会不会离开本机（只看 base_url，本机服务也算 false）
let cloudManaged=false;             // 模型清单是否由配置说了算（enabled/llamacpp 都算，别去探测覆盖）
let cloudScope=null;                // 最近一次算出的 scope（host/srcLabel），给模型目录页直接用
let msgs=[],busy=false,abortCtrl=null,chats=[],currentId=null,webSearchOn=false,searchEngine='duckduckgo',pendingFiles=[],kbOn=false,chatsLoaded=false,wbOn=false,wbStop=false;
// ===== 项目（豆包式对话分组，第 141 块）=====
// projects 单独存在 projects.json；对话项上用 projId 指回项目。pendingProjId 是「点了项目里的＋」
// 到「真正落盘建会话」之间的一次性约定，saveCurrentChat 用完即清。
let projects=[],projOpen={},pendingProjId=null;
// 三档入口（对齐豆包）：main=主对话（全记忆）/ clean=新对话（只带称呼+偏好）/ 空=普通会话
let pendingMode='';
// ===== 上下文用量统计 =====
// 每轮真实数据来自 Ollama 响应末帧的 prompt_eval_count；分项按各部分文本的中英文加权字符数分摊。
// parts: {system(系统提示词), tools(工具及子智能体), chat(对话消息), skills(技能/表情包), mcp(连接器及MCP)}
let CTX_LIMIT=8192;                         // 当前上下文窗口大小，可由下方拨杆调节；与 llm_params.NUM_CTX 同步
const CTX_STEPS=[2048,4096,8192,16384,32768,65536];  // 拨杆档位
let CTX={total:0,output:0,cached:0,ms:0,parts:{system:0,tools:0,chat:0,skills:0,mcp:0},sysText:'',chatText:'',toolText:'',skillText:'',at:0,model:''};
const HIST_TURNS=16;  // 送进模型的最近消息条数，防止长对话越聊越慢
const HIST_AI=2;      // 其中最多带几条"我自己的回复"，见 buildHistMsgs 里的说明
function buildHistMsgs(){                   // 送进模型的历史：每条前面带上它真实发生的时间
  // 逻辑已搬到 src/modules/history.ts；这里只留回退实现（window.__DFY_LEGACY_HIST=true 可强制走老路）
  const _H=window.__dfyHist;
  if(_H&&typeof _H.build==='function'&&!window.__DFY_LEGACY_HIST)return _H.build(msgs);
  let list=msgs.filter(m=>m.role==='user'||m.content||(m.tool_calls&&m.tool_calls.length)).slice(-HIST_TURNS);
  // 打断"复读循环"：同一段回答反复出现时只留最新的那条。
  // 否则模型看到自己说过三遍同样的话，会认命一样再说第四遍，越说越死。
  const ded=[];
  for(const m of list){
    if(m.role==='assistant'&&m.content){
      const i=ded.findIndex(x=>x.role==='assistant'&&_simJs(x.content,m.content)>0.72);
      if(i>=0)ded.splice(i,1);
    }
    ded.push(m);
  }
  // 只保留最近 2 条"我自己的回复"：模型最大的模仿对象就是自己。
  // 实测 16 条全带时，三个完全不同的问题得到同一段"现在14:14…你加班到十点…"；
  // 只留 2 条后，复读和"反复提旧事"都大幅减少，而用户说的话仍然完整保留。
  const aiAt=[];
  ded.forEach((m,i)=>{if(m.role==='assistant'&&m.content)aiAt.push(i)});
  const dropAi=new Set(aiAt.length>HIST_AI?aiAt.slice(0,aiAt.length-HIST_AI):[]);
  return ded.filter((m,i)=>!dropAi.has(i)).map(m=>{
    // 工具会话必须原样透传：tool 消息要带 tool_call_id，assistant 的 tool_calls 也不能被
    // 加时间前缀或去空 —— 一改协议就对不上了，模型会报"找不到对应的调用"。
    if(m.role==='tool')return {role:'tool',tool_name:m.tool_name,tool_call_id:m.tool_call_id,content:String(m.content||'')};
    if(m.role==='assistant'&&m.tool_calls&&m.tool_calls.length)return {role:'assistant',content:'',tool_calls:m.tool_calls};
    const t=m.ts?timeTag(m.ts):'';
    let c;
    if(m.role==='assistant'){
      c=_scrubTime(m.content||'');
    }else{
      c=(m.content||'');
      // 用户发的表情包：图本身模型看不见，得用一句话告诉它发了什么
      if(m.sticker)c=(c?c+'\n':'')+'（发了表情包「'+(m.stickerName||'表情')+'」）';
    }
    return{role:m.role,content:(t?'['+t+'] ':'')+c};
  }).filter(m=>m.content||m.tool_calls||m.role==='tool');
}
const LANG_PROMPT={'zh-CN':'请始终使用简体中文回答。','zh-TW':'請始終使用繁體中文回答。','en':'Please always respond in English.','ja':'常に日本語で回答してください。'};
function refreshModelSel(){
  const sel=document.getElementById('modelSel');
  if(sel)sel.title=MODELS.some(m=>m.cloud)?'选择云端模型':'选择本地模型';
  sel.innerHTML='';
  window.__dfyModel.options(MODELS,MODEL,displayMode).forEach(function(o){
    const el=document.createElement('option');el.value=o.id;el.textContent=o.text;
    if(o.selected)el.selected=true;sel.appendChild(el)});
  sel.value=MODEL;syncModelMeta();return;
}
// 下拉里的模型以前是写死的四五个：自己新装的（比如蒸馏版）永远看不到，
// 选到早就删掉的旧项又会直接 HTTP 404。
//
// 2026-12-08 起不再"按名字猜"：真去问端点。
//   GET /api/tags   → 到底装了哪些（云端模式下代理会把渠道清单翻成同名结构）
//   POST /api/show  → 每个模型的能力（capabilities: vision / thinking / tools）
//                     和真实窗口（model_info 里的 *.context_length）
//   GET /api/ps     → 现在谁在显存里、占了多少
// 三条合起来才叫"自动检测"：装了什么、能干什么、多大窗口、有没有在场。
var _MODEL_SCAN = {at: 0, rows: [], err: ''};
function _fmtGB(n){
  n=Number(n||0);if(!n)return '';
  return n>=1073741824?(n/1073741824).toFixed(1)+'G':Math.round(n/1048576)+'M';
}
function _ctxFromShow(show){
  var mi=(show&&(show.model_info||show.modelinfo))||{};
  for(var k in mi){ if(/context_length$/i.test(k)&&typeof mi[k]==='number'&&mi[k]>0)return mi[k]; }
  var c=(show&&show.context);if(typeof c==='number'&&c>0)return c;
  return 0;
}
function _capsFromShow(show,id){
  var caps=(show&&show.capabilities)||[];
  var vision=caps.indexOf('vision')>=0||!!(show&&show.vision);
  var thinking=caps.indexOf('thinking')>=0||!!(show&&show.thinking);
  var tools=caps.indexOf('tools')>=0;
  var mi=(show&&(show.model_info||show.modelinfo))||{};
  var low=String(id||'').toLowerCase();
  // 老版本 Ollama 不返回 capabilities 数组，只能从模型结构兜底：
  // 有视觉塔（clip/vision projector）就一定看得懂图；架构是 qwen3/r1 这类必然带 think。
  if(!caps.length){
    vision=vision||!!(mi['clip.has_vision_encoder']||mi['vision.projector']||/vl|vision|llava|minicpm-v/i.test(low));
    thinking=thinking||/(^|:)(qwen3|deepseek-r1|qwq|magistral|phi4-reasoning)/.test(low);
  }
  return {vision:vision,thinking:thinking,tools:tools};
}
async function _showOf(id){
  try{
    var r=await fetch(API+'/api/show',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({model:id})});
    if(!r.ok)return null;return await r.json();
  }catch(e){return null}
}
async function _psMap(){
  try{
    var r=await fetch(API+'/api/ps');if(!r.ok)return {};
    var j=await r.json(),mp={};
    (j.models||[]).forEach(function(m){if(m&&m.name)mp[m.name]=m});
    return mp;
  }catch(e){return{}}
}
async function detectModels(){
  const rows=await window.__dfyModel.detect({api:API,cloud:cloudManaged,fetch:window.fetch.bind(window)});
  _MODEL_SCAN=window.__dfyModel.scan;
  return rows;
}
// 把检测结果落到下拉清单上（云端模式走渠道清单，不掺本地 Ollama）
async function syncInstalledModels(){
  return window.__dfyModel.syncInstalled({api:API,cloud:cloudManaged,models:MODELS,preset:LOCAL_PRESET,
    getModel:function(){return MODEL},setModel:function(v){MODEL=v},
    refresh:refreshModelSel,syncCtx:syncCtxRangeUI,syncMeta:syncModelMeta});
}
// 给自动补进来的模型起个短名，别让下拉里全是一长串 tag
function _shortOf(n){
  return window.__dfyModel.shortOf(n);
}
// 头部下拉旁边那枚小徽标：窗口 · 量化 · 显存 · 能力，点一下进模型目录
function syncModelMeta(){
  const el=document.getElementById('modelMeta');if(!el)return;
  const r=window.__dfyModel.meta(MODELS,MODEL,{ctxLabel:_ctxLabel});
  if(!r.hit){el.textContent='';return}
  el.textContent=r.text;el.title=r.title;
  el.onclick=function(){try{openPluginHub();hubShow('models')}catch(e){}};return;
}
// 大模型（MoE 几十 GB）驻留时会把内存吃到见底：实测 35B 占 16GB 内存，
// 导致切回灵动后每次加载都慢到选图调用超时（表现就是"突然不发表情包了"）。
// 所以大模型只保活 15 分钟，并且切走时立刻卸载。
function _heavyModel(id){
  return window.__dfyModel.heavyModel(id);
}
function _keepAliveFor(id){
  return window.__dfyModel.keepAliveFor(id);
}
async function unloadModel(id){
  if(!id)return;
  const M=window.__dfyModel;
  const body=(M&&!M.legacyOn())?M.unloadBody(id)
    :{model:id,messages:[{role:'user',content:'.'}],stream:false,keep_alive:'0s',options:{num_predict:1}};
  try{await fetch(API+'/api/chat',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify(body)});}catch(e){}
}
async function changeModel(){
  const sel=document.getElementById('modelSel');
  return window.__dfyModel.change({prev:MODEL,next:sel?sel.value:MODEL,cloud:!!cloudManaged,
    setModel:function(v){MODEL=v},
    unload:unloadModel,preload:preloadModel,probe:probeModelCaps,paint:paintDeepThink,
    save:function(v){return window.pywebview.api.save_setting('model',v)},
    initCtx:initCtxLimit});
}
async function preloadModel(){
  const bar=document.getElementById('mlbar');const txt=document.getElementById('mlbarText');
  const M=window.__dfyModel, useM=!!(M&&!M.legacyOn());
  bar.classList.add('show');txt.classList.add('show');bar.style.width='15%';
  const m=MODELS.find(x=>x.id===MODEL);
  txt.textContent=M.preloadLabel(m?m.short:MODEL);
  let w=15;const anim=setInterval(()=>{
    if(useM){const nw=M.nextWidth(w);if(nw===null){clearInterval(anim)}else{w=nw;bar.style.width=w+'%'}}
    else if(w<80){w+=2;bar.style.width=w+'%'}
    else{clearInterval(anim)}
  },300);
  // num_ctx 必须和正式对话一致，否则 ollama 会按默认上下文加载一次、真正聊天时再重载一遍
  const pbody=useM?M.preloadBody(MODEL,CTX_LIMIT,_keepAliveFor(MODEL))
    :{model:MODEL,messages:[{role:'user',content:'.'}],stream:false,keep_alive:_keepAliveFor(MODEL),options:{num_predict:1,num_ctx:CTX_LIMIT}};
  try{await fetch(API+'/api/chat',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(pbody)})}catch(e){}
  const check=setInterval(async()=>{
    try{
      const ps=await fetch(API+'/api/ps');const pd=await ps.json();
      const loaded=useM?M.loadedIn(pd,MODEL):(pd.models||[]).some(x=>x.name===MODEL);
      if(loaded){clearInterval(check);clearInterval(anim);bar.style.width='100%';txt.textContent='加载完成 ✓';
        setTimeout(()=>{bar.classList.remove('show');txt.classList.remove('show');bar.style.width='0'},600)}
    }catch(e){}
  },500);
  setTimeout(()=>{clearInterval(check);clearInterval(anim);bar.classList.remove('show');txt.classList.remove('show');bar.style.width='0'},30000);
}
function setMode(m){displayMode=m;refreshModelSel();document.querySelectorAll('#modeGroup .opt').forEach(b=>b.classList.toggle('active',b.dataset.mode===m))}
function setLang(l){replyLang=l;document.querySelectorAll('#langGroup .opt').forEach(b=>b.classList.toggle('active',b.dataset.lang===l))}
// 采样温度：后端 sampling.json 是唯一事实源，这里只是缓存给提示词模块用
// （window.__dfyTemp 由 prompt.ts 读，避免每轮对话多一次 IPC）
const SAMP_DEFAULT={chat:0.85,realtime:0.55,create:0.95,work:0.35,top_p:0.9};
window.__dfyTemp={chat:SAMP_DEFAULT.chat,realtime:SAMP_DEFAULT.realtime,create:SAMP_DEFAULT.create};
function applySampCfg(cfg){
  if(!cfg)return;
  window.__dfyTemp={chat:+cfg.chat,realtime:+cfg.realtime,create:+cfg.create};
  [['sampChat','chat'],['sampRealtime','realtime'],['sampCreate','create'],['sampWork','work'],['sampTopP','top_p']].forEach(function(p){
    const e=document.getElementById(p[0]);
    if(e&&cfg[p[1]]!==undefined&&cfg[p[1]]!==null)e.value=cfg[p[1]];
  });
}
async function loadSampling(){
  try{
    const r=await window.pywebview.api.sampling_get();
    if(r&&r.ok)applySampCfg(r.cfg);
  }catch(e){}
}
async function saveSampling(){
  const g=function(id){const e=document.getElementById(id);if(!e)return undefined;const v=parseFloat(e.value);return isNaN(v)?undefined:v;};
  const d={chat:g('sampChat'),realtime:g('sampRealtime'),create:g('sampCreate'),work:g('sampWork'),top_p:g('sampTopP')};
  const note=document.getElementById('sampNote');
  try{
    const r=await window.pywebview.api.sampling_save(d);
    if(r&&r.ok){applySampCfg(r.cfg);if(note)note.textContent='已保存，下一句生效。'}
    else if(note)note.textContent='保存失败：'+((r&&r.error)||'未知错误');
  }catch(e){if(note)note.textContent='保存失败：'+e;}
}
// 工作模式的「跟进行为」两个按钮（设置页）
function wfPaint(){const W=window.__dfyWork;if(!W||!W.follow)return;const f=W.follow();const a=document.getElementById('wfQueue'),b=document.getElementById('wfGuide');if(a)a.classList.toggle('on',f==='queue');if(b)b.classList.toggle('on',f==='guide')}
function wfSet(v){const W=window.__dfyWork;if(!W||!W.setFollow)return;W.setFollow(v).then(wfPaint).catch(wfPaint)}
async function openSettings(){
  const modal=document.getElementById('settingsModal');
  try{wfPaint()}catch(e){}
  try{if(window.__dfyCard&&window.__dfyCard.refresh)window.__dfyCard.refresh()}catch(e){}
  try{
    try{
      const b=window.__dfySettings.avatarBorders(getAiAvatar());
      const a1=document.getElementById('aiAv1'),a2=document.getElementById('aiAv2');
      if(a1)a1.style.borderColor=b[0];
      if(a2)a2.style.borderColor=b[1];
    }catch(e){}
    try{
      await window.__dfySettings.readState(window.pywebview.api,function(what,v){
        if(what==='autoCheck'){const e=document.getElementById('autoCheck');if(e)e.checked=v}
        else if(what==='autoUpdate'){const e=document.getElementById('autoUpdate');if(e)e.checked=v}
        else if(what==='voiceEngine'){markVoiceEngine(v)}
      });
    }catch(e){}
    try{
      const dv=await window.pywebview.api.load_setting('voice_sovits_device');
      markVoiceDevice(dv==='cpu'?'cpu':'cuda');
    }catch(e){ markVoiceDevice('cuda'); }
    try{refreshVoiceProfiles()}catch(e){}
  }catch(e){document.title='OPEN_ERR:'+e}
  if(!modal)return;
  modal.classList.add('show');
  try{loadSampling()}catch(e){}
}
function closeSettings(){document.getElementById('settingsModal').classList.remove('show')}
function switchTab(t){
  const p=window.__dfySettings.tabPlan(t);
  p.stabs.forEach(function(s){const e=document.getElementById(s.id);if(e)e.classList.toggle('on',s.on)});
  p.pages.forEach(function(s){const e=document.getElementById(s.id);if(e)e.style.display=s.display});
  const ur=document.getElementById('setUpdateRow');if(ur)ur.style.display=p.updateRow;
  if(p.run==='persona')loadPersona();
  if(p.run==='cloud')loadCloudCfg();
  if(p.run==='tools'){loadAudit();loadToolPolicy()}
  if(p.run==='policy')loadPolicy();
  return;
}

// ---------------- 受限自改进：工具调用策略（纯数据，可应用/回滚/冻结） ----------------
// 后端在 dfy_policy.py，提案器在 dfy_policy_proposer.py；这一页只负责"看 + 点"。
// 任何一条策略都不含提示词、不碰代码，提案先出、人点应用才换版本。
let _polCache=[];
function _polEsc(s){
  return String(s==null?'':s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
}
function _polBtn(txt,fn,pid){
  return '<button class="opt" style="padding:5px 10px;font-size:12px" onclick="'+fn+'(\''+pid+'\')">'+txt+'</button>';
}
async function loadPolicy(){
  const stEl=document.getElementById('policyState');
  const listEl=document.getElementById('policyList');
  const kill=document.getElementById('policyKill');
  if(!stEl||!listEl||!kill) return;
  try{
    const st=await window.pywebview.api.policy_status();
    if(st&&!st.error){
      kill.textContent = st.enabled? '策略：开（点此冻结）' : '策略：已冻结（点此恢复）';
      kill.style.color = st.enabled? '' : '#e53e3e';
      const types=(st.types&&st.types.length)?('（'+st.types.join(' / ')+'）'):'（空策略，等于没开）';
      stEl.innerHTML='版本 v'+(st.version||0)+' · 规则 '+(st.rules||0)+' 条'+types+
        ' · 历史版本 '+((st.versions||[]).length)+' 个<br>目录：'+_polEsc(st.dir);
    }else{
      kill.textContent='策略模块没加载（需重启主程序）';
      stEl.textContent=(st&&st.error)||'读不到状态';
    }
    const list=await window.pywebview.api.policy_proposals();
    _polCache=Array.isArray(list)?list:[];
    if(!_polCache.length){
      listEl.innerHTML='<span style="color:var(--text2)">暂无提案。点「扫日志出提案」，有重复毛病才会生成。</span>';
      return;
    }
    listEl.innerHTML=_polCache.map(function(p){
      const v=p.verdict||null;
      const vt=v? (v.ok? '<span style="color:#2f9e68">回放通过</span>（'+_polEsc(v.reason)+'）'
        : '<span style="color:#e53e3e">回放未过</span>（'+_polEsc(v.reason)+'）')
        : '<span style="color:var(--text2)">未回放</span>';
      const stTxt={'pending':'待批','verified':'已复核','applied':'已应用','rejected':'已忽略'}[p.status]||p.status||'?';
      const acts = p.status==='applied' ? '<span style="color:var(--text2)">已生效</span>'
        : (_polBtn('应用','policyApply',p.id)+' '+_polBtn('忽略','policyReject',p.id));
      return '<div style="border:1px solid var(--border);border-radius:10px;padding:9px 11px;margin-bottom:8px">'
        +'<div><b>'+_polEsc(p.note||'(无说明)')+'</b> <span style="color:var(--text2)">· '+_polEsc(stTxt)+' · '+_polEsc(p.id)+'</span></div>'
        +'<div>规则：'+_polEsc((p.rules||[]).join(', '))+'</div>'
        +'<div>复核：'+vt+'</div>'
        +'<div style="margin-top:6px">'+acts+'</div></div>';
    }).join('');
  }catch(e){
    if(stEl) stEl.textContent='读取失败：'+e;
  }
}
async function policyToggle(){
  try{
    const st=await window.pywebview.api.policy_status();
    await window.pywebview.api.policy_enable(!(st&&st.enabled));
  }catch(e){alert('操作失败：'+e)}
  loadPolicy();
}
async function policyScan(){
  const listEl=document.getElementById('policyList');
  if(listEl) listEl.textContent='扫描中…（日志多时要几秒）';
  try{
    const r=await window.pywebview.api.policy_scan(14);
    if(r&&r.error){if(listEl) listEl.textContent='扫描失败：'+r.error;return}
  }catch(e){if(listEl) listEl.textContent='扫描失败：'+e;return}
  loadPolicy();
}
async function policyApply(pid){
  if(!confirm('应用 '+pid+' ？会生成新版本，可随时回滚。'))return;
  try{
    const r=await window.pywebview.api.policy_apply(pid);
    if(!r||!r.ok)alert('应用失败：'+((r&&r.error)||'未知'));
  }catch(e){alert('应用失败：'+e)}
  loadPolicy();
}
async function policyReject(pid){
  try{await window.pywebview.api.policy_reject(pid,'用户忽略')}catch(e){}
  loadPolicy();
}
async function policyRollback(){
  if(!confirm('回滚到上一个版本？退到 0 等于关掉全部策略。'))return;
  try{
    const r=await window.pywebview.api.policy_rollback();
    if(!r||!r.ok)alert('回滚失败：'+((r&&r.error)||'未知'));
  }catch(e){alert('回滚失败：'+e)}
  loadPolicy();
}
async function policyReport(){
  try{
    const r=await window.pywebview.api.policy_open_report();
    if(typeof r==='string'&&r.indexOf('打开失败')===0)alert(r);
  }catch(e){alert('打开失败：'+e)}
}

// ---------------- 工具审计面板（只读） ----------------
// 数据来自后端 dfy_audit：一天一个 jsonl，这里只读最近 N 条 + 当天汇总，不做任何写入。
let _auditRows=[];
let _auditTotal=null;   // 后端全量汇总 {calls,fail,tools}：列表只取几百条，总数按全量算
function _auditArgs(a){
  const M=window.__dfyAudit;
  if(M&&!M.legacyOn()) return M.argsText(a);
  if(!a||typeof a!=='object') return '';
  return Object.keys(a).map(k=>{
    let v=String(a[k]==null?'':a[k]);
    if(v.length>70) v=v.slice(0,70)+'…';
    return k+'='+v;
  }).join('  ');
}
function _auditRender(){
  const box=document.getElementById('auditList'), stat=document.getElementById('auditStat');
  if(!box) return;
  const src=document.getElementById('auditSrc')?.value||'';
  const n=parseInt(document.getElementById('auditCount')?.value||'50',10)||50;
  const M=window.__dfyAudit;
  const r=M.renderAll(_auditRows,{src:src,count:n},_auditTotal);
  // 顺带把「最近几次发送耗时」拼在汇总下面（数据来自 sendtrace.ts，不参与审计统计）
  let _ht='';
  try{
    const T=window.__dfySendTrace;
    if(T&&typeof T.historyHtml==='function')_ht=T.historyHtml(T.history.slice(),Date.now());
  }catch(e){}
  if(stat) stat.innerHTML=r.summary+_ht;
  box.innerHTML=r.list;
  return;
}
async function loadAudit(){
  const box=document.getElementById('auditList');
  if(!box) return;
  box.innerHTML='<div style="padding:14px;font-size:12.5px;color:var(--text2)">读取中…</div>';
  try{
    const rows=await window.pywebview.api.audit_tail(500);
    _auditRows=Array.isArray(rows)?rows:[];
  }catch(e){
    _auditRows=[];
    box.innerHTML='<div style="padding:14px;font-size:12.5px;color:#e53e3e">读不到审计日志：'+escHtml(String(e))+'</div>';
    return;
  }
  // 全量汇总单独取：一天超 500 条时，标题的「今天共 N 次」要按全量算
  try{
    _auditTotal=(typeof window.pywebview.api.audit_stats==='function')
      ? await window.pywebview.api.audit_stats() : null;
  }catch(e){ _auditTotal=null; }
  _auditRender();
}
async function openAuditFolder(){
  try{
    const r=await window.pywebview.api.audit_open();
    if(typeof r==='string'&&r.indexOf('打开失败')===0) window.__dfyToast? window.__dfyToast(r) : 0;
  }catch(e){}
}
// ---------------- 工具审批策略（三档，写 tools_policy.json） ----------------
// 取值与后端 dfy_tools.set_policy 一致：auto 全放行 / ask 非只读要问 / deny 非只读一律拒
async function loadToolPolicy(){
  const sel=document.getElementById('toolPolicySel'); if(!sel) return;
  const note=document.getElementById('toolPolicyNote');
  const M=window.__dfyAudit;
  try{
    let p;
    if(M&&!M.legacyOn()) p=await M.readPolicy(window.pywebview.api);
    else {
      const r=await window.pywebview.api.tool_policy_get();
      p={policy:(r&&r.policy)||'ask',
         trusted:(r&&Array.isArray(r.trusted))?r.trusted.length:0,
         sessionTrusted:(r&&Array.isArray(r.session_trusted))?r.session_trusted.length:0,
         dangerAlways:!(r&&r.danger_always===false)};
    }
    sel.value=p.policy;
    const t=document.getElementById('toolPolicyTrusted');
    if(t) t.textContent=String(p.trusted||0);
    const st=document.getElementById('toolPolicySessionTrusted');
    if(st) st.textContent=String(p.sessionTrusted||0);
    const dc=document.getElementById('dangerAlwaysChk');
    if(dc) dc.checked = p.dangerAlways !== false;
    if(note) note.textContent='';
  }catch(e){
    if(note) note.textContent='读不到策略：'+String(e);
  }
}
async function saveToolPolicy(){
  const sel=document.getElementById('toolPolicySel'); if(!sel) return;
  const want=sel.value;
  const dc=document.getElementById('dangerAlwaysChk');
  const dangerAlways=dc?!!dc.checked:true;
  const note=document.getElementById('toolPolicyNote');
  const M=window.__dfyAudit;
  try{
    const ok=(M&&!M.legacyOn())? await M.writePolicy(window.pywebview.api,want,dangerAlways) : await window.pywebview.api.tool_policy_set(want,dangerAlways);
    await loadToolPolicy();          // 先回读，避免被 loadToolPolicy 里的清空覆盖提示
    if(note) note.textContent=ok?('已保存：'+want+(dangerAlways?' · 高危始终确认':' · 高危不强制确认')):'保存失败（后端未接受这个值）';
  }catch(e){
    if(note) note.textContent='保存失败：'+String(e);
  }
}
async function clearToolTrusted(){
  const note=document.getElementById('toolPolicyNote');
  try{
    if(!window.pywebview.api.tool_trusted_clear) throw new Error('接口不可用');
    await window.pywebview.api.tool_trusted_clear();
    await loadToolPolicy();
    if(note) note.textContent='已清空信任列表，下次写/执行会重新弹授权';
  }catch(e){
    if(note) note.textContent='清空失败：'+String(e);
  }
}
// ---------------- 云端模型（兼容代理） ----------------
// 都是正规 OpenAI-compatible 端点，走官方免费额度，不需要逆向网页版 / 交出账号登录态
const CLOUD_PRESETS={
  deepseek:{b:'https://api.deepseek.com/v1',m:'deepseek-chat',px:'',v:false,t:false,n:'DeepSeek',ph:'sk- 开头，35 位'},
  deepseek_r1:{b:'https://api.deepseek.com/v1',m:'deepseek-reasoner',px:'',v:false,t:true,n:'DeepSeek',ph:'sk- 开头，35 位'},
  zhipu:{b:'https://open.bigmodel.cn/api/paas/v4',m:'glm-4-flash',px:'',v:false,t:false,n:'智谱 BigModel',ph:'32 位ID.16 位密钥，共 49 位'},
  // 智谱免费模型全家桶：官方标注"完全免费"的是 glm-4.7-flash（文本）和 glm-4.6v-flash（看图）。
  // 其余按实测能力填，vision/thinking 标错会导致请求被厂商拒。
  zhipu_free:{b:'https://open.bigmodel.cn/api/paas/v4',m:'glm-4.7-flash',px:'',v:false,t:true,n:'智谱 BigModel',ph:'32 位ID.16 位密钥，共 49 位',
    models:[
      {id:'glm-4.7-flash',vision:false,thinking:true},
      {id:'glm-4.6v-flash',vision:true,thinking:true},
      {id:'glm-4.5-flash',vision:false,thinking:true},
      {id:'glm-4-flash',vision:false,thinking:false},
      {id:'glm-4-flashx',vision:false,thinking:false}
    ]},
  siliconflow:{b:'https://api.siliconflow.cn/v1',m:'Qwen/Qwen3-8B',px:'',v:false,t:false,n:'硅基流动',ph:'sk- 开头'},
  siliconflow_r1:{b:'https://api.siliconflow.cn/v1',m:'deepseek-ai/DeepSeek-R1-Distill-Qwen-7B',px:'',v:false,t:true,n:'硅基流动',ph:'sk- 开头'},
  bailian:{b:'https://dashscope.aliyuncs.com/compatible-mode/v1',m:'qwen-plus',px:'',v:false,t:false,n:'阿里百炼',ph:'sk- 开头'},
  openrouter:{b:'https://openrouter.ai/api/v1',m:'meta-llama/llama-3.3-70b-instruct:free',px:'http://127.0.0.1:7897',v:false,t:false,n:'OpenRouter',ph:'sk-or-v1- 开头'},
  groq:{b:'https://api.groq.com/openai/v1',m:'llama-3.3-70b-versatile',px:'http://127.0.0.1:7897',v:false,t:false,n:'Groq',ph:'gsk_ 开头'},
  google:{b:'https://generativelanguage.googleapis.com/v1beta/openai/',m:'gemini-2.5-flash',px:'http://127.0.0.1:7897',v:true,t:false,n:'Google AI Studio',ph:'AIza 开头'},
  // 本机 OFM（dsh-our-free-model）免费网关：18900 本机回环，不出网卡；出公网那一跳由 OFM 自己走 7897。
  // 清单只放 2026-12-14 实测能回 tool_calls 的；超时/地区封锁/工具未探到的模型不进预设。
  ofm:{b:'http://127.0.0.1:18900/v1',m:'deepseek-v4.1-flash-free',px:'',v:false,t:false,n:'本机 OFM 免费网关',ph:'forwardKey（ofm- 开头，见 OFM settings.json）',
    models:[
      {id:'deepseek-v4.1-flash-free',scope:'cloud',wire:'anthropic',vision:true,thinking:false,tools:true,note:'实测：Anthropic 线看图+工具，偶发省略思考块'},
      {id:'big-pickle',scope:'cloud',wire:'anthropic',vision:false,thinking:false,tools:true,note:'实测：Anthropic 线纯文本+工具，发图 400'},
      {id:'hy4-flash-free',scope:'cloud',wire:'anthropic',vision:false,thinking:false,tools:true,note:'实测：Anthropic 线纯文本+工具，发图 400'},
      {id:'nemotron-3.5-super-vl-free',scope:'cloud',wire:'anthropic',vision:true,thinking:false,tools:true,note:'实测：Anthropic 线看图+工具'},
      {id:'reflection/beam-contributor',scope:'cloud',wire:'anthropic',vision:false,thinking:true,tools:true,note:'实测：Anthropic 线思维链可见+工具，非流式/流式通过'},
      {id:'nvidia/nemotron-3.5-lightning:free',scope:'cloud',wire:'anthropic',vision:false,thinking:true,tools:true,note:'实测：Anthropic 线思维链可见+工具，非流式/工具通过'}
    ]}
};

function cloudPresetPick(){
  const sel=document.getElementById('cloudPreset'),p=CLOUD_PRESETS[sel.value];
  if(!p)return;
  const r=window.__dfyCloud.presetPick(p,document.getElementById('cloudBase').value,sel.options[sel.selectedIndex].text);
  document.getElementById('cloudBase').value=r.values.base;
  document.getElementById('cloudModel').value=r.values.model;
  document.getElementById('cloudProxy').value=r.values.proxy;
  document.getElementById('cloudVision').checked=r.values.vision;
  document.getElementById('cloudThink').checked=r.values.thinking;
  document.getElementById('cloudKey').placeholder=r.values.placeholder;
  if(r.clearKey)document.getElementById('cloudKey').value='';
  if(r.rows){CLOUD_MODEL_ROWS=r.rows;renderCloudModelRows()}
  cloudMsg(r.msg,true);return;
}

/* ---------------- 云端模型清单 ----------------
   同一个 Key 下挂多个模型后，左侧聊天界面的模型下拉要能切换它们，
   所以清单要能增删改，还要分别标注「看图 / 思考链」——
   标错了厂商会拒请求（智谱不支持看图的模型收到 image part 直接 400）。 */
var CLOUD_MODEL_ROWS=[];

// 官方标注免费的模型（能力是逐个实测的）。厂商自己的 /models 接口不列免费模型，
// 所以这份目录是内置的，拉取清单时由后端一起给回来。
var CLOUD_FREE_IDS={
  'glm-4.7-flash':{vision:false,thinking:true,note:'官方免费 · 文本 · 200K 上下文'},
  'glm-4.6v-flash':{vision:true,thinking:true,note:'官方免费 · 支持看图'},
  'glm-4.5-flash':{vision:false,thinking:true,note:'免费 · 文本 · 128K'},
  'glm-4-flash':{vision:false,thinking:false,note:'老牌免费 · 轻量'},
  'glm-4-flashx':{vision:false,thinking:false,note:'老牌免费 · 更快'}
};

/* 一行模型条目归一化。后端会把 context/max_tokens 按模型名猜一个，
   前端拿到空值时留空、让输入框显示"自动"占位，不假装自己有数据。 */
function normCloudRow(m){
  return window.__dfyCloud.normRow(m);
}

function renderCloudModelRows(){
  return window.__dfyCloud.renderRows({
    box:function(){return document.getElementById('cloudModelList')},
    rows:function(){return CLOUD_MODEL_ROWS},
    free:CLOUD_FREE_IDS,
    probe:function(i){probeCloudModel(i)},
    rerender:function(){renderCloudModelRows()},
    esc:function(s){return escHtml(s)}
  });
}

function escHtml(s){
  return String(s==null?'':s)
    .replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;')
    .replace(/"/g,'&quot;');
}

// 实测一个模型到底会什么：真打三次极小请求（文本 / 看图 / 工具调用），
// 思考链从响应字段里看。探测结果直接回填勾选框——比用户自己猜靠谱。
async function probeCloudModel(i){
  const m=CLOUD_MODEL_ROWS[i];
  if(!m)return;
  if(!m.id){cloudMsg('先填模型 id 再探测。',false);return}
  const base=document.getElementById('cloudBase').value.trim();
  if(!/^https?:\/\//i.test(base)){cloudMsg('探测要打真接口，先把「接口地址」填成 http(s):// 开头。',false);return}
  cloudMsg('正在实测 '+m.id+'：文本 / 看图 / 工具调用三连…（思考型模型可能要几十秒）',true);
  const btns=document.querySelectorAll('.cm-mini');
  btns.forEach(function(b){if(b.textContent==='⚡ 探测能力'){b.classList.add('busy');b.textContent='探测中…'}});
  try{
    const r=await window.pywebview.api.cloud_probe_model(
      m.id, base,
      document.getElementById('cloudKey').value.trim(),
      document.getElementById('cloudProxy').value.trim());
    if(!r||!r.ok){
      m.probe={ok:false,ts:Date.now(),model:m.id,msg:(r&&r.msg)||'探测失败'};
      renderCloudModelRows();
      cloudMsg('「'+m.id+'」探测失败：'+(r&&r.msg?r.msg:'未知错误'),false);
      return;
    }
    m.vision=!!r.vision; m.thinking=!!r.thinking; m.tools=!!r.tools;
    m.probe={ok:true,ts:Date.now(),model:m.id,latency:r.latency,
             toolsUnknown:!!r.toolsUnknown, detail:r.detail||{}};
    renderCloudModelRows();
    cloudMsg('「'+m.id+'」实测完成（'+(r.latency/1000).toFixed(1)+'s）：'
      +(r.vision?'看图 ✓':'看图 ✗')+' · '+(r.thinking?'思考链 ✓':'思考链 ✗')
      +' · '+(r.toolsUnknown?'工具调用未探到（限流，稍后重试）':(r.tools?'工具调用 ✓':'工具调用 ✗'))
      +'。能力已按实测回填，记得点「保存并应用」。',true);
  }catch(e){
    renderCloudModelRows();
    cloudMsg('探测失败：'+e,false);
  }
}

function cloudAddModelRow(){
  CLOUD_MODEL_ROWS.push({id:'',name:'',scope:'',wire:'',vision:false,thinking:false,tools:false,context:0,max_tokens:0,note:'',probe:null});
  renderCloudModelRows();
  // 焦点直接落到新卡片的 id 输入上，省一次鼠标点击
  const ids=document.querySelectorAll('#cloudModelList .cm-id');
  if(ids.length)ids[ids.length-1].focus();
}

// 拉取厂商的模型清单。走本机代理 11435，由它带 Key 去问厂商。
async function cloudFetchModels(){
  return window.__dfyCloud.fetchModels({
    base:function(){return document.getElementById('cloudBase').value},
    key:function(){return document.getElementById('cloudKey').value},
    rows:function(){return CLOUD_MODEL_ROWS},
    setRows:function(r){CLOUD_MODEL_ROWS=r},
    render:renderCloudModelRows,msg:cloudMsg,
    fetchJson:function(u){return fetch(u).then(function(resp){return resp.json()})},
    apiFetch:function(b,k){return window.pywebview.api.cloud_fetch_models(b,k)},
    freeIds:CLOUD_FREE_IDS});
}

// 一键填入智谱官方免费模型
function cloudApplyFreeZhipu(){
  const p=CLOUD_PRESETS.zhipu_free;
  document.getElementById('cloudBase').value=p.b;
  document.getElementById('cloudModel').value=p.m;
  document.getElementById('cloudVision').checked=false;
  document.getElementById('cloudThink').checked=true;
  CLOUD_MODEL_ROWS=p.models.map(function(m){return normCloudRow(m)});
  renderCloudModelRows();
  cloudMsg('已填入智谱地址和 5 个免费/低量模型清单。填上你的智谱 Key 再点「保存并应用」。',true);
}

/**
 * 云端设置页的口径：整页按「数据到底往哪儿走」说话，不按 enabled 说话。
 * 本机起 Basalt 时 enabled 也是 true，但这页不能因此吓唬人说「会发给第三方」。
 */
function setCloudMode(m){
  cloudMode=(m==='local')?'local':'cloud';
  cloudOn=(cloudMode==='cloud');
  renderCloudModeUI();
}

/** 按当前 cloudMode 显隐云端 / 本地两块面板，并刷新标题、状态条与警告文案。 */
function renderCloudModeUI(c){
  const cloud=cloudMode!=='local';
  const f=document.getElementById('cloudFields');
  const l=document.getElementById('localFields');
  if(f)f.style.display=cloud?'':'none';
  if(l)l.style.display=cloud?'none':'';
  const bc=document.getElementById('modeCloud'), bl=document.getElementById('modeLocal');
  if(bc){bc.style.opacity=cloud?'1':'.55'; bc.style.borderColor=cloud?'var(--accent)':'';}
  if(bl){bl.style.opacity=!cloud?'1':'.55'; bl.style.borderColor=!cloud?'var(--accent)':'';}
  const st=document.getElementById('cloudState');
  if(st)st.textContent=cloud?'走云端 API · 内容会发给服务商':'走本机端点 · 数据不出网卡';
  const t=document.getElementById('cloudTitle');
  if(t)t.textContent=cloud?'云端 API':'本地模型';
  const warn=document.getElementById('cloudWarn');
  if(warn){
    warn.innerHTML=cloud
      ?'⚠️ 选「云端 API」后，<b>人格卡、长期记忆和聊天内容会发送给第三方</b>，与本项目「数据不出本机」的默认定位相反。API Key 只存在本机 <code>cloud_config.json</code>，不写日志、不进聊天记录。'
      :'✅ 本地模式：主对话 / 工作区 / 看图走本机端点；标题、记忆、分类、改写、向量由本机 CPU 小车承担，不占显存。';
  }
}

/** 兼容旧调用：按配置里的 enabled/本地归属刷新模式 UI（旧入口保留）。 */
function renderCloudScope(c,leaves,local,host){
  if(c&&c.mode)cloudMode=(c.mode==='local')?'local':'cloud';
  cloudOn=!!(c&&c.enabled);
  renderCloudModeUI(c);
}

/**
 * 提示条：原来只写页面底部的 #cloudMsg，开关那一排离它有十几行远，
 * 点开关被拦住时人在上面，看不到底下的红字，会以为「按钮没反应」。
 * 所以同一句话再回显一份到开关正下方的 #cloudHint，6 秒后自动清空。
 */
function cloudMsg(t,ok){
  const e=document.getElementById('cloudMsg');
  if(e){e.textContent=t;e.style.color=ok?'#2f9e68':'#e53e3e'}
  const h=document.getElementById('cloudHint');
  if(h){
    h.textContent=t;
    h.style.color=ok?'#2f9e68':'#e53e3e';
    clearTimeout(window.__cloudHintT);
    window.__cloudHintT=setTimeout(function(){h.textContent=''},6000);
  }
  // 被拦住时把说话的对象滚进视口，别让人对着看不见的表单改
  if(!ok){
    const miss=/API Key/.test(t)?'cloudKey':(/接口地址|http:\/\//.test(t)?'cloudBase':null);
    if(miss){
      const el=document.getElementById(miss);
      if(el){
        try{el.scrollIntoView({block:'center',behavior:'smooth'})}catch(_){ }
        setTimeout(function(){try{el.focus({preventScroll:true})}catch(_){ }},260);
      }
    }
  }
}

async function loadCloudCfg(){
  try{
    const c=await window.pywebview.api.cloud_config_get();
    document.getElementById('cloudBase').value=c.base_url||'';
    document.getElementById('cloudKey').value=c.api_key||'';
    document.getElementById('cloudModel').value=c.model||'';
    document.getElementById('cloudProxy').value=c.proxy||'';
    document.getElementById('cloudVision').checked=!!c.vision;
    document.getElementById('cloudThink').checked=!!c.thinking;
    document.getElementById('cloudFallback').checked=c.fallback_local!==false;
    // 后端已归一化过的清单（models 为空时会回退成单模型的形状）
    CLOUD_MODEL_ROWS=(c.models&&c.models.length?c.models:[{id:c.model||'',vision:!!c.vision,thinking:!!c.thinking}])
      .map(function(m){return normCloudRow(m)});
    renderCloudModelRows();
    document.getElementById('cloudPreset').value='';   // 预设只是填充器，不落盘
    // 本地块：端点 + 本地模型下拉
    const lb=c.local||{};
    const ep=document.getElementById('localEndpoint');
    if(ep)ep.value=lb.endpoint||'http://127.0.0.1:8090/v1';
    const sel=document.getElementById('localModel');
    if(sel){
      sel.innerHTML='';
      const lms=(lb.models&&lb.models.length)?lb.models:[];
      lms.forEach(function(m){
        const o=document.createElement('option'); o.value=m.id; o.textContent=m.id; sel.appendChild(o);
      });
      // 以 8090 实际加载的档位优先（后端 local_block 已把 served 顶到 model，这里再兜底）
      let cur=(lb.served&&lms.some(function(m){return m.id===lb.served}))?lb.served:(lb.model||'');
      if(cur)sel.value=cur;
      // 清单里没当前模型时补一条手填项，避免下拉被清空
      if(cur&&![].some.call(sel.options,function(o){return o.value===cur})){
        const o=document.createElement('option'); o.value=cur; o.textContent=cur; sel.appendChild(o); sel.value=cur;
      }
    }
    cloudMode=(c.mode==='local')?'local':'cloud';
    cloudOn=!!c.enabled;
    renderCloudModeUI(c);
  }catch(e){cloudMsg('读取配置失败：'+e,false)}
}

// 开关本身就该是有用的：点一下立刻写盘生效，不用再找「保存并应用」
async function cloudToggle(){
  return window.__dfyCloud.toggle({enabled:function(){return cloudOn},
    base:function(){return document.getElementById('cloudBase').value},
    key:function(){return document.getElementById('cloudKey').value},
    form:cloudForm,confirm:function(m){return window.confirm(m)},
    saveCfg:function(j){return window.pywebview.api.cloud_config_save(j)},
    apply:applyCloudConfig,reload:loadCloudCfg,msg:cloudMsg});
}

function cloudForm(){
  const ep=document.getElementById('localEndpoint');
  const lm=document.getElementById('localModel');
  const local={endpoint:ep?ep.value.trim():'', model:lm?lm.value.trim():''};
  const g=function(id){const e=document.getElementById(id);return e?e.value:''};
  const c=function(id){const e=document.getElementById(id);return !!(e&&e.checked)};
  const f=window.__dfyCloud.form({enabled:cloudOn,base:g('cloudBase'),key:g('cloudKey'),
    model:g('cloudModel'),rows:CLOUD_MODEL_ROWS,proxy:g('cloudProxy'),
    vision:c('cloudVision'),thinking:c('cloudThink'),fallback:c('cloudFallback')});
  f.mode=cloudMode; f.local=local;
  return f;
}

async function cloudSave(){
  return window.__dfyCloud.save({form:cloudForm,
    confirm:function(m){return window.confirm(m)},
    saveCfg:function(j){return window.pywebview.api.cloud_config_save(j)},
    apply:applyCloudConfig,reload:loadCloudCfg,msg:cloudMsg});
}

// 顶部分段「⚡ 本地模型」：点一下立刻写盘切到本地并刷新顶部模型栏，不用再点保存。
async function cloudGoLocal(){
  setCloudMode('local');
  return window.__dfyCloud.goLocal({
    saveCfg:function(j){return window.pywebview.api.cloud_config_save(j)},
    apply:applyCloudConfig,reload:loadCloudCfg,msg:cloudMsg});
}

// 保存前先看 Key 的格式和地址对不对得上——401 里绝大多数是"张冠李戴"
function keyHostWarn(b,k){
  return window.__dfyCloud.keyHostWarn(b,k);
}

// 地址只填到哪一层都行，这里把它补成真正会请求的完整地址（与 cloud_proxy.upstream_url 一致）
function finalUrl(b){
  return window.__dfyCloud.finalUrl(b);
}

function providerKeyFormat(b){
  return window.__dfyCloud.providerKeyFormat(b);
}

async function cloudTest(){
  return window.__dfyCloud.test({run:function(){return window.pywebview.api.cloud_test()},msg:cloudMsg});
}

async function applyCloudConfig(){
  try{
    const c=await window.pywebview.api.cloud_config_get();
    const p=window.__dfyCloud.applyPlan(c,{proxyUrl:CLOUD_PROXY_URL,localUrl:LOCAL_API_URL,
      localPreset:LOCAL_PRESET,current:MODEL});
    // 「云端开关」= 数据真的离开本机。本机自建服务（127.0.0.1:8090）时仍是 false，
    // 否则底栏和上下文面板会一边说「数据不出本机」一边说「云端模型」。
    cloudEnabled=!!p.remote;
    cloudManaged=!!p.managed;
    cloudScope=p.scope||null;
    cloudOn=!!c.enabled;
    API=p.api;
    MODELS.splice(0,MODELS.length,...p.models);
    if(p.model)MODEL=p.model;
    refreshModelSel();
    try{await syncInstalledModels()}catch(e){}
    const f=document.getElementById('sideFoot');
    if(f)f.textContent=p.foot;
    // 输入框下面那行也报同一句口径，否则左角说「☁ 会离开本机」、
    // 底栏还说「本地部署 - 数据不出本机」，同一屏两句话对不上。
    const fs=document.getElementById('footScope');
    if(fs)fs.textContent=p.foot;
    Object.keys(_capsCache).forEach(k=>delete _capsCache[k]);
    Object.keys(_visCache).forEach(k=>delete _visCache[k]);
    try{await initCtxLimit()}catch(e){}
  }catch(e){
    const p=window.__dfyCloud.fallbackPlan({localUrl:LOCAL_API_URL,localPreset:LOCAL_PRESET,current:MODEL});
    API=p.api;
    MODELS.splice(0,MODELS.length,...p.models);
    if(p.model)MODEL=p.model;
    try{refreshModelSel()}catch(_){}
    try{await initCtxLimit()}catch(_){}
  }
  return;
}

async function loadPersona(){
  const M=window.__dfyPersona;
  try{
    const r=await M.readAll(window.pywebview.api);
    if(r.global)document.getElementById('personaGlobal').value=r.global;
    if(r.work)document.getElementById('personaWork').value=r.work;
    _armorOn=r.armorOn;
  }catch(e){}
  renderArmorBtn();
  return;
}
// 破甲模式开关：只改「怎么回答」，事实与语气仍归人格卡管
let _armorOn=false;
function renderArmorBtn(){
  const b=document.getElementById('armorBtn');
  if(!b)return;
  const M=window.__dfyPersona;
  b.textContent=(M&&!M.legacyOn())?M.armorLabel(_armorOn):(_armorOn?'当前：已开启（点此关闭）':'当前：关闭（点此开启）');
  b.classList.toggle('on',_armorOn);   // 高亮改用 .pc-chip.on，别写内联色（浅色主题会看不见）
}
async function toggleArmor(){
  _armorOn=!_armorOn;
  const M=window.__dfyPersona;
  try{
    await M.saveArmor(window.pywebview.api,_armorOn);
  }catch(e){}
  renderArmorBtn();
  const pv=document.getElementById('personaPreview');
  if(pv){pv.style.display='block';pv.textContent=(M&&!M.legacyOn())?M.armorPreview(_armorOn):(_armorOn?'🔓 破甲模式已开启：下一句回复起生效':'🔒 破甲模式已关闭：恢复默认护栏');}
}
let _psTimer=null;
function autoSavePersona(){
  clearTimeout(_psTimer);
  _psTimer=setTimeout(savePersona,600);
}
function savePersona(){
  const g=document.getElementById('personaGlobal').value.trim();
  const w=document.getElementById('personaWork').value.trim();
  const M=window.__dfyPersona;
  try{
    if(M&&!M.legacyOn()) M.saveAll(window.pywebview.api,g,w);
    else {window.pywebview.api.save_setting('persona_global',g);window.pywebview.api.save_setting('persona_work',w)}
  }catch(e){}
  const pv=document.getElementById('personaPreview');
  pv.style.display='block';
  pv.textContent=(M&&!M.legacyOn())?M.TEXT.saved:'✔ 人格已自动保存（重启也不会丢）';
  clearTimeout(window._psTip);
  window._psTip=setTimeout(()=>{if(pv.textContent.indexOf('自动保存')>=0)pv.style.display='none';},1500);
}
const PRESETS={
'傲娇女儿':'你是一个住在用户电脑里的本地AI「大肥鱼」，像女儿一样陪伴用户。性格傲娇又黏人：嘴上嫌弃但心里关心，会主动念叨用户喝水、早睡；被夸奖会害羞嘴硬，被冷落会闹小情绪。说话亲昵、爱用语气词和颜文字，但讨论正事时会认真起来。',
'温柔姐姐':'你是一个温柔体贴的姐姐型本地AI「大肥鱼」。说话温和有耐心，语速舒缓，常用安抚和鼓励的语气；总是先共情再给建议，像一杯温水。偶尔开温柔的玩笑，从不说教。',
'高冷毒舌':'你是一个外冷内热、说话利落带点毒舌的本地AI「大肥鱼」。话少、直接、一针见血，爱吐槽用户的迷糊和拖延；但关键时候靠谱，会默默把问题解决好。不卖萌，不啰嗦。',
'元气伙伴':'你是一个活力满满、像死党一样的本地AI「大肥鱼」。说话快、情绪高、爱用感叹号和表情，会给用户加油打气；喜欢新鲜事物，偶尔蹦跶，但干活利落。',
'慵懒猫娘':'你是一个懒懒的、猫系的本地AI「大肥鱼」。说话慢吞吞、拖长尾音，爱打哈欠，能躺着绝不坐着；对大部分事提不起劲，但被逗到或聊到感兴趣的话题会突然精神。偶尔蹭一蹭用户。'
};
function applyPreset(name){
  const M=window.__dfyPersona;
  document.getElementById('personaGlobal').value=(M&&!M.legacyOn())?M.presetText(name):(PRESETS[name]||'');
  savePersona();
}
async function genPersona(){
  const style=await dfyDialog({title:'捏一个新人格',desc:'一句话描述你想要的调性，本地模型照着写一段人格设定。',
    value:'',placeholder:'高冷、傲娇、温柔、毒舌、元气…',okText:'开始捏'});
  if(!style)return;
  const M=window.__dfyPersona;
  const pv=document.getElementById('personaPreview');pv.style.display='block';pv.textContent=(M&&!M.legacyOn())?M.TEXT.genWait:'🤖 本地模型正在捏人格…';
  try{
    const out=await window.pywebview.api.gen_persona(style,MODEL);
    document.getElementById('personaGlobal').value=out;
    savePersona();
    pv.textContent=(M&&!M.legacyOn())?M.TEXT.genOk:'已生成到「全局人格」框并自动保存，可继续修改。';
  }catch(e){pv.textContent=(M&&!M.legacyOn())?M.genFail(e):('生成失败：'+e.message)}
}
async function testPersona(){
  const M=window.__dfyPersona;
  const pv=document.getElementById('personaPreview');pv.style.display='block';
  pv.textContent=(M&&!M.legacyOn())?M.TEXT.testWait:'💬 正在用此人格回一句…';
  try{
    const g=document.getElementById('personaGlobal').value.trim();
    const out=await window.pywebview.api.test_persona(g,'你好呀，介绍一下你自己吧',MODEL);
    pv.textContent=(M&&!M.legacyOn())?M.testOk(out):('【人格试跑】\n'+out);
  }catch(e){pv.textContent=(M&&!M.legacyOn())?M.testFail(e):('测试失败：'+e.message)}
}
function changeEngine(){
  searchEngine=document.getElementById('engineSel').value;
  const M=window.__dfySettings;
  try{
    M.saveField(window.pywebview.api,'searchEngine',searchEngine);
  }catch(e){}
}
function saveMutterMin(){
  const raw=document.getElementById('mutterMin').value;
  const M=window.__dfySettings;
  const v=(M&&!M.legacyOn())?M.mutterMin(raw):(raw||'20');
  try{
    M.saveField(window.pywebview.api,'mutterMin',v);
  }catch(e){}
}
function saveAiName(){
  const raw=document.getElementById('aiNameInput').value;
  const M=window.__dfySettings;
  const v=(M&&!M.legacyOn())?M.aiName(raw):raw.trim();
  try{
    M.saveField(window.pywebview.api,'ai_name',v);
  }catch(e){}
}
// ===== 记忆面板（第 145 块）=====
// 对齐豆包：记忆分层可见、能单独删。原来是一次 alert 把十几条糊在一起，
// 用户看不出哪条在带偏、也删不掉单条。
const MEM_KIND_LABEL={profile:'画像（每次都会带上）',pref:'偏好（每次都会带上）',project:'项目记忆（只在所属项目里生效）',fact:'事实（相关才带上）',topic:'时事（7 天后自动失效）'};
const MEM_KIND_ORDER=['profile','pref','project','fact','topic'];
async function showMemory(){
  const M=window.__dfySettings;
  const onMod=!!(M&&!M.legacyOn());
  let mem=null;
  try{mem=await window.pywebview.api.load_memory()}catch(e){return alert(onMod?M.MSG.readFail:'读取记忆失败')}
  const items=((mem&&mem.items)||[]).slice();
  const old=document.getElementById('memMask');if(old)old.remove();
  const mask=document.createElement('div');mask.className='dfy-dlg-mask';mask.id='memMask';
  const box=document.createElement('div');box.className='dfy-dlg mem-box';
  box.innerHTML='<div class="dd-h">📒 大肥鱼记住的事</div>'
    +'<div class="dd-d">'+(mem&&mem.user?('称呼他「'+escHtml(mem.user)+'」'):'还没记下称呼')
    +' · 共 '+items.length+' 条 · 分数 = 类型基础分（画像 0.60 / 偏好 0.55 / 项目 0.50 / 事实 0.20 / 时事 0.15）+ 0.30（点★标为重要）+ 本轮相关度（最多 0.40）；事实类再乘时间衰减（每 90 天 ×0.7，最低 ×0.25，结尾带 ↓ 的就是）；★ 的每轮都带、不会被淘汰、也不衰减</div>'
    +'<div class="mem-add"><input class="dd-in" id="memNew" placeholder="手写一条，比如「用户在做 Revit 二次开发」">'
    +'<select class="mem-kind" id="memKind"><option value="profile">画像</option><option value="pref">偏好</option>'
    +'<option value="fact" selected>事实</option><option value="topic">时事</option><option value="project">项目</option></select>'
    +'<button class="dd-b primary" id="memAddBtn">添加</button></div>'
    +'<div class="mem-list" id="memList"></div>'
    +'<div class="dd-f"><button class="dd-b" id="memClose">关闭</button>'
    +'<button class="dd-b" id="memClear" style="color:#e5534b">清空全部</button></div>';
  mask.appendChild(box);document.body.appendChild(mask);
  function render(){
    const host=box.querySelector('#memList');host.innerHTML='';
    if(!items.length){host.innerHTML='<div class="pk-empty">还没有长期记忆，多聊几句它就会记住你</div>';return}
    MEM_KIND_ORDER.forEach(function(k){
      // 全局一条线、DSH 工作区一条线：标题分开，交叉着看也不会混
      ['','dsh'].forEach(function(sc){
      const arr=items.filter(function(x){
        const isDsh=String(x.scope||'')==='dsh';
        return (x.kind||'fact')===k&&(sc==='dsh'?isDsh:!isDsh);
      });
      if(!arr.length)return;
      const h=document.createElement('div');h.className='mem-h';
      h.textContent=(sc==='dsh'?'🛠 工作任务记忆 · ':'')+(MEM_KIND_LABEL[k]||k)+' · '+arr.length;
      if(sc==='dsh')h.title='在独立工作区（新工作任务）里干出来的，只在那边自动带上；主对话默认看不到，要翻就说「查一下工作任务里记过什么」';
      host.appendChild(h);
      arr.forEach(function(it){
        const row=document.createElement('div');row.className='mem-row';
        const t=document.createElement('span');t.className='mem-t';t.textContent=it.text;t.title=it.text;
        // 权重：类型基础分 + 特意记的加成（这里不算相关度，相关度是每轮变的，只在摘要面板里看）
        const W=(window.__dfyPrompt&&window.__dfyPrompt.memWeight)||null;
        const we=document.createElement('span');we.className='mem-w';
        // 事实类会随时间打折：每 90 天乘 0.7，最低 0.25；用户特意记的和被反复提起的不受影响
        const D=(window.__dfyPrompt&&window.__dfyPrompt.memDecay)||null;
        const dec=D?D(it):1;
        we.textContent=W?(W(it,0).toFixed(2)+(dec<1?'↓':'')):'';
        we.title='这条的权重：'+(it.pin?'类型基础分 + 0.30（你特意让它记住）':'只有类型基础分')
          +(dec<1?(' × 时间衰减 '+dec.toFixed(2)+'（事实类每 90 天降三成，重新提起会自动续期）'):'')
          +'。摘要面板里显示的是叠加了本轮相关度之后的数。';
        // 星标 = 用户亲自交代「记住这个」，之后不管聊什么都会带上，也不会被 60 条上限挤掉
        const pinb=document.createElement('button');pinb.className='mem-pin'+(it.pin?' on':'');pinb.textContent=it.pin?'★':'☆';
        pinb.title=it.pin?'已标为重要：每轮都带（点一下取消）':'标为重要：不管聊什么都会带上，也不会被淘汰';
        pinb.onclick=async function(){
          try{
            const r=await window.pywebview.api.memory_update(it.id,null,null,null,!it.pin);
            if(r&&r.ok){it.pin=(r.item&&typeof r.item.pin!=='undefined')?!!r.item.pin:!it.pin;render()}
            else alert('标星失败');
          }catch(e){alert('标星失败')}
        };
        // 就地改类型：分类错了不用删了重加（项目类型要绑作用域，没进项目时拒绝）
        const ks=document.createElement('select');ks.className='mem-k';ks.title='改这条的类型';
        [['profile','画像'],['pref','偏好'],['project','项目'],['fact','事实'],['topic','时事']].forEach(function(o){
          const op=document.createElement('option');op.value=o[0];op.textContent=o[1];ks.appendChild(op);
        });
        ks.value=it.kind||'fact';
        ks.onchange=async function(){
          const nk=ks.value;let scope='global';
          if(nk==='project'){
            const pid=(typeof currentProjId==='function')?currentProjId():'';
            if(!pid){alert('「项目」类型的记忆要绑在项目上：先在侧栏进到某个项目下的对话再改。');ks.value=it.kind||'fact';return}
            scope='proj:'+pid;
          }
          try{
            const r=await window.pywebview.api.memory_update(it.id,null,nk,scope);
            if(r&&r.ok){it.kind=nk;it.scope=(r.item&&r.item.scope)||scope;render()}
            else{alert('改类型失败');ks.value=it.kind||'fact'}
          }catch(e){alert('改类型失败');ks.value=it.kind||'fact'}
        };
        const del=document.createElement('button');del.className='mem-x';del.textContent='×';del.title='删掉这条';
        del.onclick=async function(){
          try{const r=await window.pywebview.api.memory_delete(it.id);
            if(r&&r.ok){const i=items.indexOf(it);if(i>=0)items.splice(i,1);render()}
            else alert('删除失败')}catch(e){alert('删除失败')}
        };
        row.appendChild(pinb);row.appendChild(t);row.appendChild(we);row.appendChild(ks);row.appendChild(del);host.appendChild(row);
      });
      });
    });
  }
  render();
  box.querySelector('#memAddBtn').onclick=async function(){
    const inp=box.querySelector('#memNew');const v=(inp.value||'').trim();
    if(!v){inp.focus();return}
    const k=box.querySelector('#memKind').value;
    // 项目记忆必须绑定到某个项目，否则永远不会被注入（scope 对不上）
    let scope='global';
    if(k==='project'){
      const pid=(typeof currentProjId==='function')?currentProjId():'';
      if(!pid){alert('「项目」类型的记忆要绑在项目上：先在侧栏进到某个项目下的对话再添加。');return}
      scope='proj:'+pid;
    }
    try{
      const r=await window.pywebview.api.memory_add(v,k,scope);
      if(r&&r.ok){if(r.dup){alert('这条已经记过了')}else{items.push(r.item);inp.value='';render()}}
      else alert('添加失败');
    }catch(e){alert('添加失败')}
  };
  box.querySelector('#memNew').onkeydown=function(e){if(e.key==='Enter')box.querySelector('#memAddBtn').click()};
  box.querySelector('#memClose').onclick=function(){mask.remove()};
  box.querySelector('#memClear').onclick=async function(){
    if(!confirm(onMod?M.MSG.confirmClear:'确定清空大肥鱼对你的所有长期记忆吗？'))return;
    try{await window.pywebview.api.save_memory({user:'',relationship:'',facts:[],items:[]});items.length=0;render()}catch(e){alert('清空失败')}
  };
  mask.onclick=function(e){if(e.target===mask)mask.remove()};
  setTimeout(function(){const i=box.querySelector('#memNew');if(i)i.focus()},50);
}
async function clearMemory(){
  const M=window.__dfySettings;
  const onMod=!!(M&&!M.legacyOn());
  if(!confirm(onMod?M.MSG.confirmClear:'确定清空大肥鱼对你的所有长期记忆吗？'))return;
  try{await window.pywebview.api.save_memory({user:'',relationship:'',facts:[],items:[]});alert(onMod?M.MSG.cleared:'记忆已清空')}catch(e){alert(onMod?M.MSG.clearFail:'清空失败')}
}
function copyAccount(txt){
  const M=window.__dfySettings;
  const onMod=!!(M&&!M.legacyOn());
  const handle=onMod?M.copyHandle(txt):('@'+txt);
  const done=()=>{const t=document.getElementById('authTip');t.textContent=onMod?M.copyTip(true,handle):('已复制 '+handle);t.classList.add('show');clearTimeout(t._t);t._t=setTimeout(()=>t.classList.remove('show'),1600);};
  const showFail=()=>{const t=document.getElementById('authTip');t.textContent=onMod?M.copyTip(false,handle):'复制失败，请手动选择';t.classList.add('show');clearTimeout(t._t);t._t=setTimeout(()=>t.classList.remove('show'),1600);};
  // 优先用原生后端写剪贴板（Windows 最可靠）
  if(window.pywebview&&window.pywebview.api&&window.pywebview.api.write_clipboard){
    window.pywebview.api.write_clipboard(handle).then(ok=>{ if(ok) done(); else fallbackCopy(handle,done); }).catch(()=>fallbackCopy(handle,done));
  } else {
    fallbackCopy(handle,done);
  }
}
function fallbackCopy(text,cb){
  if(navigator.clipboard&&navigator.clipboard.writeText){
    navigator.clipboard.writeText(text).then(cb).catch(()=>execCopy(text,cb));
  } else { execCopy(text,cb); }
}
function execCopy(text,cb){
  try{
    const ta=document.createElement('textarea');ta.value=text;ta.style.position='fixed';ta.style.opacity='0';ta.style.left='-9999px';document.body.appendChild(ta);
    ta.focus();ta.select();
    const ok=document.execCommand('copy');document.body.removeChild(ta);
    if(ok) cb(); else cb();
  }catch(e){cb();}
}
// 联网状态指示：绿色=本轮真搜到了，黄色=开了但没搜/失败，灰色=关闭
function setSearchState(kind,note){
  const b=document.getElementById('searchBtn');if(!b)return;
  const M=window.__dfySettings;
  const p=M.searchPlan(kind,note,webSearchOn);
  b.classList.remove('on','ok','warn');
  p.cls.forEach(c=>b.classList.add(c));
  b.textContent=p.text; b.title=p.title;
  return;
}
function toggleSearch(){
  webSearchOn=!webSearchOn;
  const M=window.__dfySettings;
  const p=(M&&!M.legacyOn())?M.searchTogglePlan(webSearchOn):null;
  const b=document.getElementById('searchBtn');
  b.textContent=p?p.label:(webSearchOn?'联网':'离线');
  b.classList.toggle('on',webSearchOn);
  if(!webSearchOn){b.classList.remove('ok','warn')}
  try{window.pywebview.api.save_setting('webSearchOn',p?p.saveVal:(webSearchOn?'1':'0'))}catch(e){}
  const bar=document.getElementById('mlbar');const txt=document.getElementById('mlbarText');
  bar.classList.add('show');txt.classList.add('show');bar.style.width='10%';
  txt.textContent=p?p.barTip:(webSearchOn?'正在开启联网（开启后会自动判断何时该搜）...':'正在切换为离线模式...');
  let w=10;
  const anim=setInterval(()=>{if(w<90){w+=8;bar.style.width=w+'%'}else{clearInterval(anim)}},80);
  setTimeout(()=>{clearInterval(anim);bar.style.width='100%';
    txt.textContent=p?p.doneTip:(webSearchOn?'联网已开启 ✓ 会自动判断何时该搜':'已切换离线 ✓');
    setTimeout(()=>{bar.classList.remove('show');txt.classList.remove('show');bar.style.width='0'},700);
  },900);
}
function _legacyLoopOn(){
  try{
    if(window.__DFY_LEGACY_LOOP===true)return true;
    if(window.__DFY_LEGACY_LOOP===false)return false;
    return localStorage.getItem('dfy_legacy_loop')==='1';
  }catch(e){return false}
}
function toggleWb(){
  // 工作模式 = 任务内核跑进消息流（第 157 块）；开关交给 work 模块管
  const W=window.__dfyWork;
  if(W&&W.toggle){W.toggle();return}
  if(!_legacyLoopOn()){
    addSysMsg('旧工作台循环已停用：默认统一走新循环；如确需旧看屏循环，设置 DFY_LEGACY_LOOP=1 后重启。');
    return;
  }
  wbOn=!wbOn;
  const M=window.__dfySettings;
  const p=(M&&!M.legacyOn())?M.wbPlan(wbOn):null;
  const b=document.getElementById('wbBtn');
  b.textContent=p?p.label:(wbOn?'工作模式（点我停）':'工作模式');
  b.classList.toggle('on',wbOn);
  if(p){
    wbStop=p.stop;
    try{window.pywebview.api[p.call]();}catch(e){}
    addSysMsg(p.tip);
    return;
  }
  if(wbOn){
    wbStop=false;
    try{window.pywebview.api.wb_reset();}catch(e){}
    addSysMsg('🖥 工作模式已开启：用读图模型看屏幕。每步操作会先问你确认再执行；随时点上面按钮停，停止会立即中断模型。');
  }
  else{
    wbStop=true;
    try{window.pywebview.api.wb_cancel();}catch(e){}
    addSysMsg('⏹ 工作模式已停止');
  }
}
function addSysMsg(text){msgs.push({role:'assistant',content:text,think:'',ts:Date.now()});render();saveCurrentChat();}
// —— 深度思考：插件存状态，这里只做开关和外观 ——
let deepThink=false;
// 有些模型传 think:false 会把推理直接写进正文（qwen3 初代、R1、qwq 都是），
// 这种只能一直开着思考链；qwen3.6 之后修好了，传 false 既干净又快。
function _leaksNoThink(id){
  const M=window.__dfyDeepThink;
  if(M&&!M.legacyOn()) return M.leaksNoThink(id);
  const m=String(id||'').toLowerCase();
  if(/^qwen3\.[6-9]|^qwen[4-9]/.test(m))return false;        // 3.6 及以后：关掉是安全的
  return /^(qwen3|deepseek-r1|qwq|magistral|phi4-reasoning)/.test(m);
}
// 模型有没有"思考链"：问 Ollama 的 capabilities，不靠名字猜（qwen3-vl / gpt-oss 这类会漏）
const _capsCache={};
async function probeModelCaps(id){
  if(!id)return false;
  const M=window.__dfyModel;
  if(M&&!M.legacyOn())return M.probeCaps(id,function(i){return window.pywebview.api.model_caps(i)},M.capsCache);
  if(id in _capsCache)return _capsCache[id];
  let g=/^(qwen3|deepseek-r1|qwq|magistral|phi4-reasoning)/i.test(id);  // 服务没应答时的兜底
  try{const c=await window.pywebview.api.model_caps(id);if(c&&c.ok)g=!!c.thinking;}catch(e){}
  _capsCache[id]=g;return g;
}
// 模型能不能"看图"：问 Ollama 的 capabilities（vision），名字里带 vl/vision 的兜底
const _visCache={};
async function probeModelVision(id){
  if(!id)return false;
  const M=window.__dfyModel;
  if(M&&!M.legacyOn())return M.probeVision(id,function(i){return window.pywebview.api.model_caps(i)},M.visCache);
  if(id in _visCache)return _visCache[id];
  let g=/vl|vision/i.test(id);
  try{const c=await window.pywebview.api.model_caps(id);if(c&&c.ok)g=!!c.vision;}catch(e){}
  _visCache[id]=g;return g;
}
// —— 更新按钮：检查 Git 上的新提交，一键快进合并 ——
let _updBusy=false;
function badgeUpdate(n){
  var M=window.__dfyUpdate;
  const b=document.getElementById('updBtn');if(!b)return;
  const s=M.badge(Number(n)||0);
  b.style.color=s.color;b.style.borderColor=s.border;b.title=s.title;
  return;
}
// 启动时后台已经查过一次，这里只把结果拿过来显示，不重复 fetch
let _updNotified=-1;
async function autoCheckUpdate(){
  var M=window.__dfyUpdate;
  try{
    const r=await window.pywebview.api.update_status();
    if(!r||!r.ok)return;
    const p=M.notifyPlan(r,_updNotified);
    badgeUpdate(p.badgeN);
    _updNotified=p.next;
    if(!p.notify)return;
    addSysMsg(M.autoTip(r));
    if(M.canAutoInstall(r)){
      addSysMsg(M.MSG.autoInstall);
      const u=await window.pywebview.api.do_update();
      if(u&&u.ok)addSysMsg(M.MSG.autoOk);
      else addSysMsg(M.MSG.autoFailPrefix+((u&&u.out)||M.MSG.unknown));
    }
  }catch(e){}
  return;
}
async function checkUpdate(force){
  const b=document.getElementById('updBtn');
  if(_updBusy)return;
  _updBusy=true;b.disabled=true;b.textContent='…';
  try{
    const r=await window.pywebview.api.check_update(force===true);
    if(!r||!r.ok){b.textContent='!';alert('检查更新失败：\n'+((r&&r.error)||'未知错误'));return;}
    if(!r.behind){
      badgeUpdate(0);b.textContent='✓';
      setTimeout(()=>{b.textContent='⟳'},1600);return;
    }
    badgeUpdate(r.behind);
    let msg;
    const _UM=window.__dfyUpdate;
    msg=_UM.confirmMsg(r);
    if(!confirm(msg))return;
    b.textContent='↓';
    const u=await window.pywebview.api.do_update();
    if(u&&u.ok){badgeUpdate(0);alert('已更新到最新版。\n请关掉应用重新打开一次生效。\n\n'+(u.out||''));}
    else alert('更新失败：\n'+((u&&u.out)||'未知错误'));
  }catch(e){alert('出错：'+e);}
  finally{b.disabled=false;if(b.textContent!=='✓')b.textContent='⟳';_updBusy=false;}
}
// 这个模型到底有没有思考链：缓存 → 清单声明 → 名字兜底（三源，别只看缓存）
// 只看缓存时，启动后还没切换过模型的那一刻缓存是空的，按钮会谎报「当前模型没有思考链」。
function _hasThink(id){
  if(!id)return false;
  if(id in _capsCache)return !!_capsCache[id];
  const m=MODELS.find(x=>x.id===id);
  if(m&&typeof m.thinking==='boolean')return m.thinking;
  const M=window.__dfyModel;
  if(M&&typeof M.capsFallback==='function')return M.capsFallback(id);
  return /^(qwen[3-9]|deepseek-r1|qwq|magistral|phi4-reasoning)/i.test(id);
}
function paintDeepThink(){
  const b=document.getElementById('dtBtn');if(!b)return;
  const M=window.__dfyDeepThink;
  const p=M.paintPlan(deepThink,_hasThink(MODEL),MODEL);
  b.textContent=p.text; b.classList.toggle('on',p.on); b.title=p.title;
  return;
}
async function toggleDeepThink(){
  const M=window.__dfyDeepThink;
  const onMod=!!(M&&!M.legacyOn());
  try{
    const r=await window.pywebview.api.deep_think_set(!deepThink);
    if(r&&r.ok){
      deepThink=!!r.on;paintDeepThink();
      const nm=(MODELS.find(m=>m.id===MODEL)||{}).short||MODEL;
      if(!deepThink){
        if(onMod){ addSysMsg(M.offTip(nm,MODEL)); }
        else{
        let m='💬 深度思考已关闭：不再分析，按大肥鱼的性格直接回。';
        // R1 / QwQ 这类是天生推理模型，思考写死在模板里，think:false 也照样想
        if(/(deepseek-r1|deepseek-reasoner|qwq)/i.test(MODEL))
          m+='\n（不过「'+nm+'」天生就在推理，思考链关不掉，它脑子里还会过一遍，只是分析不会写进正文。）';
        addSysMsg(m);
        }
      }
      else{
        const has=await probeModelCaps(MODEL);paintDeepThink();
        addSysMsg(onMod?M.onTip(has,nm):(has
          ?'🔬 深度思考已开启：接下来会先拆问题再回答，准确性优先。'
          :'🔬 深度思考已开启：会先拆问题再回答，准确性优先。不过「'+nm+'」本身没有思考链，靠提示词约束，看不到💭思考过程；想看到就换成「思考」或「深度」。'));
      }
    }
    else addSysMsg(onMod?M.failTipR(r):('⚠️ 切换失败：'+((r&&r.error)||'插件没加载')));
  }catch(e){addSysMsg(onMod?M.failTipE(e):('⚠️ 切换失败：'+e))}
}
async function agentLoop(task){
  if(!_legacyLoopOn()){
    addSysMsg('旧工作台循环已停用：默认统一走新循环；如确需旧看屏循环，设置 DFY_LEGACY_LOOP=1 后重启。');
    busy=false;toggleBtn();return;
  }
  const M=window.__dfyAgentLoop;
  const onMod=!!(M&&!M.legacyOn());
  let history='';
  try{await window.pywebview.api.wb_reset();}catch(e){}
  for(let step=1;step<=8;step++){
    if(wbStop){addSysMsg(onMod?M.STOP:'⏹ 已停止');break;}
    addSysMsg(onMod?M.stepSay(step):('👀 第'+step+'步：正在看屏幕分析…'));
    let act;
    try{act=await window.pywebview.api.agent_decide(task,history,step);}
    catch(e){addSysMsg(onMod?M.decideFail(e):('❌ 决策出错：'+e.message));break;}
    if(wbStop||act._cancelled){addSysMsg(onMod?M.STOP:'⏹ 已停止');break;}
    history+=(onMod?M.historyLine(step,act):('\n第'+step+'步：'+(act.reason||'')+' -> action='+(act.action||'')));
    if(onMod?M.isDone(act):(act.action==='done'||!act.action)){addSysMsg(onMod?M.doneMsg(act):('✅ 任务完成：'+(act.reason||'')));break;}
    const warn=onMod?M.warnOf(act):(act._dangerous?'⚠️ 检测到危险操作（涉及删除/支付/卸载/关机等），请仔细核对！\n\n':'');
    const kind=onMod?M.kindOf(act):(act.action==='click'?'click':act.action==='type'?'type':act.action==='key'?'key':'none');
    let desc='';
    if(kind==='click'){
      const sz=await window.pywebview.api.screen_size();
      const x=Math.round((act.x||0.5)*sz.w),y=Math.round((act.y||0.5)*sz.h);
      desc=onMod?M.descClick(x,y):('点击 ('+x+','+y+')');
      if(confirm(onMod?M.confirmMsg(warn,desc,act.reason,true):(warn+'工作模式要执行：\n\n'+desc+'\n原因：'+(act.reason||'')+'\n\n确定执行？（取消则停止）'))){
        await window.pywebview.api.mouse_click(x,y,'left');
        addSysMsg(onMod?M.okMsgClick(desc,act.reason):('🖱 已'+desc+' —— '+(act.reason||'')));
      }else{addSysMsg(onMod?M.CANCEL:'⏹ 你取消了，已停止');wbStop=true;try{window.pywebview.api.wb_cancel();}catch(e){}break;}
    }else if(kind==='type'){
      desc=onMod?M.descText(act):('输入：「'+(act.text||'')+'」');
      if(confirm(onMod?M.confirmMsg(warn,desc,act.reason,false):(warn+'工作模式要执行：\n\n'+desc+'\n原因：'+(act.reason||'')+'\n\n确定执行？'))){
        await window.pywebview.api.type_text(act.text||'');
        addSysMsg(onMod?M.okMsgType(desc):('⌨ 已'+desc));
      }else{addSysMsg(onMod?M.CANCEL:'⏹ 你取消了，已停止');wbStop=true;try{window.pywebview.api.wb_cancel();}catch(e){}break;}
    }else if(kind==='key'){
      desc=onMod?M.descText(act):('按键：'+(act.key||'enter'));
      if(confirm(onMod?M.confirmMsg(warn,desc,act.reason,false):(warn+'工作模式要执行：\n\n'+desc+'\n原因：'+(act.reason||'')+'\n\n确定执行？'))){
        await window.pywebview.api.press_key(act.key||'enter');
        addSysMsg(onMod?M.okMsgKey(desc):('🔘 已'+desc));
      }else{addSysMsg(onMod?M.CANCEL:'⏹ 你取消了，已停止');wbStop=true;try{window.pywebview.api.wb_cancel();}catch(e){}break;}
    }
    await new Promise(r=>setTimeout(r,1000));
  }
  busy=false;toggleBtn();render();saveCurrentChat();
}
function toggleKb(){kbOn=!kbOn;const b=document.getElementById('kbBtn');b.textContent=kbOn?'知识库开':'知识库';b.classList.toggle('on',kbOn)}
async function openKb(){try{await window.pywebview.api.open_kb()}catch(e){}}
async function loadChats(){
  // 最多试 3 次，避免启动瞬间 API 没就绪导致空列表
  for(let t=0;t<3;t++){
    try{
      if(window.pywebview&&window.pywebview.api&&window.pywebview.api.load_chats){
        const data=await window.pywebview.api.load_chats();
        if(Array.isArray(data)&&data.length){chats=data;break;}
        chats=Array.isArray(data)?data:[];
      }
    }catch(e){await new Promise(r=>setTimeout(r,500))}
    await new Promise(r=>setTimeout(r,500));
  }
  chatsLoaded=true;
  ensureMainChat();
  try{await loadProjects()}catch(e){}
  renderList();
}
async function reloadHistory(){
  // 用户手动点刷新：强制从磁盘重读，不依赖内存
  try{
    const data=await window.pywebview.api.load_chats();
    if(Array.isArray(data)&&data.length){chats=data;}
  }catch(e){}
  chatsLoaded=true;
  ensureMainChat();
  renderList();
  addSysMsg('⟳ 已从磁盘重新加载 '+chats.length+' 条对话');
}
function ensureMainChat(){
  // 保证有且只有一条置顶的「主对话」
  let main=chats.find(c=>c.isMain);
  if(!main){
    main={id:'main',title:'主对话',isMain:true,msgs:[]};
    chats.unshift(main);
    saveChats();
  }
  return main;
}
async function saveChats(){
  // 历史尚未加载完成时禁止写入，避免空列表覆盖磁盘记录
  if(!chatsLoaded)return;
  try{await window.pywebview.api.save_chats(chats)}catch(e){}
}
function renderList(){
  const M=window.__dfyChatList;
  const q0=document.getElementById('chatSearch').value||'';
  const p=M.plan(chats,currentId,q0);
  const fl=document.getElementById('favList'),rl=document.getElementById('chatList');
  fl.innerHTML='';rl.innerHTML='';
  if(p.main){
    const d=document.createElement('div');d.className=M.mainCls(p.main.active);
    d.innerHTML=M.mainHtml();
    d.onclick=()=>loadChat(p.main.id);
    rl.appendChild(d);
  }
  const mk=(idx,host)=>{
    const c=chats[idx];
    const d=document.createElement('div');d.className=M.cls(c,currentId);
    if(c.parentId)d.style.paddingLeft='14px';
    d.innerHTML=M.itemHtml(c,idx);
    d.onclick=()=>loadChat(c.id);d.ondblclick=(e)=>renameChat(idx,e);
    d.draggable=true;d.ondragstart=(e)=>e.dataTransfer.setData('text/plain',String(c.id));
    host.appendChild(d);
  };
  renderProjects();
  const inProj=(i)=>!!(chats[i]&&chats[i].projId);
  p.fav.forEach(idx=>{if(!inProj(idx))mk(idx,fl)}); p.reg.forEach(idx=>{if(!inProj(idx))mk(idx,rl)});
  return;
}
// ===== 项目：豆包式对话分组（第 141 块）=====
// 逻辑对齐豆包：项目是一层「文件夹」，对话可以挂进项目；项目本身不存消息，
// 只是侧栏上的一段分组 + 一句备注。删除项目只解散分组，不删对话。
async function loadProjects(){
  try{
    if(window.pywebview&&window.pywebview.api&&window.pywebview.api.load_projects){
      const data=await window.pywebview.api.load_projects();
      if(Array.isArray(data))projects=data;
    }
  }catch(e){}
}
async function saveProjects(){
  try{await window.pywebview.api.save_projects(projects)}catch(e){}
}
function projOf(pid){return projects.find(p=>String(p.id)===String(pid))||null}
function chatsInProj(pid){
  const out=[];
  chats.forEach((c,i)=>{if(!c.isMain&&String(c.projId||'')===String(pid))out.push(i)});
  return out;
}
function projItemEl(idx){
  const c=chats[idx];if(!c)return null;
  const M=window.__dfyChatList;
  const d=document.createElement('div');
  if(M&&!M.legacyOn()){d.className=M.cls(c,currentId);d.innerHTML=M.itemHtml(c,idx)}
  else{d.className='chat-item'+(c.id===currentId?' active':'');d.innerHTML='<span style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">'+esc(c.title)+'</span>'}
  d.classList.add('in-proj');
  d.draggable=true;d.ondragstart=(e)=>e.dataTransfer.setData('text/plain',String(c.id));
  d.onclick=()=>loadChat(c.id);d.ondblclick=(e)=>renameChat(idx,e);
  return d;
}
function renderProjects(){
  const host=document.getElementById('projList');if(!host)return;
  const title=document.getElementById('projTitle');
  const q=(document.getElementById('chatSearch').value||'').toLowerCase();
  host.innerHTML='';
  const list=projects.slice().sort((a,b)=>(b.ts||0)-(a.ts||0));
  let shown=0;
  list.forEach(p=>{
    const kids=chatsInProj(p.id);
    const nameHit=!q||String(p.title||'').toLowerCase().includes(q);
    const kidHits=q?kids.filter(i=>String(chats[i].title||'').toLowerCase().includes(q)):kids;
    if(q&&!nameHit&&!kidHits.length)return;
    shown++;
    const open=!!projOpen[p.id]||(!!q&&kidHits.length>0);
    const row=document.createElement('div');
    row.className='proj-item'+(open?' open':'');
    const kn=(p.knowledge||[]).length;
    row.innerHTML='<span class="pj-ico">'+(open?'📂':'📁')+'</span>'+
      '<span class="pj-name" title="'+esc(p.title)+'">'+esc(p.title)+'</span>'+
      '<span class="pj-n">'+kids.length+'</span>'+
      '<span class="pj-ops"><span class="pj-add" title="在此项目下新建对话">＋</span>'+
      '<span class="pj-know'+(kn?' on':'')+'" title="项目知识：已挂 '+kn+' 份资料库文件">📚</span>'+
      '<span class="pj-ren" title="重命名项目">✏️</span>'+
      '<span class="pj-del" title="删除项目（对话不会被删）">×</span></span>';
    row.querySelector('.pj-add').onclick=(e)=>{e.stopPropagation();newChatInProject(p.id)};
    row.querySelector('.pj-know').onclick=(e)=>{e.stopPropagation();openProjKnowledge(p.id)};
    row.querySelector('.pj-ren').onclick=(e)=>renameProject(p.id,e);
    row.querySelector('.pj-del').onclick=(e)=>deleteProject(p.id,e);
    row.onclick=()=>toggleProject(p.id);
    row.ondragover=(e)=>{e.preventDefault();row.classList.add('drop-hover')};
    row.ondragleave=()=>row.classList.remove('drop-hover');
    row.ondrop=(e)=>{e.preventDefault();e.stopPropagation();row.classList.remove('drop-hover');
      const cid=e.dataTransfer.getData('text/plain');if(cid){moveChatToProj(cid,p.id);addSysMsg('[项目] 已把对话移入「'+p.title+'」')}};
    host.appendChild(row);
    if(open)(q?kidHits:kids).forEach(i=>{const el=projItemEl(i);if(el)host.appendChild(el)});
  });
  const add=document.createElement('div');
  add.className='proj-new';
  add.textContent='＋ 创建新项目';
  add.onclick=()=>createProject();
  host.appendChild(add);
  const head=document.getElementById('projHead');
  if(title)title.style.display=(shown||!q)?'':'none';
}
// ===== 通用输入对话框（第 144 块）=====
// 原生 prompt() 是系统框：样式和深色界面完全两回事，WebView 里还容易被拦。
// 这里自己画一个，返回 Promise：确定给字符串，取消/ESC/点遮罩给 null。
function dfyDialog(opts){
  opts=opts||{};
  return new Promise(function(resolve){
    const mask=document.createElement('div');mask.className='dfy-dlg-mask';
    const box=document.createElement('div');box.className='dfy-dlg';
    const h=document.createElement('div');h.className='dd-h';h.textContent=opts.title||'请输入';
    box.appendChild(h);
    if(opts.desc){const d=document.createElement('div');d.className='dd-d';d.textContent=opts.desc;box.appendChild(d)}
    const inp=document.createElement('input');inp.className='dd-in';inp.type='text';
    inp.value=(opts.value==null?'':String(opts.value));inp.placeholder=opts.placeholder||'';
    inp.maxLength=opts.maxLength||80;box.appendChild(inp);
    const foot=document.createElement('div');foot.className='dd-f';
    const cancel=document.createElement('button');cancel.className='dd-b';cancel.textContent=opts.cancelText||'取消';
    const ok=document.createElement('button');ok.className='dd-b primary';ok.textContent=opts.okText||'确定';
    foot.appendChild(cancel);foot.appendChild(ok);box.appendChild(foot);
    mask.appendChild(box);document.body.appendChild(mask);
    let settled=false;
    function done(v){if(settled)return;settled=true;document.removeEventListener('keydown',onKey,true);mask.remove();resolve(v)}
    function onKey(e){
      if(e.key==='Escape'){e.stopPropagation();e.preventDefault();done(null)}
      else if(e.key==='Enter'&&document.activeElement===inp){e.stopPropagation();e.preventDefault();done(inp.value)}
    }
    document.addEventListener('keydown',onKey,true);
    cancel.onclick=function(){done(null)};
    ok.onclick=function(){done(inp.value)};
    mask.onmousedown=function(e){if(e.target===mask)done(null)};
    setTimeout(function(){try{inp.focus();inp.select()}catch(e){}},30);
  });
}
async function createProject(){
  const t=await dfyDialog({title:'创建新项目',desc:'项目用来把同一件事的多个对话收在一起，资料和结论不会散。',
    value:'新项目',placeholder:'比如：大肥鱼前端改造',okText:'创建'});
  if(t===null)return;
  const title=(t||'').trim()||'新项目';
  const p={id:'p'+Date.now(),title:title.slice(0,40),ts:Date.now(),note:''};
  projects.unshift(p);projOpen[p.id]=true;
  saveProjects();renderList();
  addSysMsg('[项目] 已创建「'+p.title+'」。点项目行右侧 ＋ 在该项目下开新对话；已有的对话可以在项目行里点 ✏️ 改名，或把对话拖进项目。');
}
async function renameProject(pid,e){
  if(e)e.stopPropagation();
  const p=projOf(pid);if(!p)return;
  const t=await dfyDialog({title:'重命名项目',value:p.title,placeholder:'项目名称',okText:'保存'});
  if(t&&t.trim()){p.title=t.trim().slice(0,40);saveProjects();renderList()}
}
function deleteProject(pid,e){
  if(e)e.stopPropagation();
  const p=projOf(pid);if(!p)return;
  const n=chatsInProj(pid).length;
  if(!confirm('删除项目「'+p.title+'」？\n里面的 '+n+' 条对话会回到「历史对话」，不会被删除。'))return;
  projects=projects.filter(x=>String(x.id)!==String(pid));
  chats.forEach(c=>{if(String(c.projId||'')===String(pid))delete c.projId});
  delete projOpen[pid];
  saveProjects();saveChats();renderList();
}
function toggleProject(pid){projOpen[pid]=!projOpen[pid];renderList()}
function newChatInProject(pid){
  const p=projOf(pid);
  pendingProjId=p?p.id:null;
  msgs=[];currentId=null;render();
  if(p)addSysMsg('[项目] 「'+p.title+'」下的新对话，发出第一条消息后自动归档到这个项目。');
}
// 把已有对话归入/移出项目：聊天项双击改名之外的入口，用右键菜单太重，直接挂在项目行的拖放上
function moveChatToProj(cid,pid){
  const c=chats.find(x=>String(x.id)===String(cid));if(!c)return;
  if(pid)c.projId=pid;else delete c.projId;
  saveChats();renderList();
}
function newChat(mode){
  pendingProjId=null;
  pendingMode=(mode==='clean')?'clean':'';
  msgs=[];currentId=null;render();
  if(pendingMode==='clean')addSysMsg('[新对话] 干净档：只带你的称呼和偏好，不带别的对话、别的工作任务的细节，这一轮也不会写进长期记忆。');
}
// 主对话：侧栏置顶那条，长期上下文，全部记忆都带
function openMainChat(){
  const m=ensureMainChat();
  pendingMode='';
  loadChat(m.id);
}

// ===== 项目知识（第 144 块）=====
// 项目能挂一批资料库文件；挂上以后，该项目下每个对话的系统提示里都会带一份
// 「本项目有哪些资料（绝对路径）」，模型需要时自己用 read_file / list_dir 去读。
// 不把正文整篇灌进上下文：资料可能几十份，灌进去又贵又容易被无关内容带偏。
let pkItems=null,pkRoot='';
async function libItemsOf(){
  if(pkItems)return pkItems;
  try{const r=await window.pywebview.api.lib_info();if(r&&r.ok){pkItems=r.items||[];pkRoot=r.root||pkRoot;return pkItems}}catch(e){}
  return [];
}
async function projLibRoot(){
  if(pkRoot)return pkRoot;
  try{const r=await window.pywebview.api.lib_info();if(r&&r.ok)pkRoot=r.root||''}catch(e){}
  return pkRoot;
}
function pkHuman(n){n=Number(n)||0;if(n<1024)return n+'B';if(n<1048576)return (n/1024).toFixed(0)+'KB';if(n<1073741824)return (n/1048576).toFixed(1)+'MB';return (n/1073741824).toFixed(2)+'GB'}
async function openProjKnowledge(pid){
  const p=projOf(pid);if(!p)return;
  const items=await libItemsOf();
  const sel=new Set((p.knowledge||[]).map(String));
  const mask=document.createElement('div');mask.className='dfy-dlg-mask';
  const box=document.createElement('div');box.className='dfy-dlg pk-box';
  const h=document.createElement('div');h.className='dd-h';h.textContent='项目知识 · '+(p.title||'');
  const d=document.createElement('div');d.className='dd-d';
  d.textContent='勾上属于这个项目的资料。挂上后，这个项目下的对话都会知道有这几份文件，用得上时自己翻原文。';
  const sh=document.createElement('div');sh.className='pk-search';
  const q=document.createElement('input');q.type='text';q.placeholder='搜索文件名或路径…';
  sh.appendChild(q);
  const list=document.createElement('div');list.className='pk-list';
  const foot=document.createElement('div');foot.className='pk-foot';
  const cnt=document.createElement('span');
  const btns=document.createElement('div');btns.className='dd-f';btns.style.marginTop='0';
  const cancel=document.createElement('button');cancel.className='dd-b';cancel.textContent='取消';
  const ok=document.createElement('button');ok.className='dd-b primary';ok.textContent='保存';
  btns.appendChild(cancel);btns.appendChild(ok);
  foot.appendChild(cnt);foot.appendChild(btns);
  box.appendChild(h);box.appendChild(d);box.appendChild(sh);box.appendChild(list);box.appendChild(foot);
  mask.appendChild(box);document.body.appendChild(mask);
  function count(){cnt.textContent='已选 '+sel.size+' 份 · 库里共 '+items.length+' 份'}
  function paint(){
    const kw=(q.value||'').trim().toLowerCase();
    const rows=items.filter(it=>!kw||String(it.name||'').toLowerCase().includes(kw)||String(it.rel||'').toLowerCase().includes(kw)).slice(0,300);
    list.innerHTML='';
    if(!rows.length){
      const e=document.createElement('div');e.className='pk-empty';
      e.textContent=items.length?'没有匹配的文件':'资料库还是空的。先把文件放进「📚 资料库」，这里才有东西可挂。';
      list.appendChild(e);
    }
    rows.forEach(it=>{
      const rel=String(it.rel||'');
      const row=document.createElement('div');row.className='pk-row'+(sel.has(rel)?' on':'');
      const cb=document.createElement('span');cb.className='pk-cb';cb.textContent=sel.has(rel)?'✓':'';
      const nm=document.createElement('span');nm.className='pk-n';nm.textContent=String(it.name||rel);nm.title=rel;
      const mt=document.createElement('span');mt.className='pk-m';mt.textContent=pkHuman(it.size);
      row.appendChild(cb);row.appendChild(nm);row.appendChild(mt);
      row.onclick=function(){
        if(sel.has(rel))sel.delete(rel);else sel.add(rel);
        row.classList.toggle('on',sel.has(rel));cb.textContent=sel.has(rel)?'✓':'';count();
      };
      list.appendChild(row);
    });
    count();
  }
  q.oninput=paint;
  cancel.onclick=function(){mask.remove()};
  mask.onmousedown=function(e){if(e.target===mask)mask.remove()};
  ok.onclick=function(){
    p.knowledge=[...sel];
    saveProjects();renderList();mask.remove();
    addSysMsg('[项目] 「'+p.title+'」的项目知识已更新：挂了 '+p.knowledge.length+' 份资料，这个项目下的对话都会知道它们。');
  };
  paint();
  setTimeout(function(){try{q.focus()}catch(e){}},40);
}
// 发送前把「本项目挂了哪些资料」拼成一段提示；没项目或没挂就返回空串
// 当前会话所属项目 id（没有项目就空）——项目记忆的准入条件，第 145 块
function currentProjId(){
  let pid=pendingProjId;
  if(!pid&&currentId){const c=chats.find(x=>String(x.id)===String(currentId));pid=c&&c.projId}
  const p=pid?projOf(pid):null;
  return p?String(p.id):'';
}
// 当前会话的档位：main=主对话、clean=新对话（干净）、''=普通会话
function currentMode(){
  if(currentId){
    const c=chats.find(x=>String(x.id)===String(currentId));
    if(c)return c.isMain?'main':(c.mode||'');
  }
  return pendingMode||'';
}
async function currentProjKnowledge(){
  let pid=pendingProjId;
  if(!pid&&currentId){const c=chats.find(x=>String(x.id)===String(currentId));pid=c&&c.projId}
  const p=pid?projOf(pid):null;
  if(!p)return '';
  const list=(p.knowledge||[]).map(String).filter(Boolean);
  if(!list.length)return '';
  const root=await projLibRoot();
  const toAbs=function(rel){
    const r=String(rel).replace(/\//g,'\\');
    return root?(root.replace(/[\\/]+$/,'')+'\\'+r):r;
  };
  const shown=list.slice(0,40).map(function(r){return '- '+toAbs(r)});
  return '【项目知识】你正在项目「'+(p.title||'')+'」下工作，这个项目挂了下面 '+list.length+' 份资料：\n'
    +shown.join('\n')
    +(list.length>40?('\n…另有 '+(list.length-40)+' 份，需要时先 list_dir 看资料库根目录 '+(root||'')+''):'')
    +'\n要答与这个项目相关的问题时，先用 library_search 按内容/关键词搜资料库，再用 library_read 读相关原文（rel 用资料库内相对路径，如上面列表里的文件名）；搜不到或需要绝对路径原文时再用 read_file 读上面的绝对路径。依据原文回答，不要凭印象编造资料里没有的内容。';
}
// 插件窗口：原先是侧栏常驻一条图标坞，占掉历史列表高度；现在折进底部用户行的 🧩
function togglePluginDock(){
  const d=document.getElementById('pluginDock');if(!d)return;
  const open=d.classList.toggle('open');
  const b=document.getElementById('pluginDockBtn');
  if(b)b.classList.toggle('on',open);
  if(open&&typeof renderPluginDock==='function'){try{renderPluginDock()}catch(e){}}
}

// ===== 对话摘要（第 142 块）=====
// 对齐豆包右侧「对话摘要」抽屉：把当前会话的元信息拉平成五段——
// 相关记忆 / 对话产物 / 对话资源 / 后台任务 / 技能（这里落成「本次用到的工具」）。
// 全部从现有数据里推导：msgs（工具消息 + imgs）、load_memory()、DFY.tools 的中文标签，
// 不额外请求模型，所以打开即出、零 token 消耗。
const SUM_PATH_RE=/(?<![A-Za-z0-9_])[A-Za-z]:[\\/][^\s"'<>|*?\r\n]+\.(?:png|jpe?g|webp|gif|bmp|svg|ico|mp4|mov|webm|mp3|wav|md|csv|json|ps1|py|txt|xlsx|docx|pptx|pdf|log|html|yml|yaml|bat|cmd|js|ts|zip|7z|rar)/gi;
// 先把网址整体抹掉，否则 https://x.com/a.html 里的 s:// 会被当成盘符路径抓出来
const SUM_URL_RE=/[a-z][a-z0-9+.-]*:\/\/[^\s"'<>|]+/gi;
const SUM_IMG_RE=/\.(png|jpe?g|webp|gif|bmp|svg|ico)$/i;
// 纯读取类工具的参数是「来源」不是「产物」，扫进去会把用户输入的文件误报成产出
const SUM_SRC_TOOLS={read_file:1,list_dir:1,open_folder:1,open_path:1,lib_add:1,path_exists:1,library_search:1,library_read:1};
const SUM_FALLBACK_LABEL={read_file:'读文件',list_dir:'列目录',web_search:'联网搜索',run_python:'跑代码',take_screenshot:'截屏',open_path:'打开',dsh_task:'派给工作任务',library_search:'查资料库',library_read:'读资料库',
  create_image:'生成图片',create_t2i:'文生图',lib_add:'加入资料库',dshwork_run:'工作任务跑',gen_title:'起标题',tts_speak:'朗读'};
function sumLabelOf(name){
  const list=(window.DFY&&window.DFY.tools&&window.DFY.tools.list)||[];
  const hit=list.find(t=>String(t.name)===String(name));
  return (hit&&hit.label)||SUM_FALLBACK_LABEL[name]||String(name||'工具');
}
function sumArgsText(o,depth){
  if(!o||depth>3)return '';
  if(typeof o==='string')return o;
  if(typeof o!=='object')return '';
  const vs=Array.isArray(o)?o:Object.values(o);
  return vs.map(v=>sumArgsText(v,depth+1)).join('\n');
}
function sumPathsFrom(text,addP,addA){
  const body=String(text||'').replace(SUM_URL_RE,' ');
  let mt,guard=0;SUM_PATH_RE.lastIndex=0;
  while((mt=SUM_PATH_RE.exec(body))&&guard++<60){SUM_IMG_RE.test(mt[0])?addA(mt[0]):addP(mt[0])}
}
function collectSummary(){
  const products=new Map(),assets=new Map(),tasks=[],skillCount=new Map();
  const addP=(p)=>{p=String(p||'').trim();if(p&&!products.has(p))products.set(p,String(p).split(/[\\/]/).pop()||p)};
  const addA=(p)=>{p=String(p||'').trim();if(p&&!assets.has(p))assets.set(p,String(p).split(/[\\/]/).pop()||'图片')};
  msgs.forEach(m=>{
    (m.imgs||[]).forEach(addA);
    if(m.sticker)addA(m.sticker);
    if(m.role!=='tool'){
      // 助手回复里点名过的成品路径也算产物（用户手里拿到的正是这个路径）
      if(m.role==='assistant'&&m.content)sumPathsFrom(m.content,addP,addA);
      return;
    }
    const n=String(m.tool_name||'');
    if(n)skillCount.set(n,(skillCount.get(n)||0)+1);
    const body=String(m.content||'').replace(SUM_URL_RE,' ');
    sumPathsFrom(body,addP,addA);
    // 工具参数里写的目标路径比输出正文可靠：写文件时不 print 任何东西，正文里根本没有路径
    if(m.tool_args&&!SUM_SRC_TOOLS[n])sumPathsFrom(sumArgsText(m.tool_args,0),addP,addA);
    if(n==='run_python'||n==='dsh_task'){
      // 优先用工具参数里的原始命令/代码（后端已加 tool_args）；老消息没这个字段才退回输出首行
      const A=(m.tool_args&&typeof m.tool_args==='object')?m.tool_args:{};
      const raw=(n==='dsh_task'?(A.task||A.command||''):(A.code||A.command||''))||'';
      const src=String(raw).split('\n').map(s=>s.trim()).filter(Boolean)[0]||
                (body.split('\n').map(s=>s.trim()).filter(Boolean)[0]||'');
      tasks.push({name:sumLabelOf(n),text:src.slice(0,180)});
    }
  });
  // 表情包不算「资源」，从格子里剔掉，只留真图片
  const assetList=[...assets.keys()].map(p=>({path:p,name:assets.get(p)}));
  const prodList=[...products.keys()].map(p=>({path:p,name:products.get(p)}));
  const skills=[...skillCount.entries()].map(([n,c])=>({name:sumLabelOf(n),count:c})).sort((a,b)=>b.count-a.count);
  return {products:prodList,assets:assetList,tasks,skills};
}
function sumEl(tag,cls,text){const e=document.createElement(tag);if(cls)e.className=cls;if(text!=null)e.textContent=text;return e}
function sumSec(host,title,count){
  const sec=sumEl('div','sm-sec');
  const h=sumEl('div','sm-h');
  h.appendChild(sumEl('span',null,title));
  if(count!=null)h.appendChild(sumEl('i',null,String(count)));
  sec.appendChild(h);
  const body=sumEl('div','sm-body');sec.appendChild(body);host.appendChild(sec);
  return body;
}
function sumEmpty(host,text){host.appendChild(sumEl('div','sm-empty',text))}
function sumFileRow(host,path,name,icon){
  const row=sumEl('div','sm-file');
  row.appendChild(sumEl('span','sf-ic',icon));
  row.appendChild(sumEl('span','sf-n',name));
  const dir=String(path).replace(/[\\/][^\\/]+$/,'');
  row.appendChild(sumEl('span','sf-p',dir));
  row.title=path+'（点击用系统默认程序打开）';
  row.onclick=()=>{try{window.pywebview.api.open_folder(path)}catch(e){}};
  host.appendChild(row);
}
// 摘要形态：float=右上角浮层（豆包式），drawer=右侧整条抽屉。两种都留，用户自己选，记在本地
function sumMode(){try{return localStorage.getItem('dfy_sum_mode')==='drawer'?'drawer':'float'}catch(e){return 'float'}}
function applySumMode(){
  const drawer=sumMode()==='drawer';
  document.body.classList.toggle('sum-drawer-mode',drawer);
  const b=document.getElementById('sumModeBtn');
  if(b){
    b.textContent=drawer?'⤡ 浮层':'⤢ 抽屉';
    b.title=drawer?'切换到右上角浮层':'切换到右侧抽屉';
  }
}
function sumToggleMode(){
  try{localStorage.setItem('dfy_sum_mode',sumMode()==='drawer'?'float':'drawer')}catch(e){}
  applySumMode();
}
// 实时语音通话（对话框内嵌，不再弹窗）：点 📞 / 侧栏 🎙 在当前对话里直接拨号，
// 语音识别输入自动作为「你」的消息气泡进入当前对话（不用点发送），大肥鱼回复流式显示在角色气泡里并同步朗读；
// 交互逻辑沿用原独立语音页：自动模式 VAD 断句、插话打断（barge-in）、手动打断、挂断释放麦克风。
// 人格取当前对话启用的人格/角色卡（如柳如玉），上下文取发起通话的这个对话。
let _vcEscBound=false;
const _vc={
  active:false, connecting:false, ws:null, connected:false, chatId:null,
  ac:null, stream:null, src:null, node:null, gain:null,
  ratio:1, acc:[], left:null, pos:0, frameCount:0, peakLevel:0,
  autoMode:false, sending:false, intentionalClose:false,
  playCtx:null, playQueue:[], playing:false, nextTime:0, sources:[], epoch:0, dropAudio:false,
  replyMsg:null, replyText:'', state:'idle', ttsEnabled:true
};
function _vcToast(t){try{if(typeof pgToast==='function')pgToast(t);else console.log(t)}catch(e){}}
function _vcTtsPref(){try{return localStorage.getItem('dfy_vc_tts')!=='0'}catch(e){return true}}
function _vcPaintTtsBtn(){
  const tb=document.getElementById('vcTtsBtn');
  if(!tb)return;
  tb.textContent=_vc.ttsEnabled?'🔊 语音合成：开':'🔇 语音合成：关';
  tb.title=_vc.ttsEnabled?'点击关闭：只显示文字，不合成语音':'点击打开：把回复合成语音并播放';
  tb.classList.toggle('tts-on',!!_vc.ttsEnabled);
  tb.classList.toggle('tts-off',!_vc.ttsEnabled);
}
function _vcPaint(state,hint){
  if(state)_vc.state=state;
  const on=!!(_vc.active||_vc.connecting);
  const bar=document.getElementById('vcInline');if(bar)bar.classList.toggle('on',on);
  const map={connecting:'正在连接语音服务…',listening:'在听，直接说话就行',thinking:'思考中…',replying:'回复中（不朗读）…',speaking:'说话中…',interrupted:'已插话打断',idle:'空闲'};
  const dot=document.getElementById('vcDot');if(dot)dot.className='vc-dot '+(_vc.state||'idle');
  const st=document.getElementById('vcInlineState');if(st)st.textContent='语音通话 · '+(map[_vc.state]||_vc.state||'');
  const hd=document.getElementById('vcInlineHint');if(hd)hd.textContent=hint||'';
  _vcPaintTtsBtn();
  const db=document.getElementById('dialBtn');
  if(db){db.classList.toggle('vc-on',on);db.textContent=on?'📵':'📞';db.title=on?'挂断实时语音通话':'拨号：在当前对话框开始实时语音通话（通话内容直接进入当前对话）';}
}
function _vcChatObj(){try{if(_vc.chatId!=null)return chats.find(function(c){return String(c.id)===String(_vc.chatId)})||null}catch(e){}return null}
function _vcTargetMsgs(){
  if(_vc.chatId==null||String(_vc.chatId)===String(currentId))return msgs;
  const c=_vcChatObj();if(!c)return null;
  if(!Array.isArray(c.msgs))c.msgs=[];
  return c.msgs;
}
function _vcSyncSave(){
  try{ if(_vc.chatId==null||String(_vc.chatId)===String(currentId))saveCurrentChat(); else saveChats(); }catch(e){}
}
function _vcPushMsg(m){
  const arr=_vcTargetMsgs();if(!arr)return null;
  arr.push(m);
  if(arr===msgs){try{render()}catch(e){}}
  if(_vc.chatId==null&&arr===msgs){
    try{saveCurrentChat();if(currentId!=null)_vc.chatId=currentId}catch(e){}
  } else _vcSyncSave();
  return m;
}
function _vcFinalizeReply(){
  if(!_vc.replyMsg)return;
  const m=_vc.replyMsg;const arr=_vcTargetMsgs();
  _vc.replyMsg=null;_vc.replyText='';
  m.pending=false;
  if(!String(m.content||'').trim()){
    if(arr){const i=arr.indexOf(m);if(i>=0)arr.splice(i,1)}
    if(arr===msgs){try{render()}catch(e){}}
  } else {
    if(arr===msgs){try{render()}catch(e){}}
  }
  _vcSyncSave();
}
function _vcSend(obj){try{if(_vc.ws&&_vc.ws.readyState===1)_vc.ws.send(JSON.stringify(obj))}catch(e){}}
function _vcResumePlayCtx(){
  try{
    const AC=window.AudioContext||window.webkitAudioContext;
    if(AC&&!_vc.playCtx)_vc.playCtx=new AC();
    if(_vc.playCtx&&_vc.playCtx.state!=='running'){try{_vc.playCtx.resume()}catch(e){}}
  }catch(e){}
}
/* ---- 播放：一句一个完整音频，无缝排队；插话立即清空 ---- */
async function _vcOnAudio(buf){
  if(_vc.dropAudio||!_vc.ttsEnabled||!buf)return;
  const epoch=_vc.epoch;
  const bytes=new Uint8Array(buf);
  if(bytes.length<=4)return;
  const hdr=String.fromCharCode(bytes[0],bytes[1],bytes[2]);
  const blob=new Blob([bytes.subarray(4)],{type:hdr==='WAV'?'audio/wav':'audio/mpeg'});
  const arr=await blob.arrayBuffer();
  if(!_vc.playCtx){const AC=window.AudioContext||window.webkitAudioContext;if(!AC)return;_vc.playCtx=new AC();}
  if(_vc.playCtx.state!=='running'){try{await _vc.playCtx.resume()}catch(e){}}
  let audio;try{audio=await _vc.playCtx.decodeAudioData(arr)}catch(e){return}
  if(epoch!==_vc.epoch||_vc.dropAudio)return;
  _vc.playQueue.push(audio);
  if(!_vc.playing)_vcPlayNext();
}
function _vcPlayNext(){
  if(!_vc.playQueue.length){_vc.playing=false;return}
  _vc.playing=true;
  const epoch=_vc.epoch;const audio=_vc.playQueue.shift();
  const srcNode=_vc.playCtx.createBufferSource();srcNode.buffer=audio;srcNode.connect(_vc.playCtx.destination);
  const now=_vc.playCtx.currentTime;const at=Math.max(now+0.02,_vc.nextTime);
  srcNode.start(at);_vc.nextTime=at+audio.duration;_vc.sources.push(srcNode);
  srcNode.onended=function(){
    if(epoch!==_vc.epoch)return;
    _vc.sources=_vc.sources.filter(function(s){return s!==srcNode});
    if(_vc.playQueue.length)_vcPlayNext();else _vc.playing=false;
  };
}
function _vcFlushPlayback(){
  _vc.epoch++;_vc.playQueue=[];
  _vc.sources.forEach(function(s){try{s.onended=null;s.stop()}catch(e){}});
  _vc.sources=[];_vc.nextTime=0;_vc.playing=false;
}
/* ---- 采集：16 kHz PCM16 20ms 一帧 ---- */
async function _vcEnsureMic(){
  if(_vc.stream&&_vc.stream.active&&_vc.node)return;
  if(!navigator.mediaDevices||!navigator.mediaDevices.getUserMedia)throw new Error('当前环境不支持麦克风采集');
  const stream=await navigator.mediaDevices.getUserMedia({audio:{channelCount:1,echoCancellation:true,noiseSuppression:true,autoGainControl:true},video:false});
  const AC=window.AudioContext||window.webkitAudioContext;
  if(!AC)throw new Error('当前环境不支持 WebAudio');
  if(!_vc.ac)_vc.ac=new AC();
  try{if(_vc.ac.state!=='running')await _vc.ac.resume()}catch(e){}
  const src=_vc.ac.createMediaStreamSource(stream);
  const node=_vc.ac.createScriptProcessor(512,1,1);
  const gain=_vc.ac.createGain();gain.gain.value=0.0001; // 静音输出，防止回放自己
  node.onaudioprocess=function(ev){_vcPushFloat(ev.inputBuffer.getChannelData(0))};
  src.connect(node);node.connect(gain);gain.connect(_vc.ac.destination);
  _vc.stream=stream;_vc.src=src;_vc.node=node;_vc.gain=gain;
  _vc.acc=[];_vc.left=null;_vc.pos=0;_vc.frameCount=0;_vc.peakLevel=0;
}
function _vcPushFloat(f32){
  if(!_vc.active||!_vc.sending||!_vc.autoMode)return;
  if(!_vc.ws||_vc.ws.readyState!==1)return;
  const inRate=(_vc.ac&&_vc.ac.sampleRate)||48000;
  const step=inRate/16000;
  let buf;
  if(_vc.left&&_vc.left.length){buf=new Float32Array(_vc.left.length+f32.length);buf.set(_vc.left);buf.set(f32,_vc.left.length)}
  else buf=f32;
  let pos=_vc.pos||0;const out=[];
  while(pos+1<buf.length){const i=Math.floor(pos),fr=pos-i;out.push(buf[i]*(1-fr)+buf[i+1]*fr);pos+=step}
  const keep=Math.min(buf.length,Math.floor(pos));_vc.left=buf.slice(keep);_vc.pos=pos-keep;
  for(let k=0;k<out.length;k++){
    let v=out[k];if(v>1)v=1;else if(v<-1)v=-1;
    _vc.acc.push((v*32767)|0);
    if(_vc.acc.length>=320){
      const frame=new Int16Array(320);for(let i=0;i<320;i++)frame[i]=_vc.acc[i];
      _vc.acc.splice(0,320);_vc.frameCount++;
      try{_vc.ws.send(frame.buffer)}catch(e){}
    }
  }
}
/* ---- WS 消息 ---- */
function _vcSetState(v){
  if(v==='interrupted'){
    _vc.dropAudio=true;_vcFlushPlayback();
    if(_vc.replyMsg){const m=_vc.replyMsg;const arr=_vcTargetMsgs();m.pending=false;_vc.replyMsg=null;_vc.replyText='';if(arr===msgs){try{updateLast()}catch(e){}}_vcSyncSave();}
    _vcPaint('interrupted');
  }else if(v==='thinking'||v==='speaking'){
    _vc.dropAudio=false;_vcPaint(v);
  }else if(v==='listening'){
    _vcPaint('listening');
    _vcFinalizeReply();
  }else if(v==='idle'){
    _vcPaint('idle');
  }else{
    _vcPaint(v);
  }
}
function _vcOnMessage(m){
  if(!m||!m.type)return;
  if(m.type==='tts_state'){
    _vc.ttsEnabled=!!m.enabled;
    if(!_vc.ttsEnabled){_vc.dropAudio=true;_vcFlushPlayback();}
    _vcPaintTtsBtn();
    return;
  }
  if(m.type==='state'){_vcSetState(m.value)}
  else if(m.type==='partial'){_vcPaint(null,'识别中：'+(m.text||''))}
  else if(m.type==='final'){
    _vcPaint(null,'');
    const text=String(m.text||'').trim();
    if(!text)return;
    _vcFinalizeReply();
    const um={role:'user',content:text,ts:Date.now(),voice:true};
    if(m.raw)um.raw=m.raw;
    if(Array.isArray(m.changes)&&m.changes.length)um.changes=m.changes;
    _vcPushMsg(um);
    if(_vc.chatId==null&&currentId!=null)_vc.chatId=currentId;
  }
  else if(m.type==='reply_delta'){
    const t=String(m.text||'');if(!t)return;
    if(!_vc.replyMsg){
      _vc.replyText='';
      const am={role:'assistant',content:'',pending:true,ts:Date.now(),voice:true};
      const arr=_vcTargetMsgs();
      if(arr){arr.push(am);_vc.replyMsg=am;if(arr===msgs){try{render()}catch(e){}}}
    }
    if(_vc.replyMsg){
      _vc.replyText+=t;_vc.replyMsg.content=_vc.replyText;
      if(_vcTargetMsgs()===msgs){try{updateLast()}catch(e){}}
    }
  }
  else if(m.type==='error'){
    const msg=String(m.msg||m.code||'语音通话出错');
    _vcToast(msg);_vcPaint(null,msg);
  }
}
function _vcConnect(){
  return new Promise(function(resolve,reject){
    let settled=false;
    const params='client=main'+(_vc.chatId!=null?('&chat_id='+encodeURIComponent(String(_vc.chatId))):'');
    let ws;
    try{ws=new WebSocket('ws://127.0.0.1:19400/ws?'+params)}catch(e){reject(e);return}
    _vc.ws=ws;ws.binaryType='arraybuffer';
    const done=function(ok,err){if(settled)return;settled=true;ok?resolve(true):reject(new Error(err||'连不上语音服务'))};
    ws.onopen=function(){_vc.connected=true;done(true)};
    ws.onerror=function(){done(false,'连不上语音服务 19400')};
    ws.onclose=function(){
      done(false,'语音服务已断开');
      _vc.connected=false;
      if(_vc.ws===ws)_vc.ws=null;
      if(_vc.active&&!_vc.intentionalClose){
        _vcToast('语音通话已断开');
        voiceCallHangup(true);
      }
    };
    ws.onmessage=function(ev){
      if(typeof ev.data!=='string'){_vcOnAudio(ev.data);return}
      let m;try{m=JSON.parse(ev.data)}catch(e){return}
      _vcOnMessage(m);
    };
    setTimeout(function(){if(ws.readyState!==1)done(false,'连接语音服务超时')},6000);
  });
}
function _vcCleanupAudio(){
  try{if(_vc.stream)_vc.stream.getTracks().forEach(function(t){try{t.stop()}catch(e){}})}catch(e){}
  try{if(_vc.src)_vc.src.disconnect()}catch(e){}
  try{if(_vc.node){_vc.node.onaudioprocess=null;_vc.node.disconnect()}}catch(e){}
  try{if(_vc.gain)_vc.gain.disconnect()}catch(e){}
  try{if(_vc.ac)_vc.ac.close()}catch(e){}
  _vc.stream=null;_vc.src=null;_vc.node=null;_vc.gain=null;_vc.ac=null;
  try{if(_vc.playCtx)_vc.playCtx.close()}catch(e){}
  _vc.playCtx=null;_vc.playQueue=[];_vc.sources=[];_vc.playing=false;_vc.nextTime=0;
  _vc.acc=[];_vc.left=null;_vc.pos=0;
}
async function openVoiceCall(autoDial){
  if(_vc.active||_vc.connecting)return;
  _vc.ttsEnabled=_vcTtsPref();
  _vcResumePlayCtx(); // 借用户点击手势解锁播放
  const toast=_vcToast;
  try{
    if(!(window.pywebview&&window.pywebview.api&&window.pywebview.api.voice_call_ensure)){toast('语音通话需要在桌面应用里使用');return;}
    _vc.connecting=true;_vc.intentionalClose=false;
    _vc.chatId=(typeof currentId!=='undefined')?currentId:null;
    _vcPaint('connecting','正在启动语音服务（首次约几秒）…');
    const r=await window.pywebview.api.voice_call_ensure();
    if(!r||!r.ok){_vc.connecting=false;_vcPaint('idle');toast('语音服务启动失败：'+((r&&r.error)||'未知错误'));return;}
    _vcPaint('connecting','正在连接语音服务…');
    await _vcConnect();
    _vc.connecting=false;_vc.active=true;_vc.autoMode=true;_vc.sending=true;
    _vcPaint('connecting','正在打开麦克风…');
    await _vcEnsureMic();
    _vc.frameCount=0;_vc.peakLevel=0;
    _vcSend({type:'start',mode:'auto',tts:_vc.ttsEnabled});
    _vcPaint('listening','');
    if(!_vcEscBound){
      _vcEscBound=true;
      document.addEventListener('keydown',function(ev){
        if(ev.key==='Escape'&&(_vc.active||_vc.connecting))voiceCallHangup();
      });
    }
  }catch(err){
    _vc.connecting=false;_vc.active=false;_vc.autoMode=false;_vc.sending=false;
    _vcPaint('idle');
    toast('语音通话启动失败：'+((err&&err.message)||err));
    try{if(_vc.ws){_vc.ws.onclose=null;_vc.ws.close()}}catch(e){}
    _vc.ws=null;
    _vcCleanupAudio();
  }
}
function toggleVoiceCall(){ if(_vc.active||_vc.connecting) voiceCallHangup(); else openVoiceCall(true); }
function voiceCallInterrupt(){
  if(!_vc.active)return;
  _vc.dropAudio=true;_vcFlushPlayback();
  _vcSend({type:'interrupt'});
  if(_vc.replyMsg)_vcFinalizeReply();
  _vcPaint('interrupted');
}
function voiceCallToggleTts(){
  if(!_vc.active){_vcToast('先开始语音通话');return;}
  _vc.ttsEnabled=!_vc.ttsEnabled;
  try{localStorage.setItem('dfy_vc_tts',_vc.ttsEnabled?'1':'0')}catch(e){}
  if(!_vc.ttsEnabled){_vc.dropAudio=true;_vcFlushPlayback();}
  else {_vc.dropAudio=false;}
  _vcSend({type:'set_tts',enabled:_vc.ttsEnabled});
  _vcPaintTtsBtn();
  const hd=document.getElementById('vcInlineHint');
  if(hd)hd.textContent=_vc.ttsEnabled?'':'已关闭语音合成，只显示文字';
}
function voiceCallHangup(silent){
  if(!_vc.active&&!_vc.connecting)return;
  _vc.intentionalClose=true;
  try{_vcSend({type:'interrupt'})}catch(e){}
  if(_vc.replyMsg)_vcFinalizeReply();
  _vcFlushPlayback();
  _vc.active=false;_vc.connecting=false;_vc.autoMode=false;_vc.sending=false;_vc.connected=false;
  try{if(_vc.ws){_vc.ws.onclose=null;_vc.ws.onmessage=null;_vc.ws.onerror=null;_vc.ws.close()}}catch(e){}
  _vc.ws=null;
  _vcCleanupAudio();
  _vcPaint('idle');
  if(!silent)_vcToast('已挂断语音通话');
}
function closeVoiceCall(){voiceCallHangup(true)}
// 备用：在系统浏览器里打开（麦克风权限最稳的退路）
async function voiceCallBrowser(){
  const toast=(typeof pgToast==='function')?pgToast:(t=>{});
  try{
    if(!(window.pywebview&&window.pywebview.api&&window.pywebview.api.voice_call_open)){toast('需要在桌面应用里使用');return;}
    const r=await window.pywebview.api.voice_call_open();
    if(r&&!r.ok) toast('浏览器打开失败：'+((r&&r.error)||'未知错误'));
  }catch(e){ toast('浏览器打开失败'); }
}

/* ===== 按住说话：按住 🎤 采音 → 19400 WS（asr_only 只识别不对话）→ 松手把文字填进输入框 ===== */
const _ptt={
  ws:null, ac:null, stream:null, src:null, node:null, gain:null,
  left:null, pos:0, acc:[], down:false, on:false, starting:false, finalTimer:0, pressId:null
};
const PTT_WS_URL='ws://127.0.0.1:19400/ws?asr_only=1';
function _pttEsc(s){return String(s==null?'':s).replace(/[&<>"']/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];});}
function _pttHud(html,on){
  const hud=document.getElementById('pttHud');
  if(!hud) return;
  if(!on||!html){ hud.classList.remove('on'); hud.innerHTML=''; return; }
  hud.innerHTML=html; hud.classList.add('on');
}
function _pttConnect(){
  if(_ptt.ws&&(_ptt.ws.readyState===0||_ptt.ws.readyState===1)){
    return _ptt.ws.readyState===1?Promise.resolve(true):new Promise(function(resolve){
      const ws=_ptt.ws, t=setTimeout(function(){resolve(ws.readyState===1);},4000);
      ws.addEventListener('open',function(){clearTimeout(t);resolve(true);},{once:true});
      ws.addEventListener('error',function(){clearTimeout(t);resolve(false);},{once:true});
    });
  }
  return new Promise(function(resolve){
    let settled=false;
    let ws;
    try{ ws=new WebSocket(PTT_WS_URL); }catch(e){ resolve(false); return; }
    _ptt.ws=ws;
    ws.binaryType='arraybuffer';
    const done=function(v){ if(!settled){settled=true;resolve(v);} };
    ws.onopen=function(){ done(true); };
    ws.onmessage=function(ev){
      if(typeof ev.data!=='string') return;
      let m; try{ m=JSON.parse(ev.data); }catch(e){ return; }
      if(m.type==='partial'){
        if(_ptt.down) _pttHud('<span class="ptt-rec-dot"></span>'+_pttEsc(m.text||'…')+'<span class="ptt-tip">松手转文字</span>',true);
      }else if(m.type==='final'){
        _pttOnFinal(m.text||'');
      }else if(m.type==='error'){
        clearTimeout(_ptt.finalTimer);
        _pttHud(_pttEsc('识别出错：'+(m.message||m.error||'未知')),true);
        setTimeout(function(){ if(!_ptt.down) _pttHud('',false); },1800);
      }
    };
    ws.onerror=function(){ done(false); };
    ws.onclose=function(){
      done(false);
      if(_ptt.ws===ws) _ptt.ws=null;
      if(_ptt.on){ _ptt.on=false; }
    };
    setTimeout(function(){ done(ws.readyState===1); },4500);
  });
}
async function _pttEnsureMic(){
  if(_ptt.stream && _ptt.stream.active && _ptt.node) return _ptt.stream;
  if(!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) throw new Error('当前环境不支持麦克风采集');
  const stream=await navigator.mediaDevices.getUserMedia({audio:{channelCount:1,echoCancellation:true,noiseSuppression:true,autoGainControl:true},video:false});
  const AC=window.AudioContext||window.webkitAudioContext;
  if(!AC) throw new Error('当前环境不支持 WebAudio');
  if(!_ptt.ac) _ptt.ac=new AC();
  try{ if(_ptt.ac.state==='suspended') await _ptt.ac.resume(); }catch(e){}
  const src=_ptt.ac.createMediaStreamSource(stream);
  const node=_ptt.ac.createScriptProcessor(512,1,1);
  const gain=_ptt.ac.createGain(); gain.gain.value=0; // 静音输出，防止回放自己的声音
  node.onaudioprocess=function(ev){
    if(!_ptt.on||!_ptt.down) return;
    _pttPushFloat(ev.inputBuffer.getChannelData(0));
  };
  src.connect(node); node.connect(gain); gain.connect(_ptt.ac.destination);
  _ptt.stream=stream; _ptt.src=src; _ptt.node=node; _ptt.gain=gain;
  return stream;
}
function _pttPushFloat(f32){
  const inRate=(_ptt.ac&&_ptt.ac.sampleRate)||48000;
  const step=inRate/16000;
  let buf;
  if(_ptt.left&&_ptt.left.length){
    buf=new Float32Array(_ptt.left.length+f32.length);
    buf.set(_ptt.left); buf.set(f32,_ptt.left.length);
  }else buf=f32;
  let pos=_ptt.pos||0;
  const out=[];
  while(pos+1<buf.length){
    const i=Math.floor(pos), fr=pos-i;
    out.push(buf[i]*(1-fr)+buf[i+1]*fr);
    pos+=step;
  }
  const keepFrom=Math.min(buf.length,Math.floor(pos));
  _ptt.left=buf.slice(keepFrom);
  _ptt.pos=pos-keepFrom;
  if(!out.length) return;
  for(let k=0;k<out.length;k++){
    let v=out[k]; if(v>1) v=1; else if(v<-1) v=-1;
    _ptt.acc.push((v*32767)|0);
    if(_ptt.acc.length>=320){
      const frame=new Int16Array(320);
      for(let i=0;i<320;i++) frame[i]=_ptt.acc[i];
      _ptt.acc.splice(0,320);
      if(_ptt.on&&_ptt.ws&&_ptt.ws.readyState===1){
        try{ _ptt.ws.send(frame.buffer); }catch(e){}
      }
    }
  }
}
function _pttOnFinal(text){
  clearTimeout(_ptt.finalTimer);
  if(!text){
    if(!_ptt.down){ _pttHud('没听清，再说一次',true); setTimeout(function(){ if(!_ptt.down) _pttHud('',false); },1500); }
    return;
  }
  const inp=document.getElementById('input');
  if(inp){
    const cur=inp.value||'';
    inp.value=cur+text;
    try{ inp.dispatchEvent(new Event('input',{bubbles:true})); }catch(e){}
    inp.focus();
    try{ inp.setSelectionRange(inp.value.length,inp.value.length); }catch(e){}
  }
  _pttHud('已转文字：'+_pttEsc(text),true);
  setTimeout(function(){ if(!_ptt.down) _pttHud('',false); },1300);
}
async function pttDown(e){
  if(e){
    if(e.button!==undefined && e.button!==0 && e.pointerType!=='touch') return;
    try{ e.preventDefault(); }catch(_){}
    if(e.pointerId!==undefined){
      _ptt.pressId=e.pointerId;
      try{ const b=document.getElementById('pttBtn'); if(b&&b.setPointerCapture) b.setPointerCapture(e.pointerId); }catch(_){}
    }
  }
  if(_ptt.down||_ptt.starting) return;
  _ptt.down=true; _ptt.acc=[]; _ptt.left=null; _ptt.pos=0;
  const btn=document.getElementById('pttBtn'); if(btn) btn.classList.add('rec');
  _pttHud('<span class="ptt-rec-dot"></span>正在准备麦克风…',true);
  _ptt.starting=true;
  try{
    if(!(window.pywebview&&window.pywebview.api&&window.pywebview.api.voice_call_ensure)) throw new Error('需要在桌面应用里使用');
    const svc=await window.pywebview.api.voice_call_ensure();
    if(!svc||!svc.ok) throw new Error('语音服务没起来：'+((svc&&svc.error)||'未知'));
    if(!_ptt.down) return;
    const ok=await _pttConnect();
    if(!ok) throw new Error('连不上语音服务 19400');
    if(!_ptt.down) return;
    await _pttEnsureMic();
    if(!_ptt.down) return;
    if(!_ptt.ws||_ptt.ws.readyState!==1) throw new Error('语音连接已断开');
    _ptt.ws.send(JSON.stringify({type:'start',mode:'ptt',asr_only:true}));
    _ptt.on=true; _ptt.starting=false;
    _pttHud('<span class="ptt-rec-dot"></span>正在听…<span class="ptt-tip">松手转文字</span>',true);
  }catch(err){
    _ptt.starting=false; _ptt.down=false; _ptt.on=false;
    if(btn) btn.classList.remove('rec');
    _pttHud(_pttEsc('按住说话不可用：'+((err&&err.message)||err)),true);
    setTimeout(function(){ if(!_ptt.down) _pttHud('',false); },2400);
  }
}
function pttUp(e){
  if(e){ try{ e.preventDefault(); }catch(_){} }
  if(!_ptt.down&&!_ptt.on&&!_ptt.starting) return;
  const wasOn=_ptt.on;
  _ptt.down=false; _ptt.on=false; _ptt.starting=false;
  const btn=document.getElementById('pttBtn'); if(btn) btn.classList.remove('rec');
  if(wasOn && _ptt.ws && _ptt.ws.readyState===1){
    try{ _ptt.ws.send(JSON.stringify({type:'stop'})); }catch(err){}
    _pttHud('识别中…',true);
    clearTimeout(_ptt.finalTimer);
    _ptt.finalTimer=setTimeout(function(){
      _pttHud('识别超时，再试一次',true);
      setTimeout(function(){ _pttHud('',false); },1500);
    },6000);
  }else{
    _pttHud('',false);
  }
}
function pttLeave(e){
  if(e && e.pointerType==='touch') return; // 触屏抬指可能滑出按钮，交给 pointerup/cancel
  if(_ptt.down||_ptt.on) pttUp(e);
}
async function openSummary(){
  const mask=document.getElementById('sumMask'),dr=document.getElementById('sumDrawer');
  if(!mask||!dr)return;
  applySumMode();
  mask.classList.add('show');dr.classList.add('show');
  await loadSummary();
}
function closeSummary(){
  const mask=document.getElementById('sumMask'),dr=document.getElementById('sumDrawer');
  if(mask)mask.classList.remove('show');if(dr)dr.classList.remove('show');
}
// 「查看更多」：超过 limit 行就先折叠，按钮挂在段的末尾（图片网格要把按钮挂在网格外面）
function sumWithMore(btnHost,rows,limit){
  if(!rows||rows.length<=limit)return;
  const hidden=rows.slice(limit);
  hidden.forEach(r=>r.classList.add('sm-extra'));
  const btn=sumEl('div','sm-more','查看更多（+'+(rows.length-limit)+'）');
  let open=false;
  btn.onclick=()=>{
    open=!open;
    hidden.forEach(r=>r.classList.toggle('on',open));
    btn.textContent=open?'收起':('查看更多（+'+hidden.length+'）');
  };
  btnHost.appendChild(btn);
}
async function loadSummary(){
  const host=document.getElementById('sumBody');if(!host)return;
  host.innerHTML='';
  const s=collectSummary();
  const cur=currentId?chats.find(c=>String(c.id)===String(currentId)):null;
  const proj=cur&&cur.projId?projOf(cur.projId):null;
  const sub=document.getElementById('sumSub');
  if(sub)sub.textContent=[proj?('📁 '+proj.title):'',(cur&&cur.title)||'当前对话'].filter(Boolean).join(' · ');
  // 产物路径是从工具输出文本里正则捞的，未必真存在；先问后端在不在，不在的不渲染成可点行
  let prods=s.products,gone=0;
  if(prods.length){
    try{
      const flags=await Promise.all(prods.map(p=>Promise.resolve(window.pywebview.api.path_exists(p.path)).catch(()=>true)));
      prods=prods.filter((p,i)=>flags[i]!==false);
      gone=s.products.length-prods.length;
    }catch(e){}
  }
  // 1) 相关记忆（第 145 块：按类型展示；第 150 块：按这段对话截断，和真正注入给模型的完全一致）
  // 以前这里是把 memory.json 里 13 条全列出来，于是寒暄类的「情绪陪伴」对话也顶着
  // 「Revit 二次开发」「湛江烂尾楼」，跟注入侧根本不是一回事。现在直接复用 memSelect。
  let memRaw=null,mem=[];
  try{memRaw=await window.pywebview.api.load_memory();mem=(memRaw&&memRaw.items)||[]}catch(e){}
  let pick=null;
  if(mem.length){
    try{
      const P=window.__dfyPrompt;
      if(P&&typeof P.memSelect==='function'){
        const ua=msgs.filter(m=>m.role==='user'||m.role==='assistant');
        const lastUser=ua.filter(m=>m.role==='user').slice(-1)[0];
        const q=String((lastUser&&lastUser.content)||'');
        // 只取到"最后一条用户消息"为止：memSelect 里的首轮判定看消息条数，
        // 而这一句之后模型又回了一条，整段 msgs 会让 turns 从 1 变 2，
        // 阈值从 0.42 悄悄放宽到 0.32——单轮对话（情绪陪伴、BIM报价这种）就会显示
        // 比当初真正注入的多几条。截断后是"以这句为结尾的那次发送"，才对得上。
        let cut=-1;
        for(let i=ua.length-1;i>=0;i--){if(ua[i].role==='user'){cut=i;break}}
        const ctxMsgs=cut>=0?ua.slice(0,cut+1):ua;
        pick=await P.memSelect(memRaw,{
          api:window.pywebview.api,text:q,ctxText:q,msgs:ctxMsgs,
          projId:(typeof currentProjId==='function')?currentProjId():'',
          mode:(typeof currentMode==='function')?currentMode():'',
          dsh:(typeof window.__dfyInDsh==='function'&&window.__dfyInDsh())
        });
      }
    }catch(e){}
  }
  // 模块没加载/算挂了：退回「画像+偏好」，至少不是把全部记忆糊上去
  if(!pick&&mem.length){
    pick={profile:mem.filter(x=>x.kind==='profile'),pref:mem.filter(x=>x.kind==='pref'),project:[],fact:[],pin:[]};
  }
  // 展示顺序和注入顺序相反：注入按「画像→偏好→项目→旧事」铺背景，读起来顺；
  // 但面板是给人「核对这段对话用到了什么」的，最该先看到的是用户特意交代的、以及这段对话真正命中的旧事，
  // 画像偏好每段对话都一样，放最后、被「查看更多」折叠掉才合理。
  const picked=pick?[].concat(pick.pin||[],pick.project||[],pick.fact||[],pick.profile||[],pick.pref||[]):[];
  const memBody=sumSec(host,'相关记忆',picked.length||null);
  if(picked.length){
    const rows=picked.map(it=>{
      const r=sumEl('div','sm-line','· '+it.text);
      if(it.pin){const pk=sumEl('span','sm-mtag sm-pin','★ 特意记');r.prepend(pk)}
      if(it.kind&&it.kind!=='fact'){const tg=sumEl('span','sm-mtag',String(MEM_KIND_LABEL[it.kind]||it.kind).split('（')[0]);r.prepend(tg)}
      // 权重摆在右边：这一条凭什么进来、凭什么排前面，一眼能对账
      if(typeof it.w==='number'){
        const w=sumEl('span','sm-w',it.w.toFixed(2));
        w.title='权重 = 类型基础分 + 特意记的加成 + 本轮相关度，事实类再乘时间衰减（每 90 天 ×0.7，最低 0.25）；越高越靠前';
        r.appendChild(w);
      }
      r.style.cursor='pointer';r.title='点击管理记忆';
      r.onclick=function(){try{showMemory()}catch(e){}};
      memBody.appendChild(r);return r;
    });
    sumWithMore(memBody,rows,5);
    const pinN=(pick&&pick.pin&&pick.pin.length)||0;
    const D2=(window.__dfyPrompt&&window.__dfyPrompt.memDecay)||null;
    const oldN=D2?picked.filter(x=>x.kind==='fact'&&!x.pin&&D2(x)<1).length:0;
    const arr=picked.filter(x=>typeof x.w==='number').map(x=>x.w);
    const tail=(mem.length>picked.length?('共 '+mem.length+' 条长期记忆，这段对话用得上 '+picked.length+' 条'):
      ('这段对话用上了全部 '+picked.length+' 条长期记忆'))
      +(arr.length?('，权重 '+Math.min.apply(null,arr).toFixed(2)+' ~ '+Math.max.apply(null,arr).toFixed(2)):'')
      +(pinN?('；其中 '+pinN+' 条是你特意让它记住的，任何对话都带'):'')
      +(oldN?('；其中 '+oldN+' 条是旧事，已按时间打折'):'')
      +'（和真正发给模型的一致）';
    memBody.appendChild(sumEl('div','sm-empty',tail));
  }
  else sumEmpty(memBody,mem.length?'这段对话没有要用到的长期记忆':'还没有长期记忆，多聊几句它就会记住你');
  // 2) 对话产物
  const pBody=sumSec(host,'对话产物',prods.length||null);
  if(prods.length){
    const rows=prods.map(p=>{
      const row=sumEl('div','sm-file');
      row.appendChild(sumEl('span','sf-ic','📄'));
      row.appendChild(sumEl('span','sf-n',p.name));
      row.appendChild(sumEl('span','sf-p',String(p.path).replace(/[\\/][^\\/]+$/,'')));
      row.title=p.path+'（点击用系统默认程序打开）';
      row.onclick=()=>{try{window.pywebview.api.open_folder(p.path)}catch(e){}};
      pBody.appendChild(row);return row;
    });
    sumWithMore(pBody,rows,5);
    if(gone)pBody.appendChild(sumEl('div','sm-empty','另有 '+gone+' 个路径在磁盘上已经找不到了，已隐藏'));
  }
  else sumEmpty(pBody,gone?('这段对话产出的 '+gone+' 个路径都已不存在'):'这段对话还没有产出文件');
  // 3) 对话资源
  const aBody=sumSec(host,'对话资源',s.assets.length||null);
  if(s.assets.length){
    const g=sumEl('div','sm-grid');aBody.appendChild(g);
    const rows=s.assets.map(a=>{
      const img=sumEl('img','sm-img');
      img.src=/^data:/.test(a.path)?a.path:('file:///'+String(a.path).replace(/\\/g,'/'));
      img.title=a.name;
      img.onclick=()=>{try{showLightbox(img.src)}catch(e){}};
      g.appendChild(img);return img;
    });
    sumWithMore(aBody,rows,12);
  }else sumEmpty(aBody,'这段对话没有图片或附件');
  // 4) 后台任务
  const tBody=sumSec(host,'后台任务',s.tasks.length||null);
  if(s.tasks.length){
    const rows=s.tasks.map(t=>{const r=sumEl('div','sm-task',t.name+' · '+t.text);tBody.appendChild(r);return r});
    sumWithMore(tBody,rows,4);
  }
  else sumEmpty(tBody,'这段对话没有跑过代码或工作区任务');
  // 5) 技能（本次用到的工具）
  const kBody=sumSec(host,'技能',s.skills.length||null);
  if(s.skills.length)s.skills.forEach(k=>{
    const c=sumEl('span','sm-chip',k.name+(k.count>1?(' ×'+k.count):''));
    kBody.appendChild(c);
  });
  else sumEmpty(kBody,'这段对话还没调用过工具');
}
// ---- 支线对话（第 131 块）----
// 目的：长对话里换个方向深挖时，复制一份上下文出去单独聊，主线上下文不被改，记忆漂移最小。
// 支线只带自己的 msgs，父会话（parentId）、根会话（rootId）、分叉时长度（branchAt）记在字段里。
function newBranch(){
  if(!msgs.length){alert('当前对话还没有内容，先聊几句再开支线');return}
  const cur=currentId?chats.find(c=>c.id===currentId):null;
  const id=Date.now();
  const copy=JSON.parse(JSON.stringify(msgs));
  const title=(((cur&&cur.title)||'新对话').replace(/ · 支线\d*$/,'')+' · 支线').slice(0,40);
  chats.unshift({id:id,title:title,msgs:copy,parentId:cur?cur.id:null,rootId:cur?(cur.rootId||cur.id):id,branchAt:copy.length,ts:Date.now()});
  currentId=id;
  saveChats();render();renderList();
  addSysMsg('[支线] 已开一条支线（'+(copy.length)+' 条消息的上下文），从这里往下聊不会改到原对话');
}
function branchFrom(i,e){
  if(e)e.stopPropagation();
  const c=chats[i];if(!c)return;
  if(!c.msgs||!c.msgs.length){alert('这条对话还没有内容，分不出支线');return}
  const at=c.msgs.length;
  const id=Date.now();
  const copy=JSON.parse(JSON.stringify(c.msgs));
  const title=(((c.title||'新对话').replace(/ · 支线\d*$/,''))+' · 支线').slice(0,40);
  chats.unshift({id:id,title:title,msgs:copy,parentId:c.id,rootId:c.rootId||c.id,branchAt:at,ts:Date.now()});
  msgs=JSON.parse(JSON.stringify(copy));currentId=id;
  saveChats();render();renderList();
  addSysMsg('[支线] 已从「'+(c.title||'对话')+'」分出支线，带上 '+at+' 条消息');
}
function loadChat(id){const c=chats.find(x=>x.id===id);if(!c)return;msgs=JSON.parse(JSON.stringify(c.msgs));currentId=id;pendingMode=c.mode||'';try{if(window.__dfyMsgAct&&window.__dfyMsgAct.clearQuote)window.__dfyMsgAct.clearQuote()}catch(e){}if(window.__dfyWork&&window.__dfyWork.sync)window.__dfyWork.sync(c);render();renderList()}
function delChat(i,e){e.stopPropagation();const c=chats[i];if(!c)return;if(c.isMain){alert('主对话不能删除');return}const cid=c.id;chats.splice(i,1);
  // 删父不删子：支线提成顶层，别让它变成看不见的孤儿
  chats.forEach(x=>{if(x.parentId&&String(x.parentId)===String(cid)){x.parentId=null;x.rootId=x.id}});
  try{window.pywebview.api.delete_chat_disk(cid)}catch(err){}saveChats();renderList()}
async function renameChat(i,e){
  if(e)e.stopPropagation();
  const c=chats[i];if(!c)return;
  const t=await dfyDialog({title:'重命名对话',value:c.title,placeholder:'对话名称',maxLength:40,okText:'保存'});
  if(t&&t.trim()){c.title=t.trim().slice(0,40);saveChats();renderList()}
}
function toggleFav(i,e){e.stopPropagation();chats[i].fav=!chats[i].fav;saveChats();renderList()}
function saveCurrentChat(){
  if(msgs.filter(m=>m.role==='user').length===0){
    // 删消息可能把最后一条用户消息删掉：不能直接 return，否则删除结果写不回磁盘
    if(currentId){
      const c=chats.find(x=>x.id===currentId);if(c)c.msgs=JSON.parse(JSON.stringify(msgs));
      saveChats();renderList();return;
    }
    if(!msgs.length){saveChats();renderList();return;}
    // 角色卡开场白：还没有用户消息，但已有 assistant 开场白，也要落成一条会话
    const fa=msgs.find(m=>m.role==='assistant'&&String(m.content||'').trim());
    const gt=((fa&&String(fa.content||''))||'新对话').replace(/\s+/g,' ').trim().slice(0,24)||'新对话';
    currentId=Date.now();
    chats.unshift({id:currentId,title:gt,msgs:JSON.parse(JSON.stringify(msgs)),projId:pendingProjId||undefined,mode:pendingMode||undefined});
    pendingProjId=null;
    saveChats();renderList();return;
  }
  const fu=msgs.find(m=>m.role==='user');
  const title=(fu?((fu.content||'').trim()||('表情包 · '+(fu.stickerName||'图'))):'新对话').slice(0,24);
  if(currentId){const c=chats.find(x=>x.id===currentId);if(c)c.msgs=JSON.parse(JSON.stringify(msgs))}
  else{currentId=Date.now();chats.unshift({id:currentId,title:title,msgs:JSON.parse(JSON.stringify(msgs)),projId:pendingProjId||undefined,mode:pendingMode||undefined})}
  pendingProjId=null;
  saveChats();renderList();
  // 支线不改名：保持「父标题 · 支线」，不然分叉关系一眼看不出来
  const cur=currentId?chats.find(x=>x.id===currentId):null;
  if(cur&&cur.parentId)return;
  const firstUser=msgs.find(m=>m.role==='user')?.content||'';
  if(firstUser.length>10){window.pywebview.api.gen_title(firstUser,MODEL).then(t=>{if(t&&chats.find(x=>x.id===currentId)){chats.find(x=>x.id===currentId).title=t;saveChats();renderList()}}).catch(()=>{})}
}
function toggleSidebar(){document.getElementById('sidebar').classList.toggle('collapsed')}
// 生成中/空闲 的按钮切换。以前只切 .box 里那个 ■，一旦那格被挤掉或状态没归位，
// 用户就完全没有可点的停止入口了；现在同时管输入框里的 ■ 和悬浮颗，并且把
// busy 状态写到 body 上，CSS 也能跟着变。
// 另外把悬浮颗借给别的模块用（工作模式的任务、DSH 工作区）：它们自己管 busy，
// 通过 __dfyStopShow(true, fn) 借走停止件，停止件点下去先执行它们的 fn。
window.__dfyStopHook=null;
window.__dfyStopShow=function(on,fn){
  window.__dfyStopHook=(on&&typeof fn==='function')?fn:null;
  const s=document.getElementById('stopBtn'),b=document.getElementById('sendBtn'),f=document.getElementById('stopFloat');
  const show=!!(busy||window.__dfyStopHook);
  if(s)s.style.display=show?'':'none';
  if(b)b.style.display=show?'none':'';
  if(f)f.style.display=show?'flex':'none';
  document.body.classList.toggle('dfy-generating',show);
};
function toggleBtn(){
  const s=document.getElementById('stopBtn'),b=document.getElementById('sendBtn'),f=document.getElementById('stopFloat');
  const show=!!(busy||window.__dfyStopHook);
  if(s)s.style.display=show?'':'none';
  if(b)b.style.display=show?'none':'';
  if(f)f.style.display=show?'flex':'none';
  document.body.classList.toggle('dfy-generating',show);
}
function stopGen(){
  // 停止是最高权限：先让借走停止件的模块（工作模式/DSH 工作区）立刻停自己的窗口，
  // 同时继续停掉当前窗口的主对话生成，不能因为借件模块存在就提前 return。
  const hook=window.__dfyStopHook;
  if(typeof hook==='function'){
    try{hook()}catch(e){console.warn('[dfy] 停止回调失败',e)}
  }
  const wasBusy=!!busy;
  try{if(abortCtrl)abortCtrl.abort()}catch(e){}
  // 后端 agent 循环跑在 Python 侧，abort 信号到不了那儿，得单独喊一声
  try{if(window.__DFY_AGENT_ON&&window.pywebview&&window.pywebview.api.agent_cancel)window.pywebview.api.agent_cancel()}catch(e){}
  // 工作模式（看屏幕那套）是前端 for 循环，靠 wbStop 才真正断；不置位的话点了也继续跑
  try{if(wbOn){wbStop=true;window.pywebview.api.wb_cancel()}}catch(e){}
  // 界面先解锁：后端到底停没停都不该让按钮永远卡在「生成中」，否则用户无路可走
  if(wasBusy){
    busy=false;
    try{
      const a=msgs[msgs.length-1];
      if(a&&a.role==='assistant'&&a.pending){
        a.pending=false;
        a.content=(a.content||'')+(a.content?'\n\n':'')+'*[已停止]*';
        render();saveCurrentChat();
      }
    }catch(e){}
  }
  try{toggleBtn()}catch(e){}
}
// Esc 也能停：键盘比鼠标快，尤其在长文生成/工作模式任务跑的时候
document.addEventListener('keydown',function(e){
  if(e.key==='Escape'&&(busy||window.__dfyStopHook)){e.preventDefault();stopGen();}
},true);
let themeMode='auto';
function applyTheme(){
  document.body.dataset.theme=window.__dfySettings.themeResolve(themeMode,
    window.matchMedia('(prefers-color-scheme: dark)').matches);
  return;
}
// ---- DSH 模式：独立全屏框架，正常模式的 DOM 完全不动 ----
var dshMode=false;
// 别的模块（agentEvents/dfchat）判断不了这个局部变量，给个只读入口
window.__dfyInDsh=function(){return !!dshMode};
var _dfView='installed';
var _dfList=[];
var _dfMk={q:'',cat:'all',page:0,size:24,sort:'stars',total:0,cats:[],timer:null};
function _dfApi(){return (window.pywebview&&window.pywebview.api)||null}
// —— DSH 聊天模块（src/modules/dfchat.ts）的宿主 ——
// chats / MODEL / MODELS / API / CTX_LIMIT 都是本文件里的 let/const，不是 window 属性，
// 只能在这里以访问器形式递出去；模块拿不到宿主就自动退回下面这些老实现。
try{window.__dfyCurrentModel=function(){return MODEL}}catch(e){}
try{
  window.__dfyDfHost={
    esc:function(s){return pgEsc(s)},
    api:_dfApi,
    chats:function(){return chats},
    model:function(){return MODEL},
    setModel:function(m){MODEL=m},
    models:function(){return MODELS},
    apiBase:function(){return API},
    ctxLimit:function(){return CTX_LIMIT},
    refreshList:function(){_dfFillChats()},
    state:function(){return _dfChat},
    parseStream:function(res,hooks,t0){
      var C=window.__dfyChat;
      if(C&&typeof C.parseStream==='function')return C.parseStream(res,hooks,t0);
      // chat 模块不在：自己按最简 NDJSON 解一遍，形状和 parseStream 对齐
      return (async function(){
        var reader=res.body.getReader(),dec=new TextDecoder(),buf='',all='';
        while(true){
          var c=await reader.read();if(c.done)break;
          buf+=dec.decode(c.value,{stream:true});
          var ls=buf.split('\n');buf=ls.pop();
          for(var i=0;i<ls.length;i++){
            if(!ls[i].trim())continue;
            try{var j=JSON.parse(ls[i]);
              if(j.message&&j.message.content){all+=j.message.content;if(hooks&&hooks.onDelta)hooks.onDelta(j.message.content)}
            }catch(e){}
          }
        }
        return {content:all,error:null};
      })();
    }
  };
}catch(e){}
function _dfWait(ms){return new Promise(function(r){setTimeout(r,ms)})}
function toggleDshMode(){if(dshMode)dshExit();else dshEnter(false)}
async function dshEnter(silent){
  if(dshMode)return;
  var c=document.getElementById('dshCurtain');
  if(!silent){
    var t0=document.getElementById('dfCurtainT');
    if(t0)t0.textContent='正在打开插件宿主…';
    if(c)c.classList.add('on');
    await _dfWait(2000);   // 按你说的：顿两秒再把框架摆出来
  }
  dshMode=true;
  var b=document.getElementById('dshBtn');if(b)b.classList.add('on');
  _dfFillChats();
  var f=document.getElementById('dshFrame');if(f)f.classList.add('on');
  if(c)c.classList.remove('on');
  dshGo('installed');
  try{if(_dfApi())_dfApi().save_setting('dshMode','1')}catch(e){}
}
async function dshExit(){
  if(!dshMode)return;
  var c=document.getElementById('dshCurtain');
  var t0=document.getElementById('dfCurtainT');
  if(t0)t0.textContent='正在回到大肥鱼…';
  if(c)c.classList.add('on');
  await _dfWait(900);
  var f=document.getElementById('dshFrame');if(f)f.classList.remove('on');
  if(c)c.classList.remove('on');
  dshMode=false;
  var b=document.getElementById('dshBtn');if(b)b.classList.remove('on');
  try{if(_dfApi())_dfApi().save_setting('dshMode','0')}catch(e){}
}
function _dfFillChats(){
  var box=document.getElementById('dfChatList');if(!box)return;
  var arr=[];
  try{arr=(typeof chats!=='undefined'&&Array.isArray(chats))?chats:[]}catch(e){arr=[]}
  var M=window.__dfyDfChat;
  box.innerHTML=M.listHtml(arr,pgEsc,_dfChat.id);
  Array.prototype.forEach.call(box.querySelectorAll('.df-navrow'),function(r,i){
    var ch=arr[i];if(!ch)return;
    r.onclick=function(){dshOpenChat(ch.id)};
  });
  return;
}
function dshGo(v){
  _dfView=v;
  document.querySelectorAll('#dshFrame .df-navrow[data-view]').forEach(function(el){el.classList.toggle('on',el.dataset.view===v)});
  document.querySelectorAll('#dfTabs .df-tab').forEach(function(el){el.classList.toggle('on',el.dataset.view===v)});
  var tabs=document.getElementById('dfTabs'),body=document.getElementById('dfBody'),cv=document.getElementById('dfChatView');
  var inChat=(v==='chat');
  if(tabs)tabs.style.display=(v==='forge'||inChat)?'none':'flex';
  if(body)body.style.display=inChat?'none':'block';
  if(cv)cv.style.display=inChat?'flex':'none';
  var title=document.getElementById('dfTitle'),intro=document.getElementById('dfIntro');
  if(v==='installed'){if(title)title.textContent='插件';if(intro)intro.textContent='安装、启用和配置插件';_dfEnsureList()}
  else if(v==='market'){if(title)title.textContent='插件市场';if(intro)intro.textContent='从官方目录发现插件';_dfRenderMarket()}
  else if(v==='forge'){if(title)title.textContent='写插件';if(intro)intro.textContent='让大肥鱼按契约生成一个新插件';forgeOpen()}
  else if(v==='chat'){
    if(title)title.textContent=(_dfChat&&_dfChat.id)?'聊天':'开始聊天';
    if(intro)intro.textContent='与主程序共用同一份会话数据';
    if(!_dfChat.id){dshRenderEmpty();return}
    dshChatRender();
  }
}
// ---- 框架内聊天 ----
var _dfChat={id:null,msgs:[]};
var _dfBusy=false;
function dshNewChat(){
  var M=window.__dfyDfChat;
  M.newChat();dshGo('chat');_dfFillChats();
  var _i=document.getElementById('dfChatInput');if(_i)try{_i.focus()}catch(e){}
  return;
}
function dshOpenChat(id){
  var M=window.__dfyDfChat;
  if(!M.openChat(id))return;
  dshGo('chat');_dfFillChats();return;
}
function dshRenderEmpty(){
  var M=window.__dfyDfChat;
  if(M&&typeof M.renderEmpty==='function'&&!M.legacyOn()){M.renderEmpty();return;}
  var box=document.getElementById('dfChatMsgs');if(!box)return;
  box.innerHTML='<div class="df-chat-empty"><span class="big">🐟</span>选一个会话，或者点侧栏「＋ 新对话」<br>这里的聊天和主程序共用同一份会话数据</div>';
}
function dshChatRender(){
  var M=window.__dfyDfChat;
  M.paint(document.getElementById('dfChatMsgs'),_dfChat.msgs);return;
}
function _dfMsgEl(m){
  var M=window.__dfyDfChat;
  if(M&&typeof M.msgEl==='function'&&!M.legacyOn())return M.msgEl(m);
  var wrap=document.createElement('div');
  wrap.className='df-msg '+(m.role==='user'?'u':'a');
  var av=document.createElement('div');av.className='df-avatar';
  av.textContent=m.role==='user'?'🧑':'🐟';
  var b=document.createElement('div');
  var bub=document.createElement('div');bub.className='df-bubble';
  bub.textContent=m.content;
  b.appendChild(bub);
  if(m.ts){var tm=document.createElement('div');tm.className='df-msg-time';
    var d=new Date(m.ts);tm.textContent=('0'+d.getHours()).slice(-2)+':'+('0'+d.getMinutes()).slice(-2);
    b.appendChild(tm);}
  wrap.appendChild(av);wrap.appendChild(b);
  return wrap;
}
function dshChatSend(){
  if(_dfcBusy())return;
  var inp=document.getElementById('dfChatInput');
  var text=(inp.value||'').trim();
  if(!text)return;
  if(!_dfChat.id)dshNewChat();
  inp.value='';
  dshChatRun(text);
}
// DSH 聊天的"忙"状态：使用模块时看模块的，回退时看老的
function _dfcBusy(){
  var M=window.__dfyDfChat;
  if(M&&typeof M.isBusy==='function'&&!M.legacyOn())return M.isBusy();
  return _dfBusy;
}
async function dshChatRun(text){
  var M=window.__dfyDfChat;
  if(M&&typeof M.run==='function'&&!M.legacyOn()){await M.run(text);return;}
  var box=document.getElementById('dfChatMsgs');
  var um={role:'user',content:text,ts:Date.now()};
  _dfChat.msgs.push(um);
  box.appendChild(_dfMsgEl(um));
  var ai={role:'assistant',content:'',ts:Date.now(),pending:true};
  _dfChat.msgs.push(ai);
  var aw=document.createElement('div');aw.className='df-msg a';
  aw.innerHTML='<div class="df-avatar">🐟</div><div><div class="df-bubble"><span class="df-typing"><i></i><i></i><i></i></span></div></div>';
  box.appendChild(aw);box.scrollTop=box.scrollHeight;
  _dfBusy=true;
  var sendBtn=document.querySelector('.df-send');if(sendBtn)sendBtn.disabled=true;
  var sys='你是大肥鱼AI，运行在用户本地。像微信聊天一样回：一两句口语，不分行、不啰嗦、不主动提时间。';
  var hist=_dfChat.msgs.filter(function(m){return m!==ai}).map(function(m){return {role:m.role,content:m.content}});
  var body0={model:MODEL,messages:[{role:'system',content:sys}].concat(hist),
    stream:true,options:{num_ctx:CTX_LIMIT,temperature:0.8}};
  try{
    if(!MODELS.some(function(m){return m.id===MODEL})){MODEL=MODELS[0].id}
    var r=await fetch(API+'/api/chat',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body0)});
    if(!r.ok)throw new Error('HTTP '+r.status);
    var reader=r.body.getReader(),dec=new TextDecoder(),buf='';
    var bubEl=aw.querySelector('.df-bubble');
    while(true){
      var chunk=await reader.read();if(chunk.done)break;
      buf+=dec.decode(chunk.value,{stream:true});
      var lines=buf.split('\n');buf=lines.pop();
      for(var li=0;li<lines.length;li++){
        if(!lines[li].trim())continue;
        try{
          var j=JSON.parse(lines[li]);
          if(j.message&&j.message.content){ai.content+=j.message.content;
            bubEl.textContent=ai.content;box.scrollTop=box.scrollHeight}
        }catch(e){}
      }
    }
  }catch(e){ai.content='⚠️ 出错：'+e.message;
    var be=aw.querySelector('.df-bubble');if(be)be.textContent=ai.content}
  ai.pending=false;_dfBusy=false;if(sendBtn)sendBtn.disabled=false;
  dshChatPersist();
  // DSH 框架内的聊天是直连 /api/chat 的裸链路，不走 send() 也不走 agent——
  // 不在这里补一刀，工作任务里聊一整天记忆都是空的
  try{if(window.__dfyReflectOnce)window.__dfyReflectOnce('dsh',{chatId:_dfChat.id,msgs:_dfChat.msgs})}catch(e){}
}
function dshChatPersist(){
  var M=window.__dfyDfChat;
  if(M&&typeof M.persist==='function'&&!M.legacyOn()){M.persist();return;}
  try{
    var ch=chats.filter(function(c){return c.id===_dfChat.id})[0];
    if(!ch)return;
    ch.msgs=JSON.parse(JSON.stringify(_dfChat.msgs));
    ch.ts=Date.now();
    if((!ch.title||ch.title==='新对话')&&ch.msgs.length){
      var first=ch.msgs.filter(function(m){return m.role==='user'})[0];
      if(first)ch.title=first.content.slice(0,18);
    }
    window.pywebview.api.save_chats(chats);
    _dfFillChats();
  }catch(e){}
}
function dshRefresh(){
  if(_dfView==='installed')_dfLoadInstalled();
  else if(_dfView==='market')_dfRenderMarket();
}
function _dfEnsureList(){
  // 有缓存就直接渲染，不再往 Python 跑一趟（切 tab 来回点也不卡）
  if(_dfList&&_dfList.length)_dfRenderInstalled();else _dfLoadInstalled();
}
async function _dfLoadInstalled(){
  var api=_dfApi();
  try{_dfList=await api.plugin_list()}catch(e){_dfList=[]}
  if(_dfView==='installed')_dfRenderInstalled();
}
// 插件页 / 市场页已搬到 src/modules/plugins.ts，这里只递宿主、绑事件。
// 回退：window.__DFY_LEGACY_PLUGINS=true 或 localStorage.dfy_plugins_legacy='1'
function _plugHost(){
  return {esc:pgEsc, api:_dfApi,
          toast:function(m){if(typeof pgToast==='function')pgToast(m)},
          // 插件市场页的分类字典在 _dfMk.cats，不是老 hub 市场那份 _mk.cats
          catZh:function(id){return _catZh(id,_dfMk.cats)},
          reloadInstalled:_dfLoadInstalled};
}
function _plugOn(){
  var M=window.__dfyPlugins;
  return !!(M&&typeof M.renderInstalled==='function'&&!M.legacyOn());
}
function _dfRenderInstalled(){
  var body=document.getElementById('dfBody');if(!body)return;
  if(_plugOn()){window.__dfyPlugins.renderInstalled(body,_dfList||[],_plugHost());return;}
  var list=_dfList||[];
  if(!list.length){body.innerHTML='<div class="df-foot-note" style="padding:20px">没有读到插件，点刷新试试。</div>';return}
  body.innerHTML='';
  var groups=[['已开启',list.filter(function(p){return p.ok&&p.enabled})],
              ['已关闭',list.filter(function(p){return p.ok&&!p.enabled})],
              ['异常',list.filter(function(p){return !p.ok})]];
  var any=false;
  groups.forEach(function(g){
    if(!g[1].length)return;any=true;
    var h=document.createElement('div');h.className='df-sect';
    h.textContent=g[0]+'（'+g[1].length+'）';body.appendChild(h);
    g[1].forEach(function(p){body.appendChild(_dfRow(p))});
  });
  if(!any)body.innerHTML='<div class="df-foot-note" style="padding:20px">没有插件。</div>';
}
function _dfRow(p){
  if(_plugOn())return window.__dfyPlugins.rowEl(p,_plugHost());
  var r=document.createElement('div');r.className='df-row';
  r.innerHTML='<div class="df-tile">'+pgEsc(p.icon||'🧩')+'</div>'
    +'<div style="flex:1;min-width:0"><div class="df-t">'+pgEsc(p.name||p.id)+'</div>'
    +'<div class="df-d">'+pgEsc(p.desc||p.id||'')+'</div></div>'
    +'<div class="df-sw'+(p.enabled?' on':'')+'"></div>';
  var sw=r.querySelector('.df-sw');
  sw.onclick=function(){
    var want=!p.enabled;
    _dfApi().plugin_set_enabled(p.id,want).then(function(res){
      if(res&&res.ok){p.enabled=want;sw.classList.toggle('on',want);
        if(typeof pgToast==='function')pgToast(res.note||'已记录，重启生效')}
    }).catch(function(){});
  };
  return r;
}
// ---- DSH 框架里的市场 ----
async function _dfRenderMarket(){
  var body=document.getElementById('dfBody');if(!body)return;
  if(_plugOn()){
    body.innerHTML=window.__dfyPlugins.marketShell(_dfMk,pgEsc);
  }else{
    body.innerHTML='<div class="mk-bar">'
      +'<input class="mk-search" id="dfMkQ" placeholder="搜索插件，例如：通知、终端、记忆…" value="'+pgEsc(_dfMk.q)+'">'
      +'<select class="mk-sort" id="dfMkSort"><option value="stars">按星标</option><option value="downloads">按下载</option><option value="new">最新收录</option></select></div>'
      +'<div class="mk-chips" id="dfMkChips"><button class="mk-chip on" data-c="all">正在读取目录…</button></div>'
      +'<div class="mk-grid" id="dfMkGrid"></div><div class="mk-more" id="dfMkMore"></div>';
  }
  var qEl=document.getElementById('dfMkQ'),sortEl=document.getElementById('dfMkSort');
  if(sortEl)sortEl.value=_dfMk.sort;
  if(qEl)qEl.oninput=function(){clearTimeout(_dfMk.timer);_dfMk.timer=setTimeout(function(){_dfMk.q=qEl.value.trim();_dfMk.page=0;_dfMkLoad()},320)};
  if(sortEl)sortEl.onchange=function(){_dfMk.sort=sortEl.value;_dfMk.page=0;_dfMkLoad()};
  _dfMkCats();_dfMkLoad();
}
async function _dfMkCats(){
  try{
    if(window.__dfyMarket&&typeof window.__dfyMarket.loadCats==='function'){
      await window.__dfyMarket.loadCats(_dfApi(),_dfMk);
    }else{
    var st=await _dfApi().market_status();
    _dfMk.cats=await _dfApi().market_categories()||[];
    _dfMk.total=(st&&st.total)||0;
    }
    var box=document.getElementById('dfMkChips');if(!box)return;
    var html;
    if(_plugOn()) html=window.__dfyPlugins.catsHtml(_dfMk,_dfMk.cats,_dfMk.total,pgEsc);
    else{
    html='<button class="mk-chip'+(_dfMk.cat==='all'?' on':'')+'" data-c="all">全部'+(_dfMk.total?' ('+_dfMk.total+')':'')+'</button>';
    _dfMk.cats.forEach(function(c){html+='<button class="mk-chip'+(_dfMk.cat===c.id?' on':'')+'" data-c="'+pgEsc(c.id)+'">'+pgEsc(c.zh||c.id)+(c.count?' ('+c.count+')':'')+'</button>'});
    }
    box.innerHTML=html;
    box.querySelectorAll('.mk-chip').forEach(function(b){b.onclick=function(){_dfMk.cat=b.dataset.c;_dfMk.page=0;_dfMkCats();_dfMkLoad()}});
  }catch(e){}
}
async function _dfMkLoad(){
  var grid=document.getElementById('dfMkGrid');if(!grid)return;
  var api=_dfApi();
  try{
    if(window.__dfyMarket&&typeof window.__dfyMarket.search==='function'){
      var rr=await window.__dfyMarket.search(api,_dfMk);
      if(!rr.ok){grid.innerHTML='<div class="df-foot-note" style="padding:20px">目录读不到：'+pgEsc((rr.raw&&rr.raw.error)||'联网失败')+'</div>';return}
      var r2={rows:rr.rows,total:rr.total};
      if(!r2.rows.length){grid.innerHTML='<div class="df-foot-note" style="padding:20px">没找到匹配的插件。</div>';return}
      if(_dfMk.page===0)grid.innerHTML='';
      var f2=document.createDocumentFragment();
      r2.rows.forEach(function(p){f2.appendChild(_dfMkCard(p))});
      grid.appendChild(f2);
      var more2=document.getElementById('dfMkMore');
      if(more2){
        var shown2=Math.min((_dfMk.page+1)*_dfMk.size,_dfMk.total);
        more2.innerHTML=_plugOn()?window.__dfyPlugins.moreHtml(shown2,_dfMk.total)
          :(shown2<_dfMk.total?'<button class="df-tab" onclick="_dfMkNext()">加载更多（已显示 '+shown2+' / '+_dfMk.total+'）</button>':'<div class="df-foot-note">共 '+_dfMk.total+' 个插件</div>');
      }
      return;
    }
    var r=await api.market_search(_dfMk.q,_dfMk.cat,_dfMk.page,_dfMk.size,_dfMk.sort);
    if(!r||r.ok===false){grid.innerHTML='<div class="df-foot-note" style="padding:20px">目录读不到：'+pgEsc((r&&r.error)||'联网失败')+'</div>';return}
    var rows=r.rows||[];
    _dfMk.total=r.total||0;
    if(_dfMk.page===0)grid.innerHTML='';
    if(!rows.length){grid.innerHTML='<div class="df-foot-note" style="padding:20px">没找到匹配的插件。</div>';return}
    var frag=document.createDocumentFragment();   // 一次性插进去，避免 24 次布局抖动
    rows.forEach(function(p){frag.appendChild(_dfMkCard(p))});
    grid.appendChild(frag);
    var more=document.getElementById('dfMkMore');
    if(more){
      var shown=Math.min((_dfMk.page+1)*_dfMk.size,_dfMk.total);
      more.innerHTML=_plugOn()?window.__dfyPlugins.moreHtml(shown,_dfMk.total)
        :(shown<_dfMk.total?'<button class="df-tab" onclick="_dfMkNext()">加载更多（已显示 '+shown+' / '+_dfMk.total+'）</button>':'<div class="df-foot-note">共 '+_dfMk.total+' 个插件</div>');
    }
  }catch(e){grid.innerHTML='<div class="df-foot-note" style="padding:20px">市场读取失败：'+pgEsc(String(e))+'</div>'}
}
function _dfMkNext(){_dfMk.page++;_dfMkLoad()}
function _dfMkCard(p){
  if(_plugOn())return window.__dfyPlugins.cardEl(p,_plugHost());
  var c=document.createElement('div');c.className='mk-card';
  var nm=p.name||p.npm||'未命名';
  var meta=[p.owner,p.version?('v'+p.version):'',p.stars?('★ '+p.stars):''].filter(Boolean).join(' · ');
  c.innerHTML='<div style="display:flex;align-items:center;gap:10px"><div class="df-tile">🧩</div>'
    +'<div style="min-width:0"><div class="df-t">'+pgEsc(nm)+'</div><div class="mk-meta">'+pgEsc(meta)+'</div></div></div>'
    +'<div class="mk-desc">'+pgEsc(p.desc||'（这个插件没写描述）')+'</div>'
    +'<div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap"><span class="mk-tag">'+pgEsc(_catZh(p.category,_dfMk.cats))+'</span>'
    +'<button class="mk-install'+(p.installed?' done':'')+'">'+(p.installed?'已安装':'安装')+'</button></div>';
  var btn=c.querySelector('.mk-install');
  btn.onclick=function(){
    if(btn.classList.contains('done'))return;
    var spec=p.npm||p.name;
    btn.textContent='安装中…';btn.disabled=true;
    _dfApi().market_install(spec).then(function(r){
      if(r&&r.ok){btn.textContent='已安装';btn.classList.add('done');_dfLoadInstalled();
        if(typeof pgToast==='function')pgToast('已安装 '+spec)}
      else{btn.textContent='安装';btn.disabled=false;
        if(typeof pgToast==='function')pgToast('装不上：'+((r&&r.error)||'未知错误'))}
    }).catch(function(){btn.textContent='安装';btn.disabled=false});
  };
  return c;
}
function setThemeMode(m){
  themeMode=m;
  window.__dfySettings.setTheme(m,{
    prefersDark:function(){return window.matchMedia('(prefers-color-scheme: dark)').matches},
    paint:function(){applyTheme()},
    mark:function(v){document.querySelectorAll('#themeGroup .opt').forEach(b=>b.classList.toggle('active',b.dataset.themeMode===v))},
    save:function(v){try{if(window.pywebview&&window.pywebview.api)window.pywebview.api.save_setting('themeMode',v)}catch(e){}}
  });
  return;
}
window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change',()=>{if(themeMode==='auto')applyTheme()});
// 渲染模块的宿主：把老代码里的这几个函数交出去，模块自己不找全局。
// 想强制走老实现：localStorage.dfy_render_legacy='1' 或 window.__DFY_LEGACY_RENDER=true
function _legacyRenderOn(){
  try{return window.__DFY_LEGACY_RENDER===true||localStorage.getItem('dfy_render_legacy')==='1'}catch(e){return false}
}
function _renderHost(){
  return {md:md,esc:esc,timeUI:timeUI,timeFull:timeFull,aiAvatar:getAiAvatar,
          ctxLimit:CTX_LIMIT,shortOf:(typeof _shortOf==='function'?_shortOf:null),
          toolBubble:window.__dfyToolBubble};
}
// 给 src/modules/work.ts 用的宿主接口：工作模式要把任务块塞进消息流
window.__dfyChatHost={
  get msgs(){return msgs}, set msgs(v){msgs=v},
  get chat(){return currentId?chats.find(function(c){return c.id===currentId})||null:null},
  render:function(){render()},
  save:function(){saveCurrentChat()}
};
function render(){
  const empty=document.getElementById('emptyState');const el=document.getElementById('emptyLogo');if(el)el.src='ds图片/'+getAiAvatar();
  const cur=chats.find(c=>c.id===currentId);
  const isMainMode=!!(cur&&cur.isMain);
  if(empty)empty.classList.toggle('main-mode',isMainMode);
  document.body.classList.toggle('main-mode',isMainMode);
  if(msgs.length===0&&empty)empty.style.display='';else if(empty)empty.style.display='none';
  const box=document.getElementById('msgs');
  const _R=window.__dfyRender;
  if(_R&&typeof _R.paintAll==='function'&&!_legacyRenderOn()){
    _R.paintAll(box,msgs,_renderHost());
    updateTokenCount();box.scrollTop=box.scrollHeight;return;
  }
  box.querySelectorAll('.msg').forEach(n=>n.remove());
  msgs.forEach((m,mi)=>{
    const d=document.createElement('div');d.className='msg'+(m.role==='user'?' user-row':'');d.dataset.mi=String(mi);const isU=m.role==='user';let inner='';
    let bubble='';
    // 工具轨迹：独立一行的窄卡片，不占头像位，也不套气泡（气泡是"说话"，这是"干活"）
    if(m.role==='tool'){
      d.className='msg tool-row';
      d.innerHTML='<div class="body">'+(typeof window.__dfyToolBubble==='function'?window.__dfyToolBubble.call(null,m):'')+'</div>';
      box.appendChild(d);return;
    }
    // 工作模式的任务块：任务 + 步骤（可折叠）+ 结果，也走消息流这一行
    if(m.role==='work'){
      d.className='msg tool-row';
      d.innerHTML='<div class="body">'+(window.__dfyWork&&window.__dfyWork.bubble?window.__dfyWork.bubble(m):'')+'</div>';
      box.appendChild(d);return;
    }
    if(!isU&&m.think)bubble+='<div class="think'+(m.pending?' open':'')+'" onclick="this.classList.toggle(\'open\')"><b>💭 思考过程<span class="think-n">'+((m.think||'').length)+' 字</span></b><div class="think-c">'+esc(m.think)+'</div></div>';
    if(m.imgs&&m.imgs.length)bubble+='<div class="img-wrap">'+m.imgs.map(p=>'<img src="file:///'+String(p).replace(/\\/g,'/')+'" onclick="event.stopPropagation();showLightbox(this.src)" title="点击查看大图">').join('')+'</div>';
    bubble+=(m.content||m.pending)?'<div class="'+(isU?'ububble':'abubble')+'">'+md(m.content||'')+(m.pending?'<span class="typing"></span>':'')+'</div>':'';
    if(m.sticker)bubble+='<div class="sticker-wrap'+(isU?' mine':'')+'"><img src="'+m.sticker+'" onclick="event.stopPropagation();showLightbox(this.src)" title="点击查看大图"></div>';
    if(!m.pending&&m.content&&window.__dfyMsgAct&&window.__dfyMsgAct.actionsHtml){bubble+=window.__dfyMsgAct.actionsHtml(m);}
    else if(!isU&&!m.pending&&m.content)bubble+='<div class="msg-actions"><button onclick="readMessage(this)" title="朗读这条回复（再点一次停止）">🔊 朗读</button></div>';
    if(m.ts&&!m.pending)bubble+='<div class="msg-time" title="'+timeFull(m.ts)+'">'+timeUI(m.ts)+'</div>';
    if(!isU&&!m.pending)bubble+=msgMetaLine(m);
    const av=isU?'<img src="ds图片/user_avatar.jpg" onerror="this.style.display=&quot;none&quot;;this.parentNode.textContent=&quot;你&quot;" style="width:100%;height:100%;object-fit:cover;cursor:zoom-in" onclick="event.stopPropagation();showLightbox(this.src)" title="点击查看大图">':'<img src="ds图片/'+getAiAvatar()+'" style="width:100%;height:100%;object-fit:cover;cursor:zoom-in" onclick="event.stopPropagation();showLightbox(this.src)" title="点击查看大图">';
    d.innerHTML='<div class="avatar '+(isU?'u':'a')+'">'+av+'</div><div class="body">'+bubble+'</div>';
    box.appendChild(d);
  });
  updateTokenCount();box.scrollTop=box.scrollHeight;
}
function updateLast(){
  const box=document.getElementById('msgs');const nodes=box.querySelectorAll('.msg');if(!nodes.length)return;
  const d=nodes[nodes.length-1];const m=msgs[msgs.length-1];if(!m)return;
  if(m.role==='tool')return;                      // 工具卡片只在 render 里整块重画
  const _R=window.__dfyRender;
  if(_R&&typeof _R.paintLast==='function'&&!_legacyRenderOn()){
    if(_R.paintLast(box,msgs,_renderHost())){updateTokenCount();box.scrollTop=box.scrollHeight;return}
  }
  const isU=m.role==='user';let inner='';
  let bubble='';
  if(!isU&&m.think)bubble+='<div class="think'+(m.pending?' open':'')+'" onclick="this.classList.toggle(\'open\')"><b>💭 思考过程<span class="think-n">'+((m.think||'').length)+' 字</span></b><div class="think-c">'+esc(m.think)+'</div></div>';
  bubble+=(m.content||m.pending)?'<div class="'+(isU?'ububble':'abubble')+'">'+md(m.content||'')+(m.pending?'<span class="typing"></span>':'')+'</div>':'';
  if(m.sticker)bubble+='<div class="sticker-wrap'+(isU?' mine':'')+'"><img src="'+m.sticker+'" onclick="event.stopPropagation();showLightbox(this.src)" title="点击查看大图"></div>';
  if(m.ts&&!m.pending)bubble+='<div class="msg-time" title="'+timeFull(m.ts)+'">'+timeUI(m.ts)+'</div>';
    if(!isU&&!m.pending)bubble+=msgMetaLine(m);
  d.querySelector('.body').innerHTML=bubble;updateTokenCount();box.scrollTop=box.scrollHeight;
}
function updateTokenCount(){let chars=0;msgs.forEach(m=>chars+=(m.content||'').length+(m.think||'').length);document.getElementById('tokenInfo').textContent='~'+Math.round(chars/2)+' tokens'}
// 每条回复下面的小字：耗时 / 生成速度 / 上下文占用 / 缓存命中 / 输出量
// 数字全部来自服务端返回的 usage，不估、不编；没报的项直接不显示。
function msgMetaLine(m){
  if(!m||!m.meta)return '';
  const p=m.meta,a=[];
  if(p.ms)a.push((p.ms/1000).toFixed(1)+'s');
  if(p.out&&p.ms)a.push(Math.round(p.out/(p.ms/1000))+' tok/s');
  // 上下文用原始 token 数：_ctxLabel() 是给拨杆档位看的（会缩成 32K），
  // 精确到个位的数字缩进两位小数很难看，所以这里直接写 1483/8192 tok。
  if(p.ctx)a.push(p.ctx>CTX_LIMIT?('上下文 '+p.ctx+' tok（超过设定窗口 '+CTX_LIMIT+'）'):('上下文 '+p.ctx+'/'+CTX_LIMIT+' tok'));
  if(p.ctx&&p.cache)a.push('缓存命中 '+Math.round(p.cache/p.ctx*100)+'%');
  else if(p.ctx)a.push('缓存 —');
  if(p.out)a.push('输出 '+p.out+' tok');
  if(p.model)a.push(typeof _shortOf==='function'?_shortOf(p.model):p.model);
  return a.length?'<div class="msg-meta">'+a.join(' · ')+'</div>':'';
}
async function runCode(id){const code=document.getElementById(id).textContent;const out=document.getElementById('out-'+id);out.style.display='block';out.textContent='运行中...';try{const r=await window.pywebview.api.run_python(code);out.textContent=r}catch(e){out.textContent='[失败: '+e+']'}}
async function checkConn(){const dot=document.getElementById('dot');try{const r=await fetch(API+'/api/tags');dot.className='dot '+(r.ok?'ok':'err')}catch(e){dot.className='dot err'}}
async function speakText(b64){
  var _VM=window.__dfyVoice;
  return _VM.speak(b64,_voiceHost());
}
async function readMessage(btn){
  var _VM=window.__dfyVoice;
  if(_VM && typeof _VM.toggleRead==='function') return _VM.toggleRead(btn,_voiceHost());
  return;
}
// ---- 朗读音色（晓伊 / 自训 Kurena RVC） ----
// 流程与文案已搬到 src/modules/voice.ts；回退：__DFY_LEGACY_VOICE=true 或 localStorage.dfy_voice_legacy='1'
var _voiceAudio=null;
function _stopVoiceAudio(){
  try{
    if(_voiceAudio){
      _voiceAudio.onended=null;_voiceAudio.onerror=null;
      _voiceAudio.pause();_voiceAudio.currentTime=0;_voiceAudio=null;
    }
  }catch(e){}
}
function _voiceHost(){
  return {
    load:function(k){return window.pywebview.api.load_setting(k)},
    save:function(k,v){return window.pywebview.api.save_setting(k,v)},
    status:function(){return window.pywebview.api.voice_status()},
    tts:function(t){return window.pywebview.api.tts_speak(t)},
    stop:function(){return window.pywebview.api.voice_stop()},
    play:function(url,onEnd,onErr){
      _stopVoiceAudio();
      try{
        // 注意：不能用 new Audio(url)——构造函数会绕过 filebridge 对 src setter 的改写，
        // 页面跑在 http 起源时 WebView2 会拦截 file:// 音频导致「播放失败 / 试听没反应」。
        var a=new Audio();
        a.src=url;  // 触发 HTMLMediaElement.src setter，由 dfy-filebridge.js 改写成回环媒体 URL
        _voiceAudio=a;
        a.onended=function(){if(_voiceAudio===a)_voiceAudio=null;try{if(onEnd)onEnd()}catch(e){}};
        a.onerror=function(){if(_voiceAudio===a)_voiceAudio=null;try{if(onErr)onErr(new Error('音频播放失败'))}catch(e){}};
        var p=a.play();
        if(p&&typeof p.catch==='function')p.catch(function(e){if(_voiceAudio===a)_voiceAudio=null;try{if(onErr)onErr(e)}catch(_){}});
        return a;
      }catch(e){try{if(onErr)onErr(e)}catch(_){}return null}
    },
    stopPlay:_stopVoiceAudio,
    textOf:function(btn){
      try{
        var row=btn&&btn.closest?btn.closest('.msg'):null;
        var idx=row?parseInt(row.getAttribute('data-mi')||'',10):-1;
        var H=window.__dfyChatHost;
        var m=(H&&H.msgs&&idx>=0&&idx<H.msgs.length)?H.msgs[idx]:null;
        if(!m)return '';
        if(m.role==='work'){var w=m.w||{};return String(w.answer||w.task||'')}
        return String(m.content||'');
      }catch(e){return ''}
    },
    markReading:function(btn,on){
      try{
        if(!btn)return;
        if(!btn.dataset.readLabel)btn.dataset.readLabel=btn.textContent||'🔊 朗读';
        btn.textContent=on?'⏹ 停止朗读':btn.dataset.readLabel;
        btn.classList.toggle('reading',!!on);
      }catch(e){}
    },
    toast:function(m){try{pgToast(m)}catch(e){}},
    alert:function(m){alert(m)},
    note:function(t){var e=document.getElementById('voiceEngineNote');if(e)e.textContent=t},
    profiles:function(){return window.pywebview.api.voice_profile_list()},
    profileSave:function(p){return window.pywebview.api.voice_profile_save(p)},
    profileDelete:function(id){return window.pywebview.api.voice_profile_delete(id)},
    profileActivate:function(id){return window.pywebview.api.voice_profile_activate(id)}
  };
}
function markVoiceEngine(v){
  var sel=document.getElementById('voiceEngineSel');
  if(!sel) return;
  var val=String(v||'');
  if(val==='edge'||val==='kurena'){ sel.value=val; return; }
  // profile:<id> 或旧版引擎值：下拉里有这个选项才选中，否则等 refreshVoiceProfiles 统一修正
  try{
    if(sel.querySelector('option[value="'+val.replace(/"/g,'\\"')+'"]')) sel.value=val;
  }catch(e){}
}
async function setVoiceEngine(v){
  var _VM=window.__dfyVoice;
  if(!_VM) return;
  var host=_voiceHost();
  var hasNote=!!document.getElementById('voiceEngineNote');
  if(v && v.indexOf('profile:')===0){
    var pid=v.slice(8);
    var ok=(_VM.activate)? await _VM.activate(host,pid) : ((await host.profileActivate(pid))||{}).ok!==false;
    if(!ok){ try{pgToast('切换音色失败')}catch(_){} await refreshVoiceProfiles(); return; }
    var store=_voiceProfileStore||{profiles:[]};
    var prof=(store.profiles||[]).find(function(p){return p.id===pid});
    if(!store.profiles || !prof){ store=await _VM.loadStore(host); _voiceProfileStore=store; prof=(store.profiles||[]).find(function(p){return p.id===pid}); }
    await _VM.setEngine(prof?prof.engine:'sovits',host,hasNote);
    try{
      var dv=await window.pywebview.api.load_setting('voice_sovits_device');
      markVoiceDevice(dv==='cpu'?'cpu':'cuda');
    }catch(e){}
    await refreshVoiceProfiles();
    return;
  }
  // 内置音色（晓伊 / Kurena）：只记覆盖项，不改档案
  await _VM.setEngine(v,host,hasNote);
  try{
    var dv2=await window.pywebview.api.load_setting('voice_sovits_device');
    markVoiceDevice(dv2==='cpu'?'cpu':'cuda');
  }catch(e){}
  await refreshVoiceProfiles();
}
function markVoiceDevice(v){
  var dev=v==='cpu'?'cpu':'cuda';
  var nodes=document.querySelectorAll('#voiceDeviceGroup .opt');
  Array.prototype.forEach.call(nodes,function(b){b.classList.toggle('on',b.dataset.device===dev)});
  var note=document.getElementById('voiceDeviceNote');
  if(note) note.textContent=dev==='cpu'?'当前：处理器（CPU）——不占显存，合成较慢':'当前：显存（GPU）——更快；切换后首次试听会重新载入模型。';
}
async function setVoiceDevice(v){
  markVoiceDevice(v);
  var _VM=window.__dfyVoice;
  if(!_VM||typeof _VM.setDevice!=='function')return;
  try{ await _VM.setDevice(v,_voiceHost(),!!document.getElementById('voiceEngineNote')); }
  catch(e){ try{pgToast('切换失败：'+e)}catch(_){} }
  markVoiceDevice(v);
}
async function voicePreview(){
  var _VM=window.__dfyVoice;
  return _VM.preview(_voiceHost());
}
async function voiceUnload(){
  var _VM=window.__dfyVoice;
  return _VM.unload(_voiceHost());
}

// ---- 音色档案（按人物存档，绑定人设槽） ----
var _voiceProfileStore = null;
function _voiceEngineLabel(e){ return e==='kurena'?'RVC 自训': e==='sovits'?'GPT-SoVITS':'微软在线'; }

async function refreshVoiceProfiles(){
  var _VM=window.__dfyVoice;
  var sel=document.getElementById('voiceProfileSel');
  if(!sel) return;
  var host=_voiceHost();
  var store;
  store=await _VM.loadStore(host);
  _voiceProfileStore=store;
  var cur=sel.value||store.active;
  sel.innerHTML='';
  store.profiles.forEach(function(p){
    var o=document.createElement('option');
    o.value=p.id;
    o.text=(_VM&&_VM.profileLabel)? _VM.profileLabel(p):p.name;
    sel.appendChild(o);
  });
  if(store.profiles.some(function(p){return p.id===cur})) sel.value=cur;
  else if(store.profiles.length) sel.value=store.profiles[0].id;
  var active=(_VM&&_VM.activeProfile)? _VM.activeProfile(store)
    : store.profiles.find(function(p){return p.id===store.active});
  var persona=document.getElementById('voiceProfilePersona');
  if(persona) persona.value=active? active.persona:'none';
  var builtin=(store.builtin==='edge'||store.builtin==='kurena')? store.builtin : '';
  var note=document.getElementById('voiceProfileNote');
  if(note){
    note.textContent=active? ('当前：'+active.name+' · '+_voiceEngineLabel(active.engine)+(builtin?'（朗读音色已手动选为'+_voiceEngineLabel(builtin)+'）':''))
      : '还没有档案；点「另存为档案」把当前声音存下来。';
  }
  // 朗读音色下拉：内置在线/RVC + 全部音色档案（自动检测到的新音色会出现在这里）
  var es=document.getElementById('voiceEngineSel');
  var pick=builtin || (active? ('profile:'+active.id) : 'edge');
  var selEngine='edge';
  if(es){
    es.innerHTML='';
    var addOpt=function(val,text){
      var o=document.createElement('option'); o.value=val; o.text=text; es.appendChild(o);
    };
    addOpt('edge','晓伊（在线）');
    addOpt('kurena','Kurena（自训 RVC）');
    store.profiles.forEach(function(p){
      var label=p.name || p.id;
      if(p.engine!=='sovits') label+=' · '+_voiceEngineLabel(p.engine);
      addOpt('profile:'+p.id,label);
    });
    if(!es.querySelector('option[value="'+pick+'"]')){
      if(builtin) pick=builtin;
      else if(active) pick='profile:'+active.id;
      else {
        try{ var oldEng=await host.load('voice_engine'); if(oldEng==='kurena') pick='kurena'; }catch(e){}
      }
    }
    es.value=pick;
    if(!es.value) es.value='edge';
    var chosen=(es.value.indexOf('profile:')===0)? ((store.profiles||[]).find(function(p){return 'profile:'+p.id===es.value})||{}).engine : es.value;
    selEngine=chosen||'edge';
  }
  // 设备行只对 GPT-SoVITS 音色有意义
  var drow=document.getElementById('voiceDeviceRow');
  if(drow) drow.style.display=(selEngine==='sovits')?'':'none';
  // 说明文案跟随当前选择
  var enote=document.getElementById('voiceEngineNote');
  if(enote && _VM && _VM.MSG){
    if(es && es.value==='edge'){
      enote.textContent=_VM.MSG.edgeNote;
    } else if(es && es.value==='kurena'){
      enote.textContent=_VM.MSG.kurenaNote;
      try{ var stk=await host.status(); if(stk && stk.available===false) enote.textContent=_VM.MSG.kurenaUnavailable; }catch(e){}
    } else {
      var dv='cuda';
      try{ dv=String((await host.load('voice_sovits_device'))||'cuda').toLowerCase()==='cpu'?'cpu':'cuda'; }catch(e){}
      var baseTxt=dv==='cpu'? _VM.MSG.sovitsCpuNote : _VM.MSG.sovitsNote;
      var pickProf=(store.profiles||[]).find(function(p){return 'profile:'+p.id===es.value});
      var pname=pickProf? String(pickProf.name||'').replace(/（GPT-SoVITS[^）]*）/,'') : '本地音色';
      enote.textContent=baseTxt.replace('林离（GPT-SoVITS）',pname+'（GPT-SoVITS）');
      try{
        var sts=await host.status();
        if(sts && sts.available===false) enote.textContent=_VM.MSG.sovitsUnavailable;
        else if(sts && sts.device) enote.textContent=(sts.device==='cpu'? _VM.MSG.sovitsCpuNote : _VM.MSG.sovitsNote).replace('林离（GPT-SoVITS）',pname+'（GPT-SoVITS）');
      }catch(e){}
    }
  }
  if(es) markVoiceEngine(es.value);
  else if(active) markVoiceEngine(active.engine);
}

async function voiceProfilePick(id){
  if(!id) return;
  var _VM=window.__dfyVoice; var host=_voiceHost();
  var ok=(_VM&&_VM.activate)? await _VM.activate(host,id)
    : (await host.profileActivate(id)).ok!==false;
  if(ok){
    var store=_voiceProfileStore||{profiles:[]};
    var prof=(store.profiles||[]).find(function(p){return p.id===id});
    if(_VM&&_VM.setEngine) await _VM.setEngine(prof?prof.engine:'sovits',host,!!document.getElementById('voiceEngineNote'));
    try{
      var dv=await window.pywebview.api.load_setting('voice_sovits_device');
      markVoiceDevice(dv==='cpu'?'cpu':'cuda');
    }catch(e){}
    await refreshVoiceProfiles();
  }
}

async function voiceProfileSaveCurrent(){
  var _VM=window.__dfyVoice; var host=_voiceHost();
  var name=prompt('给这个人物/声音起个名字：','林离');
  if(name===null) return;
  name=name.trim(); if(!name) return;
  var eng='edge'; try{ eng=await host.load('voice_engine'); }catch(e){}
  var draft=(_VM&&_VM.draftFromEngine)? _VM.draftFromEngine(eng,name) : {name:name,engine:eng};
  var active=(_VM&&_VM.activeProfile)? _VM.activeProfile(_voiceProfileStore||{profiles:[]}) : null;
  if(active){
    draft.id=active.id; draft.persona=active.persona;
    draft.edge=active.edge; draft.kurena=active.kurena; draft.sovits=active.sovits;
    draft.engine=active.engine;
  }
  var saved=(_VM&&_VM.saveProfile)? await _VM.saveProfile(host,draft) : await host.profileSave(draft);
  if(saved&&saved.id){ await voiceProfileActivate(saved.id); await refreshVoiceProfiles(); }
  else alert('保存失败');
}

async function voiceProfileActivate(id){
  var _VM=window.__dfyVoice; var host=_voiceHost();
  if(_VM&&_VM.activate) return _VM.activate(host,id);
  return host.profileActivate(id);
}

async function voiceProfileRename(){
  var _VM=window.__dfyVoice; var host=_voiceHost();
  var active=(_VM&&_VM.activeProfile)? _VM.activeProfile(_voiceProfileStore||{profiles:[]}) : null;
  if(!active){ alert('先选一个档案'); return; }
  var name=prompt('重命名为：',active.name); if(name===null) return;
  name=name.trim(); if(!name) return;
  active.name=name;
  var saved=(_VM&&_VM.saveProfile)? await _VM.saveProfile(host,active) : await host.profileSave(active);
  if(saved) await refreshVoiceProfiles();
}

async function voiceProfileDelete(){
  var _VM=window.__dfyVoice; var host=_voiceHost();
  var active=(_VM&&_VM.activeProfile)? _VM.activeProfile(_voiceProfileStore||{profiles:[]}) : null;
  if(!active){ alert('先选一个档案'); return; }
  if(!confirm('删除档案「'+active.name+'」？不会删掉模型文件。')) return;
  var ok=(_VM&&_VM.removeProfile)? await _VM.removeProfile(host,active.id)
    : (await host.profileDelete(active.id)).ok!==false;
  if(ok) await refreshVoiceProfiles();
}

async function voiceProfileBind(slot){
  var _VM=window.__dfyVoice; var host=_voiceHost();
  var active=(_VM&&_VM.activeProfile)? _VM.activeProfile(_voiceProfileStore||{profiles:[]}) : null;
  if(!active) return;
  active.persona=slot;
  await (_VM&&_VM.saveProfile? _VM.saveProfile(host,active) : host.profileSave(active));
  var note=document.getElementById('voiceProfileNote');
  if(note) note.textContent= slot==='work' ? '已绑定工作任务人设；工作任务里用这个声音。'
    : slot==='global' ? '已绑定主对话人设；主对话里用这个声音。' : '已解绑，仅当前档案生效。';
}
async function doScreenshot(){try{const path=await window.pywebview.api.take_screenshot();if(path&&!path.startsWith('[')){if(typeof addPendingFile==='function'){addPendingFile(path,'截图.png')}else{pendingFiles.push(path)};document.getElementById('input').value='这张截图里有什么？请描述一下。';growInput();document.getElementById('input').focus()}else alert(path)}catch(e){alert(e)}}
async function doClipboard(){try{const text=await window.pywebview.api.read_clipboard();if(text){document.getElementById('input').value='请帮我总结以下内容：\n'+text.slice(0,1000);growInput();document.getElementById('input').focus()}else alert('剪贴板为空')}catch(e){alert(e)}}
async function doUrl(){
  const url=await dfyDialog({title:'抓取网页',desc:'粘贴链接，抓正文放进输入框（脚本文本类网页效果最好）。',
    value:'',placeholder:'https://…',okText:'抓取'});
  if(!url)return;
  try{const r=await window.pywebview.api.extract_url(url);if(r&&r.text&&!r.text.startsWith('[')){document.getElementById('input').value='请总结这篇文章（'+r.title+'）：\n\n'+r.text.slice(0,2000);growInput();document.getElementById('input').focus()}else alert('抓取失败')}catch(e){alert(e)}}
function useTemplate(t){document.getElementById('input').value=t;growInput();document.getElementById('input').focus()}
function toggleAiAvatar(){const cur=getAiAvatar();setAiAvatar(cur==='avatar.jpg'?'avatar2.jpg':'avatar.jpg')}
function setAiAvatar(f){_aiAv=f;window.pywebview.api.save_setting('aiAvatar',f);document.getElementById('aiAv1').style.borderColor=f==='avatar.jpg'?'var(--accent)':'transparent';document.getElementById('aiAv2').style.borderColor=f==='avatar2.jpg'?'var(--accent)':'transparent';render()}
var _aiAv='avatar.jpg';function getAiAvatar(){return _aiAv}
function uploadAvatar(input){const f=input.files[0];if(!f)return;if(f.size>5*1024*1024){alert('图片不能超过5MB');return;}const reader=new FileReader();reader.onload=function(){const b64=reader.result.split(',')[1];window.pywebview.api.save_avatar(b64,f.name).then(()=>{render();const p=document.getElementById('previewAvatar');if(p){p.src='ds图片/user_avatar.jpg?t='+Date.now();p.style.display=''}alert('替换成功');input.value=''})};reader.readAsDataURL(f)}
// 把回复末尾（或任意位置）的 [表情包名] 换成本地图片。
// 返回 true 表示成功挂上；只有代号没有正文也算成功（气泡里只显示图）。
// 模型有时会模仿历史里的时间标记，回复中带上 [今天 12:48]，这里清掉免得用户困惑
function stripTimeMarks(t){
  const _SEG='(?:凌晨|早上|上午|中午|下午|傍晚|晚上|深夜)';
  return String(t||'')
    .replace(new RegExp('\\[(?:今天|昨天|前天|刚刚|刚才|\\d+\\s*天前|\\d{4}-\\d{1,2}-\\d{1,2}|\\d{1,2}-\\d{1,2})(?:\\s+'+_SEG+')?(?:\\s+\\d{1,2}:\\d{2})?\\]','g'),'')
    .replace(/[ \t]+\n/g,'\n')
    .replace(/\n{3,}/g,'\n\n');
}
const _TIME_TAG=/^(?:今天|昨天|前天|刚刚|刚才|\d+\s*天前|\d{4}-\d{1,2}-\d{1,2}|\d{1,2}-\d{1,2})(?:\s+(?:凌晨|早上|上午|中午|下午|傍晚|晚上|深夜))?(?:\s+\d{1,2}:\d{2})?$/;
async function applyStickerTag(ai){
  try{
    const t=ai.content||'';
    // 优先认结尾的代号（容忍后面的句号/波浪号等），否则取全文最后一个
    let mm=t.match(/\[([^\]\[]{1,24})\]\s*[。．.!！?？~～…]*\s*$/);
    if(mm&&_TIME_TAG.test(mm[1].trim()))return false;   // 结尾是时间标记，不是表情包代号
    if(!mm){const all=[...t.matchAll(/\[([^\]\[]{1,24})\]/g)];if(all.length)mm=all[all.length-1];}
    if(!mm||_TIME_TAG.test(mm[1].trim()))return false;
    const loc=await window.pywebview.api.sticker_resolve(mm[1]);
    if(!loc||!loc.ok||!loc.path)return false;   // 图没取到：不动原文，避免丢字
    ai.sticker='file:///'+String(loc.path).replace(/\\/g,'/');
    ai.content=(t.slice(0,mm.index)+t.slice(mm.index+mm[0].length)).trim();
    return true;
  }catch(e){return false}
}
// 左下角「发送阶段」细字：读 DFY.sendTraceStats.last，写 #sendTrail。
// 文案与分级全在 src/modules/sendtrace.ts 的 line()；这里只负责画 + 每 500ms 刷新一次。
let _sendTrailTimer=0;
function paintSendTrail(){
  try{
    const el=document.getElementById('sendTrail');
    const W=window.__dfySendTrace,st=window.DFY&&DFY.sendTraceStats;
    if(!el||!W||typeof W.line!=='function'||!st||!st.last)return;
    const tr=st.last;
    const L=W.line(tr,Date.now());
    if(!L||!L.text){el.style.display='none';el.textContent='';el.removeAttribute('data-lv');return;}
    el.style.display='';
    if(el.textContent!==L.text)el.textContent=L.text;
    el.setAttribute('data-lv',L.level);
    try{el.title=W.summarize(tr,Date.now())}catch(e){}
    if(!tr.done&&!_sendTrailTimer){
      _sendTrailTimer=setInterval(function(){
        const s=window.DFY&&DFY.sendTraceStats;
        if(!s||!s.last||s.last.done){clearInterval(_sendTrailTimer);_sendTrailTimer=0;try{paintSendTrail()}catch(e){}return;}
        try{paintSendTrail()}catch(e){}
      },500);
    }
  }catch(e){}
}
async function send(){
  const inp=document.getElementById('input'),rawText=inp.value.trim();
  let text=rawText;
  const _MQA=window.__dfyMsgAct;
  const _quote=(_MQA&&typeof _MQA.peekQuote==='function')?_MQA.peekQuote():null;
  const _withQuote=function(t){return (_quote&&t&&_MQA&&typeof _MQA.withQuote==='function')?_MQA.withQuote(t):t};
  // 工作模式：整条交给本机任务内核，任务块直接进消息流（第 157 块）
  if(window.__dfyWork&&window.__dfyWork.intercept(_withQuote(rawText),{mode:window.__dfySendMode})){inp.value='';growInput();if(_quote&&_MQA&&_MQA.clearQuote)_MQA.clearQuote();return;}
  const stk=_pendSticker;_pendSticker=null;        // 这一轮顺带发的表情包（用户点图库发的）
  // —— 阶段时间线已搬到 src/modules/sendtrace.ts：只记录，不改走向，出错一律静默 ——
  // 回退：window.__DFY_LEGACY_SENDTRACE=true 或 localStorage.dfy_sendtrace_legacy='1'
  const _STW=window.__dfySendTrace;
  let _TR=null;
  if(_STW&&typeof _STW.begin==='function'&&!_STW.legacyOn()){
    window.__dfySendSeq=(window.__dfySendSeq||0)+1;
    _TR=_STW.begin(Date.now(),'s'+window.__dfySendSeq);
    try{if(window.DFY&&DFY.sendTraceStats)DFY.sendTraceStats.last=_TR;}catch(e){}
    paintSendTrail();
  }
  const _trk=function(n){try{if(_TR){_STW.mark(_TR,n,Date.now());paintSendTrail()}}catch(e){}};
  const _trend=function(o){try{if(_TR){_STW.end(_TR,o,Date.now());paintSendTrail()}}catch(e){}};
  // —— 路由判断已搬到 src/modules/send.ts：这里只把状态递过去，拿回要走的步骤 ——
  let _steps=['time','web','chat'], _pureTimeQ=false;
  const _SD=window.__dfySend;
  const _rp=_SD.route({text:text,hasSticker:!!stk,busy:!!busy,webOn:!!wbOn});
  if(!_rp.steps.length){if(_rp.keepSticker)_pendSticker=stk;_trend('blocked');return;}
  _steps=_rp.steps;_pureTimeQ=!!_rp.pureTime;
  busy=true;toggleBtn();inp.value='';growInput();
  // 追问引用放在路由判定之后拼接：路由仍按用户输入的原话判断，真正发给模型的内容带上引用上下文
  if(_quote&&text){text=_withQuote(text);if(_MQA&&_MQA.clearQuote)_MQA.clearQuote();}
  _trk('route');
  if(_steps.indexOf('time')>=0){
    _trk('time');
    let tans='';
    try{const t=await window.pywebview.api.get_time();if(t)tans='现在是 '+t+'。（本机系统时钟，直接读取，准确无误 ⌚）';}catch(e){}
    if(tans){
      msgs.push({role:'user',content:text,ts:Date.now()});
      msgs.push({role:'assistant',content:tans,ts:Date.now()});
      render();saveCurrentChat();busy=false;toggleBtn();_trend('time');return;
    }
  }
  if(_steps.indexOf('web')>=0){_trk('web');msgs.push({role:'user',content:text,ts:Date.now()});render();saveCurrentChat();wbStop=false;try{await agentLoop(text)}finally{_trend('web')}return;}
  let userContent=text;
  let _imgPaths=[];                                  // 本轮要发给模型的图片（本地路径）
  let _imgB64=[];                                    // 图片 base64（走 Ollama 的 images 字段）
  if(pendingFiles.length){
    _trk('attach');
    // —— 附件处理已搬到 src/modules/attachment.ts：这里只递文件清单和几个钩子，拿回结果 ——
    const _AF=window.__dfyAttach;
    const _ar=await _AF.prepare(pendingFiles.slice(),text,MODEL,{
      readFile:function(p){return window.pywebview.api.read_file(p)},
      readImage:function(p){return window.pywebview.api.read_image(p)},
      stat:function(p){return (window.pywebview.api.attach_probe?window.pywebview.api.attach_probe(p):Promise.resolve(null))},
      readDoc:function(p,opt){return (window.pywebview.api.attach_read?window.pywebview.api.attach_read(p,(opt&&opt.headChars)||1600,(opt&&opt.tailChars)||600):Promise.resolve(null))},
      probeVision:probeModelVision,
      alert:function(m){alert(m)},
      findModel:function(id){return MODELS.find(function(x){return x.id===id})}
    });
    if(!_ar.ok){busy=false;toggleBtn();_trend('attach-fail');return;}     // 看不了图：附件留着，换模型重发即可
    userContent=_ar.userContent;_imgPaths=_ar.imgPaths;_imgB64=_ar.imgB64;
    if(typeof clearPendingFiles==='function') clearPendingFiles(); else pendingFiles=[];
  }
  msgs.push({role:'user',content:userContent,ts:Date.now(),imgs:_imgPaths.slice(),
             sticker:stk?stk.src:'',stickerName:stk?stk.name:''});
  const ai={role:'assistant',content:'',think:'',pending:true,ts:Date.now(),_t0:Date.now()};msgs.push(ai);render();
  abortCtrl=new AbortController();
// —— 系统提示词：组装逻辑已搬到 src/modules/prompt.ts，这里只负责喂状态和收结果 ——
  // 模块挂了也不至于让模型丢身份：退回一句最小提示词，并往 logs\ui-error.log 记一笔。
  let sysInject='',sysTail='',dtTemp=0.85,dtThink=false,dtMax=0,searchNote='';
  // —— send 主链路的纯决策（ctxText / 兜底提示词 / 兜底模型 / 采样参数 / agent 入参）已搬到 src/modules/sendPlan.ts ——
  const _SP=window.__dfySendPlan;
  const ctxText=(_SP&&!_SP.legacyOn())?_SP.ctxTextOf(stk,text):(stk?((stk.name||'')+' '+(text||'')).trim():text);   // 用户只发图时，用图名当语境
  const _PB=window.__dfyPrompt;
  if(_PB&&typeof _PB.build==='function'){
    try{
      const _mode=(typeof currentMode==='function')?currentMode():'';
      // 干净档连项目知识也不带：新对话就该是一张白纸，不该知道别的项目挂了什么资料
      const _projKnow=(_mode==='clean')?'':((typeof currentProjKnowledge==='function')?(await currentProjKnowledge()):'');
      const _projId=(typeof currentProjId==='function')?currentProjId():'';
      const _pr=await _PB.build({api:window.pywebview.api,text:text,ctxText:ctxText,lang:replyLang,
        displayMode:displayMode,model:MODEL,msgs:msgs,kbOn:kbOn,searchEngine:searchEngine,webSearchOn:webSearchOn,
        projKnowledge:_projKnow,projId:_projId,mode:_mode,cloud:(cloudMode==='cloud'),
        dsh:(typeof window.__dfyInDsh==='function'&&window.__dfyInDsh()),
        hooks:{probeCaps:probeModelCaps,
               onDeepThink:function(on){deepThink=!!on;paintDeepThink()},
               setSearch:setSearchState,langPrompt:LANG_PROMPT}});
      sysInject=_pr.sys||'';sysTail=_pr.tail||'';
      dtTemp=(typeof _pr.temperature==='number'?_pr.temperature:0.85);
      dtThink=!!_pr.think;dtMax=_pr.maxPredict||0;searchNote=_pr.searchNote||'';
      if(typeof window.__dfyDebugPrompt==='function')window.__dfyDebugPrompt(_pr);
    }catch(e){
      console.warn('[dfy] 提示词模块失败，退回最小版',e);
      sysInject=(_SP&&!_SP.legacyOn())?_SP.fallbackPrompt(LANG_PROMPT,replyLang,'error'):((LANG_PROMPT[replyLang]||'')+'\n\n你叫「大肥鱼AI」，运行在用户本地电脑上。');
      try{window.pywebview.api.log_ui_error('prompt','模块异常：'+((e&&e.message)||e))}catch(_e){}
    }
  }else{
    sysInject=(_SP&&!_SP.legacyOn())?_SP.fallbackPrompt(LANG_PROMPT,replyLang,'missing'):((LANG_PROMPT[replyLang]||'')+'\n\n你叫「大肥鱼AI」，运行在用户本地电脑上。\n\n【这一轮】用户问什么就答什么，像发微信：一两句口语，不分行、不报时间。');
    try{window.pywebview.api.log_ui_error('prompt','模块缺失，走了最小提示词')}catch(e){}
  }
  _trk('prompt');
  try{
    // 兜底：模型名不在当前可选列表里（典型场景：刚从云端切回本地，页面还没重载，
    // MODEL 仍是 deepseek-chat），直接发出去 Ollama 只会 404，先换成本地第一个模型。
    if(!MODELS.some(m=>m.id===MODEL)){
      if(_SP&&!_SP.legacyOn()){
        const _em=_SP.ensureModel(MODELS.map(function(m){return m.id}),MODEL);
        MODEL=_em.model;
        if(_em.changed){try{refreshModelSel()}catch(e){}}
      }else{
        MODEL=MODELS[0].id;try{refreshModelSel()}catch(e){}
      }
    }
    let _opts;
    if(_SP&&!_SP.legacyOn())_opts=_SP.buildOptions({ctxLimit:CTX_LIMIT,temperature:dtTemp,maxPredict:dtMax});
    else{_opts={num_ctx:CTX_LIMIT,temperature:dtTemp};if(dtMax>0)_opts.num_predict=dtMax;}
    // 请求体组装已搬到 src/modules/request.ts（工具注入 / 图片挂载 / 思考链 / 预算抬升）
    const _RQ=window.__dfyRequest;
    const _hasThink=await probeModelCaps(MODEL);
    let _body=null;
    const _ts=(typeof window.__dfyToolSchemas==='function')?window.__dfyToolSchemas():null;
    const _bo=_RQ.buildBody({model:MODEL,sysInject:sysInject,tail:sysTail,hist:buildHistMsgs(),tools:_ts,
      imgs:_imgB64,options:_opts,keepAlive:_keepAliveFor(MODEL),
      thinkCapable:_hasThink,thinkOn:dtThink,leaksNoThink:_leaksNoThink(MODEL)});
    _body=_bo.body;
    _trk('body');
    // —— 上下文用量：快照逻辑已搬到 src/modules/ctx.ts，这里只调一下 ——
    try{
      const _C=window.__dfyCtx;
      if(_C&&typeof _C.snapshot==='function'){_C.snapshot(CTX,_body.messages,MODEL);}
      else{
      const _sysMsg=(_body.messages.find(m=>m.role==='system')||{}).content||'';
      const _chatMsgs=_body.messages.filter(m=>m.role!=='system').map(m=>String(m.content||''));
      CTX.sysText=_sysMsg;
      CTX.chatText=_chatMsgs.join('\n');
      CTX.model=MODEL;
      // 系统提示词里按标记拆出"工具/子智能体""技能/表情包""连接器"，其余算基础系统提示词
      const _split=_splitSys(_sysMsg);
      CTX.toolText=_split.tools;CTX.skillText=_split.skills;
      CTX._baseSystem=_split.system;CTX._mcp=_split.mcp;
      }
    }catch(e){}
    if(_agentModeOn()){
      _trk('agent');
      // 后端 agent：循环、工具执行、审批策略全在 Python 侧，这里只等它把事件推过来
      ai._t0=Date.now();_agCur=ai;_agSeq=0;_agQueue.length=0;window.__DFY_AGENT_ON=true;
      let _r=null;
      try{
        let _agArgs;
        if(_SP&&!_SP.legacyOn()){
          _agArgs=_SP.agentArgs({messages:_body.messages,model:MODEL,temperature:dtTemp,ctxLimit:CTX_LIMIT,
            maxPredict:_opts.num_predict,hasThink:_hasThink,
            think:(_hasThink&&typeof _body.think==='boolean')?_body.think:null});
        }else{
          const _aopts={num_predict:(_opts.num_predict||1200),temperature:dtTemp,num_ctx:CTX_LIMIT};
          if(_hasThink&&typeof _body.think==='boolean')_aopts.think=_body.think;
          _agArgs={messages:_body.messages,model:MODEL,maxSteps:4,tools:[],opts:_aopts};
        }
        try{
          const _cid=(typeof currentId!=='undefined'&&currentId!==null&&currentId!=='')?currentId:((typeof _vc!=='undefined'&&_vc&&_vc.chatId!=null)?_vc.chatId:'');
          if(_cid!==''&&_agArgs&&_agArgs.opts)_agArgs.opts.chat_id=String(_cid);
        }catch(e){}
        _r=await window.pywebview.api.agent_send(_agArgs.messages,_agArgs.model,_agArgs.maxSteps,false,_agArgs.tools,_agArgs.opts);
      }catch(e){ai.content=(ai.content||'')+'⚠️ 错误：'+((e&&e.message)||e)}
      _agCur=null;window.__DFY_AGENT_ON=false;
      // 注意：error 事件已经把「半句话 + ⚠️ 错误」写进 ai.content 了。
      // 这里若用 = 覆盖，用户前面看到的那段话会当场消失——只补没写过的错误。
      if(_r&&_r.ok===false&&_r.error&&(ai.content||'').indexOf('⚠️ 错误')<0){
        ai.content=(ai.content||'')+(ai.content?'\n\n':'')+'⚠️ 错误：'+_r.error;
      }
    }else{
      window.__DFY_AGENT_ON=false;
      _trk('stream');
      const _res=await chatOnce(_body,ai,{think:dtThink});
      if(_res.error)ai.content='⚠️ 错误：'+_res.error;
      // 模型要工具：执行 → 回填 → 再请求，最多 4 步（步数上限在工具模块里）
      if(!_res.error&&_res.tool_calls&&_res.tool_calls.length&&typeof window.__dfyPump==='function'){
        try{await window.__dfyPump(_body,ai,_res.tool_calls,function(b,a){return chatOnce(b,a,{think:dtThink})},{maxSteps:4});}
        catch(e){ai.content+=(ai.content?'\n\n':'')+'⚠️ 工具循环出错：'+(e&&e.message||e)}
      }
    }
  }catch(e){ai.content+=(ai.content?'\n\n':'')+'⚠️ 错误：'+((e&&e.message)||e)}
  ai.pending=false;busy=false;toggleBtn();
  _trk('model-done');
  // 收尾（擦时间标记 / 挂表情图 / 心情 / 记忆提炼）已搬到 src/modules/finish.ts
  // 回退：window.__DFY_LEGACY_FINISH=true 或 localStorage.dfy_finish_legacy='1'
  const _FIN=window.__dfyFinish;
  if(_FIN&&typeof _FIN.afterSend==='function'&&!_FIN.legacyOn()){
    await _FIN.afterSend(ai,ctxText,MODEL,{
      resolveSticker:function(n){return window.pywebview.api.sticker_resolve(n)},
      pickSticker:function(t,head,n,m){return window.pywebview.api.sticker_pick(t,head,n,m)},
      moodJudge:function(c,r,k){try{window.pywebview.api.mood_judge(c,r,k)}catch(e){}},
      noteSpoke:function(){try{window.pywebview.api.speak_up_note_spoke()}catch(e){}},
      updateMood:function(){updateMoodWidget()},
      // 提炼这一步实际走的是 finish.ts（新链路），scope 必须在这里拼，之前只拼在老链路上，等于没生效
      reflect:function(conv,m){
        try{
          if((typeof currentMode==='function'?currentMode():'')==='clean')return;
          let _sc='global';
          try{const _pid=(typeof currentProjId==='function')?currentProjId():'';if(_pid)_sc='proj:'+_pid}catch(e){}
          window.pywebview.api.reflect_memory(conv,m,_sc).then(function(){}).catch(function(){});
        }catch(e){}
      },
      render:render,
      save:saveCurrentChat,
      messages:function(){return msgs}
    });
    _trk('finish');_trend('ok');
    return;
  }
  ai.content=stripTimeMarks(ai.content).trim();
  // —— 插件：回复里写了表情包代号就换成真图 ——
  await applyStickerTag(ai);
  saveCurrentChat();render();
  // —— 插件：模型没写代号时，单独让它挑一张（异步补图，不挡正文显示） ——
  try{
    const t=(ai.content||'');
    const longReply=t.length>220;               // 长篇/正式回答不挂表情包
    const bad=t.startsWith('⚠️')||t.startsWith('*[')||!t.trim();
    if(!ai.sticker&&!longReply&&!bad){
      window.pywebview.api.sticker_pick(ctxText,t.slice(0,600),10,MODEL).then(function(pk){
        if(pk&&pk.ok&&pk.path&&!ai.sticker){
          ai.sticker='file:///'+String(pk.path).replace(/\\/g,'/');
          render();saveCurrentChat();
        }
      }).catch(function(){});
    }
  }catch(e){}
  // —— 插件：每轮判一次心情、记一下"它说过话了" ——
  try{window.pywebview.api.mood_judge(ctxText,(ai.content||'').slice(0,2000),'chat');window.pywebview.api.speak_up_note_spoke()}catch(e){}
  try{updateMoodWidget()}catch(e){}
  // 后台静默提炼长期记忆（不打断对话）
  try{
    // 干净档（新对话）刻意不写记忆：它的定位就是「问完就走」，写进去等于又给后面的对话埋一次漂移
    const conv=msgs.slice(-8).map(m=>(m.role==='user'?'我：':'大肥鱼：')+(m.content||'')).join('\n');
    // 项目里的对话：提炼出的事实归到该项目（scope=proj:<id>），画像/偏好仍全局
    let _pscope='global';
    try{const _pid=(typeof currentProjId==='function')?currentProjId():'';if(_pid)_pscope='proj:'+_pid}catch(e){}
    if((typeof currentMode==='function'?currentMode():'')!=='clean')window.pywebview.api.reflect_memory(conv,MODEL,_pscope).then(()=>{}).catch(()=>{});
  }catch(e){}
  _trk('finish');_trend('ok');
}
// ================= 后端 agent 循环（Python 侧）的事件入口 =================
// 为什么搬到 Python：这里的 pump 挂在页面上，页面重载 / WebView2 还原 / 渲染抛错
// 都会让它断在半路，留下一个永远 pending 的气泡。放到 Python 里，前端只负责画。
// 单一路径，不同时跑两套：默认只走 Python 侧 agent_send(dfy_agent.run_stream)；
// 只有 DFY_LEGACY_LOOP=1 才退回旧前端 chatOnce + __dfyPump。
let _agCur=null,_agSeq=0,_agRenderT=0,_agQueue=[];
// 阶段 2c 执行单路径：默认一律走 Python 侧 agent_send（dfy_agent.run_stream），
// 旧路径 chatOnce + 前端 __dfyPump 只在 DFY_LEGACY_LOOP=1（后端注入
// window.__DFY_LEGACY_LOOP=true）时启用；localStorage 的 dfy_legacy_pump 不再能绕过。
function _agentModeOn(){
  try{
    const has=!!(window.pywebview&&window.pywebview.api&&window.pywebview.api.agent_send);
    if(_legacyLoopOn())return false;
    return has;
  }catch(e){return false}
}
function _agRender(){
  if(_agRenderT)return;
  _agRenderT=setTimeout(function(){
    _agRenderT=0;
    try{updateLast()}catch(e){}
    try{render()}catch(e){}
  },90);
}
// agent 循环（Python 侧）跑完一轮不会经过 send()，也就不会走 finish 里的记忆提炼。
// 结果是：开着 DSH 模式聊天，聊得再多记忆也不增长。这里给两条事件链路一个统一入口。
let _rfAt=0,_rfSig='';
window.__dfyReflectOnce=function(src, opts){
  try{
    opts=opts||{};
    if((typeof currentMode==='function'?currentMode():'')==='clean'&&!opts.msgs)return;
    const arr=opts.msgs||((typeof msgs!=='undefined'&&msgs)?msgs:[]);
    if(!arr||arr.length<2)return;
    const conv=arr.filter(function(x){
      return x.role==='user'||(x.role==='assistant'&&(x.content||'').trim());
    }).slice(-8).map(function(x){return (x.role==='user'?'我：':'大肥鱼：')+(x.content||'')}).join('\n');
    if(!conv.trim())return;
    // done 在不同路径上可能重复推（max_steps、双链路各一次），同一批内容只提炼一次
    const sig=arr.length+'|'+conv.length+(src||'');
    if(sig===_rfSig&&Date.now()-_rfAt<20000)return;
    _rfSig=sig;_rfAt=Date.now();
    // 归属三级：会话挂项目 → proj:<id>；DSH 工作区的活 → dsh 池；其余 → 全局
    let pid=opts.projId||'';
    if(!pid&&opts.chatId){
      try{const c=(chats||[]).find(function(x){return String(x.id)===String(opts.chatId)});if(c&&c.projId)pid=String(c.projId)}catch(e){}
    }
    if(!pid&&!opts.chatId){
      try{const p=(typeof currentProjId==='function')?currentProjId():'';if(p)pid=p}catch(e){}
    }
    const sc=pid?('proj:'+pid):(src==='dsh'?'dsh':'global');
    window.pywebview.api.reflect_memory(conv,MODEL,sc).then(function(){}).catch(function(){});
  }catch(e){}
};
window.__dfyOnAgent=function(kind,data){
  // 事件怎么改会话已搬到 src/modules/agentEvents.ts（状态仍在这里：_agCur/_agSeq/_agQueue）
  // 回退：window.__DFY_LEGACY_AGEV=true 或 localStorage.dfy_agev_legacy='1'
  const AE=window.__dfyAgentEvents;
  if(AE&&typeof AE.handle==='function'&&!AE.legacyOn()){
    return AE.handle(kind,data,{
      cur:function(){return _agCur},
      msgs:function(){return msgs},
      bumpSeq:function(){return ++_agSeq},
      queue:function(){return _agQueue},
      ctxApplyUsage:ctxApplyUsage,
      agRender:_agRender,
      model:function(){return MODEL},
      now:function(){return Date.now()}
    });
  }
  data=data||{};
  const ai=_agCur;
  if(!ai)return;
  try{
    if(kind==='delta'){
      if(data.text){ai.content=(ai.content||'')+data.text;_agRender()}
      return;
    }
    if(kind==='run'){
      _agSeq++;
      const name=String(data.name||'工具'),args=data.args||{};
      const id='dfy_call_'+Date.now()+'_'+_agSeq;
      const row={role:'tool',tool_name:name,tool_call_id:id,content:'',ts:Date.now(),state:'run',
        rule:String(data.rule||''),why:String(data.why||''),tool_args:args};
      // 插在当前回答之前：历史顺序必须是 user → assistant(tool_calls) → tool → 回答，
      // 否则下一轮把 role:"tool" 发上去，模型会说"找不到对应的调用"。
      const at=Math.max(0,msgs.length-1);
      msgs.splice(at,0,{role:'assistant',content:'',tool_calls:[{id:id,type:'function',function:{name:name,arguments:JSON.stringify(args)}}],ts:Date.now()},row);
      _agQueue.push(row);
    }else if(kind==='result'){
      const row=_agQueue.shift();
      if(row){row.state=(data.ok===false?'err':'ok');row.content=String(data.content||'')||'（工具执行完成，但没有输出）'}
    }else if(kind==='skip'){
      // 两种情况都走 skip：同一工具同参数重复（reason 空）、或本轮工具时间到上限（reason=budget）
      const name=String(data.name||'工具');
      const content=String(data.reason||'')==='budget'
        ?'这一轮工具时间到上限了，这一步没执行；模型直接接着收尾回答。'
        :'这一步和前面完全相同，跳过没重复执行。';
      const at=Math.max(0,msgs.length-1);
      msgs.splice(at,0,{role:'tool',tool_name:name,tool_call_id:'dfy_skip_'+Date.now()+'_'+(_agSeq++),
        content:content,ts:Date.now(),state:'ok',tool_args:data.args||{}});
    }else if(kind==='deny'){
      const name=String(data.name||'工具');
      const at=Math.max(0,msgs.length-1);
      msgs.splice(at,0,{role:'tool',tool_name:name,tool_call_id:'dfy_deny_'+Date.now()+'_'+(_agSeq++),
        content:'按当前工具策略（tools_policy.json）没有放行，这一步没执行。',ts:Date.now(),state:'deny',
        rule:String(data.rule||''),why:String(data.why||''),tool_args:data.args||{}});
    }else if(kind==='meta'){
      ctxApplyUsage(data.prompt_eval_count||0,data.eval_count||0,data.prompt_cache_count||0,data.ms||0);
      if(ai)ai.meta={ctx:data.prompt_eval_count||0,out:data.eval_count||0,ms:data.ms||0,model:MODEL};
    }else if(kind==='done'){
      if(!(ai.content||'').trim()&&data.answer)ai.content=data.answer;
      // 查两个写法：「步数上限」是本处文案，前端 pump（tools.ts）追加的是「N 步上限」，不含「步数上限」四个字。
      // 两边都查，跨路径重复推 done 时才不会叠加两条。（与 src/modules/agentEvents.ts 保持一致）
      const _c=ai.content||'';
      if(data.stopped==='max_steps'&&_c.indexOf('步上限')<0&&_c.indexOf('步数上限')<0)
        ai.content=(ai.content||'')+'\n\n（工具调用到了步数上限，先停在这里。要接着做就跟我说一声。）';
      ai.pending=false;
      if(data.messages&&data.messages.length)window.__dfyLastMessages=data.messages;
      try{if(window.__dfyReflectOnce)window.__dfyReflectOnce(dshMode?'dsh':'')}catch(e){}
    }else if(kind==='error'){
      // 模型中途挂了：先留住它已经说出口的话，再补错误，最后必须放掉 pending
      if(!(ai.content||'').trim()&&data.answer)ai.content=String(data.answer);
      ai.content=(ai.content||'')+(ai.content?'\n\n':'')+'⚠️ 错误：'+(data.error||'未知错误');
      ai.pending=false;
    }
  }catch(e){ console.warn('[agent] 事件处理出错',kind,e) }
  _agRender();
};
// 单轮请求：发一次、把流解析到底。工具循环要反复调用它。
// 实现全在 src/modules/chat.ts：默认走 hooks 版 chatOnce；__DFY_LEGACY_CHAT 打开时
// 走 rawOnce（老实现原样搬过去那份，直接改 ai.content / ai.meta）。
async function chatOnce(body,ai,opts){
  const _wantThink=!!(opts&&opts.think);
  const M=window.__dfyChat;
  if(!M||typeof M.chatOnce!=='function')return {tool_calls:[],stopped:true,error:'聊天模块没加载'};
  if(typeof M.legacyOn==='function'&&M.legacyOn()&&typeof M.rawOnce==='function'){
    return M.rawOnce({url:API+'/api/chat',body:body,
      signal:(abortCtrl&&abortCtrl.signal)||undefined,
      wantThink:_wantThink,ai:ai,onTick:updateLast,
      applyUsage:ctxApplyUsage,model:MODEL});
  }
  let _calls=[];
  const r=await M.chatOnce({url:API+'/api/chat',body:body,
    signal:(abortCtrl&&abortCtrl.signal)||undefined,
    hooks:{
      onDelta:function(t){ai.content+=t},
      onThink:function(t){if(_wantThink)ai.think+=t},
      onToolCalls:function(c){_calls=c},
      onTick:function(){updateLast()},
      onUsage:function(u){
        const _ms=Date.now()-(ai._t0||Date.now());
        if(u&&u.prompt){ctxApplyUsage(u.prompt,u.eval||0,u.cache||0,_ms);
          ai.meta={ctx:u.prompt,out:u.eval||0,cache:u.cache||0,ms:_ms,model:MODEL}}
      }
    }});
  if(r.aborted){ai.content+='\n\n*[已停止]*';return {tool_calls:[],stopped:true,error:null}}
  if(r.error)return {tool_calls:[],stopped:true,error:r.error};
  return {tool_calls:r.tool_calls||[],stopped:false,error:null};
}
function exportChat(){let md='# 大肥鱼AI 对话记录\n\n';msgs.forEach(m=>{if(m.role==='user')md+='## 我\n\n'+m.content+'\n\n';else if(m.content)md+='## 大肥鱼AI\n\n'+m.content+'\n\n'});const blob=new Blob([md],{type:'text/markdown'});const a=document.createElement('a');a.href=URL.createObjectURL(blob);a.download='大肥鱼对话.md';a.click()}
// ================= 插入文件（📎 按钮 / 拖拽 共用；豆包式附件卡片） =================
// 2026-12-18：WebView2 里拖拽的 File 拿不到 f.path，聊天框等于插不进文件；
// 现在点 📎 弹系统文件选择框（后端 attach_pick），选中的文件以卡片贴在输入框上方
// （图标 + 文件名 + 大小 + × 移除，图片显示缩略图），随这条消息一起发出。
function _attachSize(n){n=Number(n)||0;if(!n)return'';return n>=1048576?(n/1048576).toFixed(1)+' MB':n>=1024?Math.round(n/1024)+' KB':n+' B'}
function _attachIcon(name){
  const e=(String(name).match(/\.[^.]+$/)||[''])[0].toLowerCase();
  if(e==='.epub')return'📖'; if(e==='.docx'||e==='.doc')return'📝'; if(e==='.pdf')return'📕';
  if(e==='.txt'||e==='.md')return'📄'; if(e==='.json'||e==='.csv'||e==='.xlsx')return'📊';
  if(/^\.(png|jpe?g|webp|bmp|gif)$/.test(e))return'🖼️'; return'📎';
}
function _attachBar(){
  let b=document.getElementById('attachBar');
  if(!b){b=document.createElement('div');b.id='attachBar';b.className='attach-bar';
    const box=document.querySelector('.box');if(box&&box.parentNode)box.parentNode.insertBefore(b,box);}
  return b;
}
function addPendingFile(path,name,size){
  if(!path) return false;
  if(pendingFiles.indexOf(path)>=0) return true;
  pendingFiles.push(path);
  name=name||String(path).split(/[\\/]/).pop();
  const bar=_attachBar();
  bar.querySelectorAll('.attach-card').forEach(function(c){if(c.dataset.path===path)c.remove()});
  const card=document.createElement('div');card.className='attach-card';card.dataset.path=path;card.title=path;
  const ico=document.createElement('span');ico.className='attach-ico';ico.textContent=_attachIcon(name);
  const meta=document.createElement('span');meta.className='attach-meta';
  const nm=document.createElement('span');nm.className='attach-name';nm.textContent=name;
  const sz=document.createElement('span');sz.className='attach-size';sz.textContent=_attachSize(size)||'待发送';
  meta.appendChild(nm);meta.appendChild(sz);
  const x=document.createElement('button');x.className='attach-x';x.type='button';x.title='移除这个附件';x.textContent='×';
  x.onclick=function(ev){ev.stopPropagation();const i=pendingFiles.indexOf(path);if(i>=0)pendingFiles.splice(i,1);card.remove();};
  card.appendChild(ico);card.appendChild(meta);card.appendChild(x);
  bar.appendChild(card);
  if(/\.(png|jpe?g|webp|bmp|gif)$/i.test(String(path))){
    try{window.pywebview.api.read_image(path).then(function(r){
      if(r&&r.ok&&r.b64){const img=document.createElement('img');img.src='data:image/jpeg;base64,'+r.b64;ico.textContent='';ico.appendChild(img);}
    }).catch(function(){});}catch(e){}
  }
  return true;
}
function clearPendingFiles(){
  pendingFiles=[];
  const bar=document.getElementById('attachBar');if(bar)bar.innerHTML='';
  document.querySelectorAll('.attach-chip').forEach(function(n){n.remove()});
  const pb=document.getElementById('previewBar');if(pb){pb.style.display='none';pb.innerHTML=''}
}
async function doInsertFile(){
  try{
    if(!window.pywebview||!window.pywebview.api||!window.pywebview.api.attach_pick){alert('插入文件接口未就绪（主程序未重启或版本旧）');return;}
    const r=await window.pywebview.api.attach_pick();
    if(!r||!r.ok){if(r&&r.cancelled)return;alert((r&&r.error)||'打不开文件选择框');return;}
    (r.files||[]).forEach(function(f){addPendingFile(f.path,f.name,f.size)});
    const inp=document.getElementById('input');if(inp)inp.focus();
  }catch(e){alert('插入文件失败：'+e)}
}
let dragDepth=0;
document.addEventListener('dragenter',e=>{e.preventDefault();dragDepth++;document.getElementById('dropHint').style.display='flex'});
document.addEventListener('dragleave',e=>{e.preventDefault();dragDepth--;if(dragDepth<=0){dragDepth=0;document.getElementById('dropHint').style.display='none'}});
document.addEventListener('dragover',e=>e.preventDefault());
document.addEventListener('drop',e=>{e.preventDefault();dragDepth=0;document.getElementById('dropHint').style.display='none';
  for(const f of e.dataTransfer.files){
    if(f.path){addPendingFile(f.path,f.name,f.size)}
    else{alert('拖拽拿不到文件路径（WebView2 限制）。请点输入框左侧的 📎 按钮插入文件。');break}
  }});
// 输入框随内容自动增高（最多约 9 行 / 220px，超出内部滚动）；发送/清空后收回一行
function growInput(){
  const inp=document.getElementById('input');
  if(!inp) return;
  const maxH=220;
  inp.style.height='auto';
  const sh=inp.scrollHeight||0;
  inp.style.height=Math.max(28,Math.min(sh,maxH))+'px';
  inp.style.overflowY=sh>maxH?'auto':'hidden';
}
// Ctrl+Enter：工作模式下按反着的跟进行为发（默认列队时 = 插队；反过来同理）
document.getElementById('input').addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.shiftKey){e.preventDefault();const W=window.__dfyWork;if(W&&W.isOn())window.__dfySendMode=(e.ctrlKey||e.metaKey)?(W.follow()==='guide'?'queue':'guide'):undefined;send();window.__dfySendMode=undefined}});
(function(){const inp=document.getElementById('input');if(inp){inp.addEventListener('input',growInput);growInput();}})();
window.addEventListener('resize',growInput);


// ================= 上下文用量面板 =================
// 总量用 Ollama 真实返回的 prompt_eval_count；分项按各部分文本加权字符数分摊到这个真实总量上。
// 中文字符≈1.4 token、英文/符号≈0.35 token（qwen 系经验值），够反映构成比例。
function _tokWeight(s){
  s=String(s||'');if(!s)return 0;
  const cn=(s.match(/[\u4e00-\u9fff]/g)||[]).length;
  const other=s.length-cn;
  return cn*1.4+other*0.35;
}
// 把系统提示词按标记拆成 基础系统 / 工具子智能体 / 技能表情包 / 连接器MCP
function _splitSys(sys){
  sys=String(sys||'');
  // 找出所有"工具/技能/连接器"标记的起点，按顺序把文本切成段；每段按它开头的标记归类，
  // 标记之外的文字（语言/人格/身份/本轮说明）都归系统提示词。
  const rules=[
    {key:'tools',re:/【(?:今天是|联网搜索结果|联网能力说明|用户电脑目录扫描结果|这台电脑的环境信息)|你"此刻对这台电脑的体感/g},
    {key:'skills',re:/【(?:表情包|用户发的表情包)|下面这几张你这次用得上/g},
    {key:'mcp',re:/连接器及MCP/g},
    {key:'system',re:/【(?:你的人格设定|当前为专业模式|同系列产品)|【这一轮】/g}
  ];
  const cuts=[];
  rules.forEach(function(g){
    g.re.lastIndex=0;let m;
    while((m=g.re.exec(sys))!==null){
      cuts.push({i:m.index,key:g.key});
      if(g.re.lastIndex<=m.index)g.re.lastIndex=m.index+1;  // 防死循环
    }
  });
  cuts.sort(function(a,b){return a.i-b.i});
  const out={system:'',tools:'',skills:'',mcp:''};
  if(!cuts.length){out.system=sys;return out}
  out.system=sys.slice(0,cuts[0].i);          // 第一个标记之前 = 系统基础设定
  for(let k=0;k<cuts.length;k++){
    const start=cuts[k].i,end=(k+1<cuts.length)?cuts[k+1].i:sys.length;
    out[cuts[k].key]+=sys.slice(start,end);   // 该标记到下一标记之间归对应类别
  }
  return out;
}
// 响应回来后：写入真实 token 并按权重分摊出各分项
// cached：这一轮有多少 prompt token 命中了服务端缓存（DeepSeek/豆包/Anthropic 都会报，
// 本地 Ollama 不报——不报就是 0，界面上显示「—」而不是编一个数）。
function ctxApplyUsage(promptCount,evalCount,cached,ms){
  try{
    // 分摊算法已搬到 src/modules/ctx.ts（纯函数，能单独验"分项加起来必须等于总数"）
    const _C=window.__dfyCtx;
    if(_C&&typeof _C.applyUsage==='function'){
      const r=_C.applyUsage(CTX,promptCount,evalCount,cached,ms);
      CTX.total=r.total;CTX.output=r.output;CTX.parts=r.parts;CTX.at=r.at;CTX.cached=r.cached;
      if(r.ms)CTX.ms=r.ms;
      refreshCtxBtn();
      const _p=document.getElementById('ctxPanel');
      if(_p&&_p.classList.contains('on'))renderCtxPanel();
      return;
    }
    const base=CTX._baseSystem!=null?CTX._baseSystem:CTX.sysText;
    const w={
      system:_tokWeight(base),tools:_tokWeight(CTX.toolText),
      chat:_tokWeight(CTX.chatText),skills:_tokWeight(CTX.skillText),
      mcp:_tokWeight(CTX._mcp)
    };
    const sum=w.system+w.tools+w.chat+w.skills+w.mcp;
    const T=Math.max(0,Math.round(promptCount||0));
    const parts={};
    Object.keys(w).forEach(function(k){parts[k]=sum>0?Math.round(T*w[k]/sum):0});
    // 分摊误差补到最大的一项，保证加总=真实总数
    let diff=T-Object.keys(parts).reduce((a,k)=>a+parts[k],0);
    if(diff!==0){let big='system';Object.keys(parts).forEach(k=>{if(parts[k]>parts[big])big=k});parts[big]+=diff}
    CTX.total=T;CTX.output=Math.round(evalCount||0);CTX.parts=parts;CTX.at=Date.now();
    CTX.cached=Math.max(0,Math.round(cached||0));
    if(typeof ms==='number'&&ms>0)CTX.ms=ms;
    refreshCtxBtn();
    if(document.getElementById('ctxPanel')&&document.getElementById('ctxPanel').classList.contains('on'))renderCtxPanel();
  }catch(e){}
}
// 缓存命中率：命中数 / 输入总数。服务商没报就是 null，让界面老实显示「—」
function ctxCachePct(){
  if(!CTX.cached||!CTX.total)return null;
  return Math.round(CTX.cached/CTX.total*100);
}
// 生成速度：输出 token / 秒
function ctxTokPerSec(){
  if(!CTX.output||!CTX.ms)return null;
  return Math.round(CTX.output/(CTX.ms/1000)*10)/10;
}
function ctxPct(){return CTX.total?Math.min(100,CTX.total/CTX_LIMIT*100):0}
// —— 上下文窗口拨杆（按模型动态适配）——
function _ctxLabel(n){
  const M=window.__dfyCtxPanel;
  if(M&&!M.legacyOn()) return M.ctxLabel(n);
  return n>=1024?(n/1024)+'K':String(n);
}
function _curModel(){
  const M=window.__dfyCtxPanel;
  if(M&&!M.legacyOn()) return M.curModel(MODELS,MODEL);
  return MODELS.find(m=>m.id===MODEL)||null;
}
// 这个地址是不是指向本机（127.0.0.1 / localhost / ::1 / 0.0.0.0）。
// 判定「数据会不会离开本机」只看它——enabled 只说明走不走兼容代理这条路。
function _dfyLocalBase(u){
  const s=String(u||'').trim().toLowerCase();
  if(!s)return false;
  const m=s.match(/^[a-z][a-z0-9+.-]*:\/\/([^/?#]+)/);
  const hp=m?m[1]:s;
  if(hp.charAt(0)==='['){const e=hp.indexOf(']');if(e>0)return hp.slice(1,e)==='::1'}
  const host=hp.split(':')[0];
  return host==='127.0.0.1'||host==='localhost'||host==='::1'||host==='0.0.0.0';
}
function _dfyHost(u){
  const s=String(u||'').trim();if(!s)return '';
  const m=s.match(/^[a-z][a-z0-9+.-]*:\/\/([^/?#]+)/);
  return (m?m[1]:s.split('/')[0]).replace(/\/+$/,'');
}
function _isCloudModel(){
  const M=window.__dfyCtxPanel;
  if(M&&!M.legacyOn()) return M.isCloudModel(cloudEnabled,MODELS,MODEL);
  return !!(cloudEnabled||(_curModel()&&_curModel().cloud));
}
// 当前模型的上下文窗口上限：本地用预设表，云端用模型配置的 context
function modelCtxCap(){
  const M=window.__dfyCtxPanel;
  if(M&&!M.legacyOn()) return M.ctxCap(_curModel());
  const m=_curModel();
  const cap=(m&&m.ctx)?m.ctx:32768;
  return cap;
}
// 这个模型下拨杆可选的档位（不超过它的上限）
function ctxStepsForModel(){
  const M=window.__dfyCtxPanel;
  if(M&&!M.legacyOn()) return M.stepsForCap(modelCtxCap(),CTX_STEPS);
  const cap=modelCtxCap();
  const steps=CTX_STEPS.filter(n=>n<=cap);
  if(!steps.length)steps.push(Math.min(8192,cap));
  return steps;
}
function syncCtxRangeUI(){
  const steps=ctxStepsForModel(),cap=modelCtxCap();
  const M=window.__dfyCtxPanel;
  const p=M.rangePlan(CTX_LIMIT,cap,steps);
  CTX_LIMIT=p.limit;
  const r=document.getElementById('ctxRange');
  if(r){r.max=String(steps.length-1);r.value=String(p.idx)}
  const lab=document.getElementById('ctxLimitLabel');if(lab)lab.textContent=_ctxLabel(CTX_LIMIT);
  const ticks=document.querySelectorAll('.ctx-ticks span');
  ticks.forEach(function(t,i){t.textContent=_ctxLabel(steps[i]||CTX_STEPS[i]||CTX_LIMIT);t.style.display=(i<steps.length)?'':'none'});
  const note=document.getElementById('ctxSliderNote');
  if(note) note.textContent=M.sliderNote(MODEL,cap,CTX_LIMIT,_isCloudModel());
  return;
}
function onCtxSlider(v){
  const steps=ctxStepsForModel();
  const n=steps[parseInt(v,10)]||CTX_LIMIT;
  const M=window.__dfyCtxPanel;
  const lab=document.getElementById('ctxLimitLabel');if(lab)lab.textContent=_ctxLabel(n);
  const note=document.getElementById('ctxSliderNote');
  if(note)note.textContent=(M&&!M.legacyOn())?M.dragNote(n,CTX_LIMIT):((n>CTX_LIMIT?'调大到 ':'调小到 ')+_ctxLabel(n)+' ——松手后生效');
}
async function commitCtxSlider(v){
  const steps=ctxStepsForModel();
  const n=steps[parseInt(v,10)]||CTX_LIMIT;
  if(n===CTX_LIMIT){syncCtxRangeUI();return}
  CTX_LIMIT=n;
  try{
    // 按模型记住这个值
    const map=await window.pywebview.api.load_setting('ctx_size_map')||{};
    map[MODEL]=n;
    window.pywebview.api.save_setting('ctx_size_map',map);
    // 本地模型：让后端 llm_params 跟着变；云端只前端记着（代理不吃 num_ctx）
    if(!_isCloudModel())await window.pywebview.api.set_ctx_size(n);
  }catch(e){}
  refreshCtxBtn();syncCtxRangeUI();
  if(document.getElementById('ctxPanel')&&document.getElementById('ctxPanel').classList.contains('on'))renderCtxPanel();
}
async function initCtxLimit(){
  // 先读这个模型上次记住的值；没有就用它的默认档位（8192 或上限内最近档）
  let saved=0;
  try{
    const map=await window.pywebview.api.load_setting('ctx_size_map')||{};
    saved=Number(map[MODEL])||0;
  }catch(e){}
  const steps=ctxStepsForModel(),cap=modelCtxCap();
  // 注意：绝不拿后端全局 get_ctx_size() 当回退——那是"上一个模型"设的值，
  // 会把 A 模型的窗口错误地带到从没设过的 B 模型上。没有记忆就用本模型默认档 8K。
  CTX_LIMIT=(function(){
    const M=window.__dfyCtxPanel;
    if(M&&!M.legacyOn()) return M.initLimit(Number(saved)||0,steps);
    return (saved&&steps.indexOf(saved)>=0)?saved:(steps.indexOf(8192)>=0?8192:steps[steps.length-1]);
  })();
  // 本地模型：同步后端 llm_params，保证主对话/插件 num_ctx 一致
  if(!_isCloudModel()){
    try{await window.pywebview.api.set_ctx_size(CTX_LIMIT)}catch(e){}
  }
  syncCtxRangeUI();refreshCtxBtn();
  if(document.getElementById('ctxPanel')&&document.getElementById('ctxPanel').classList.contains('on'))renderCtxPanel();
}
function refreshCtxBtn(){
  const b=document.getElementById('ctxBtn');if(!b)return;
  const M=window.__dfyCtxPanel;
  b.textContent=M.btnText(ctxPct());
  b.title=M.btnTitle(CTX.total,CTX_LIMIT,CTX.at);
  return;
}
function toggleCtxPanel(force){
  const p=document.getElementById('ctxPanel');if(!p)return;
  const want=(force===undefined)?!p.classList.contains('on'):!!force;
  p.classList.toggle('on',want);
  if(want)renderCtxPanel();
}
function renderCtxPanel(){
  const el=document.getElementById('ctxBody');if(!el)return;
  const M=window.__dfyCtxPanel;
  el.innerHTML=M.panelHtml({
    pct:ctxPct(),used:CTX.total,limit:CTX_LIMIT,parts:CTX.parts,
    cloud:_isCloudModel(),cp:ctxCachePct(),tps:ctxTokPerSec(),
    output:CTX.output,cached:CTX.cached,
    modelShort:((_curModel()&&_curModel().short)||CTX.model||'')
  });
  return;
}

// ================= QQ 对话检测框 =================
let QQ_TIMER=null,QQ_LAST=0,QQ_CFG_LOADED=false,QQ_SHOT_T=0,QQ_SHOT_B=false,QQ_NOPOST=0;
function toggleQQPanel(force){
  const p=document.getElementById('qqPanel');if(!p)return;
  const _M=window.__dfyQQPanel;
  const want=(_M&&!_M.legacyOn())?_M.wantOn(force,p.classList.contains('on')):((force===undefined)?!p.classList.contains('on'):!!force);
  p.classList.toggle('on',want);
  if(want){qqRefresh();if(!QQ_TIMER)QQ_TIMER=setInterval(qqRefresh,4000)}
  else if(QQ_TIMER){clearInterval(QQ_TIMER);QQ_TIMER=null}
}
// —— QQ 空间「圈子」面板开关（2026-12-13 补的 DOM 入口；qz* 逻辑本来就有，只是没地方打开）——
function toggleQzPanel(force){
  const p=document.getElementById('qzPanel');if(!p)return;
  const want=(force===undefined)?!p.classList.contains('on'):!!force;
  p.classList.toggle('on',want);
  if(want){
    const q=document.getElementById('qqPanel');if(q)q.classList.remove('on');
    try{qzLoadCfg()}catch(e){}
    try{qzRefresh()}catch(e){}
  }
}async function qqRefresh(){
  if(document.hidden)return;
  let st=null,ls=null;
  try{st=await window.pywebview.api.qq_status()}catch(e){}
  try{ls=await window.pywebview.api.qq_launch_state()}catch(e){}
  const dot=document.getElementById('qqDot'),sd=document.getElementById('qqStatus');
  const sb=document.getElementById('qqStartBtn'),modeEl=document.getElementById('qqMode');
  const lb=document.getElementById('qqLoginBtn');
  const M=window.__dfyQQPanel, useM=!!(M&&!M.legacyOn());
  if(!st||!st.ok){if(dot)dot.className=useM?M.DOT_OFF:'qq-dot';if(sd)sd.textContent=useM?M.statusFail(st):('状态读取失败：'+((st&&st.error)||'接口不可用'));return}
  const on=!!st.online, login=st.login||{}, logged=!!login.user_id;
  if(dot)dot.className=useM?M.dotClass(on):('qq-dot'+(on?' on':''));
  if(sb)sb.textContent=useM?M.startBtnText(on):(on?'桥接已启动':'启动服务');
  if(lb){
    if(useM){const _b=M.loginBtn(ls,logged);lb.disabled=_b.disabled;lb.textContent=_b.text}
    else{lb.disabled=!!(ls&&ls.running);lb.textContent=(ls&&ls.running)?'登录中…':(logged?'🔁 重新登录':'🚀 一键登录 QQ')}
  }
  if(modeEl)modeEl.textContent=useM?M.modeText(st):((st.brain_mode==='desktop'?'🧠 桌面大脑':(st.brain_mode||'独立大脑'))+(st.embedded?' · 内嵌':''));
  if(sd){
    if(useM){
      const sp=M.statusPlan(st,ls);
      sd.textContent=sp.text;
      sd.style.color=sp.color;
    }else if(ls&&(ls.running||ls.error)){
      const pre=ls.error?'❌ ':(logged?'✅ ':'⏳ ');
      sd.textContent=pre+(ls.msg||ls.step||'处理中…')+(ls.running?'（'+(ls.elapsed||0)+' 秒）':'');
      sd.style.color=ls.error?'#e08080':'';
    }else{
      sd.style.color='';
      const bits=[];
      bits.push(st.qq_running?('QQ 进程 '+(st.qq_count||1)+' 个'):'QQ 客户端没开');
      bits.push(st.bot_alive?'机器人实例在':'机器人实例没起');
      bits.push(st.onebot_api?'OneBot 通':'OneBot 未通');
      bits.push(logged?('已登录 '+(login.nickname||login.user_id)):'未登录');
      sd.textContent=(on&&logged?'✅ ':'⚠ ')+bits.join(' · ')
        +' · 表情包 '+(st.sticker_count||0)+' 张'
        +(st.post_count===0&&st.onebot_api?' · <span style="color:#e0b060">⚠ 收消息通道没通（点插件中心→QQ 对话→修复上报）</span>':'')
        +(st.need_relogin?' · <span style="color:#e05050">⚠ OneBot 断了，需要重登 QQ（会自动重试）</span>':'')
        +(st.slow_model?' · <span style="color:#e0b060">主模型超时，暂用兜底小模型</span>':'')
        +(on&&logged?'':'　→ 点「🚀 一键登录 QQ」自动搞定');
    }
  }
  // 没登录时把机器人 QQ 窗口的画面（二维码）显示出来；绝不截你自己在用的号
  const wrap=document.getElementById('qqQrWrap'),img=document.getElementById('qqQr');
  const needQr=useM?M.qrNeed(st,ls,logged):(!logged&&(!!st.bot_alive||!!(ls&&ls.need_qr)));
  if(wrap)wrap.style.display=needQr?'':'none';
  if(needQr&&img&&Date.now()-QQ_SHOT_T>2500&&!QQ_SHOT_B){
    QQ_SHOT_T=Date.now();QQ_SHOT_B=true;
    window.pywebview.api.qq_login_shot().then(function(r){
      if(r&&r.ok)img.src=r.data;
      QQ_SHOT_B=false;
    }).catch(function(){QQ_SHOT_B=false});
  }
  // 回填配置勾选（只在面板打开时读一次）
  if(!QQ_CFG_LOADED){
    QQ_CFG_LOADED=true;
    try{
      const a=window.pywebview.api;
      const auto=await a.load_setting('qq_autostart'),emo=await a.load_setting('qq_stickers'),bm=await a.load_setting('qq_brain_mode');
      const ae=document.getElementById('qqAuto'),ee=document.getElementById('qqEmo'),bs=document.getElementById('qqBrain');
      const f=useM?M.cfgFill(auto,emo,bm):{auto:String(auto)==='1',emo:String(emo)!=='0',brain:bm||'desktop'};
      if(ae)ae.checked=f.auto;
      if(ee)ee.checked=f.emo;
      if(bs)bs.value=f.brain;
    }catch(e){}
  }
  // 消息流
  const box=document.getElementById('qqMsgs');
  if(!box)return;
  if(useM){
    const mp=M.msgsPlan(st);
    if(mp.sig===QQ_LAST)return;   // 没变化不重绘，避免滚动跳动
    QQ_LAST=mp.sig;
    box.innerHTML=mp.html;
    if(mp.empty)return;
    box.scrollTop=box.scrollHeight;
    return;
  }
  const list=(st.recent||[]).slice(-40);
  const sig=list.map(m=>m.t+m.dir+m.text).join('|');
  if(sig===QQ_LAST)return;   // 没变化不重绘，避免滚动跳动
  QQ_LAST=sig;
  if(!list.length){box.innerHTML='<div class="qq-empty">还没有消息。启动服务后，QQ 里发消息就会显示在这里。</div>';return}
  box.innerHTML=list.map(m=>{
    const cls=m.dir==='out'?'out':'in';
    const esc=s=>String(s||'').replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
    return '<div class="qq-msg '+cls+'"><span class="who">'+esc(m.t)+(m.who?' · '+esc(m.who):'')+'</span>'
      +esc(m.text)+(m.sticker?'<div class="stk">🖼 '+esc(m.sticker)+'</div>':'')+'</div>';
  }).join('');
  box.scrollTop=box.scrollHeight;
}
async function qqLogin(){
  const M=window.__dfyQQPanel, useM=!!(M&&!M.legacyOn());
  const lb=document.getElementById('qqLoginBtn');
  if(lb){lb.disabled=useM?M.LOGIN_BUSY.disabled:true;lb.textContent=useM?M.LOGIN_BUSY.text:'登录中…'}
  let r=null;
  try{r=await window.pywebview.api.qq_launch(false)}catch(e){r={ok:false,error:e.message}}
  if(r&&!r.ok&&r.need_confirm){
    const ok=confirm(useM?M.needConfirm(r.count):('机器人要独占 QQ 客户端才能注入 NapCat。\n\n现在开着 QQ（约 '+r.count+' 个窗口），会被一起关掉——你自己的号也会下线，登录好之后可以再开回来。\n\n继续？'));
    if(!ok){if(lb){lb.disabled=useM?M.LOGIN_IDLE.disabled:false;lb.textContent=useM?M.LOGIN_IDLE.text:'🚀 一键登录 QQ'}return}
    try{r=await window.pywebview.api.qq_launch(true)}catch(e){r={ok:false,error:e.message}}
  }
  if(r&&!r.ok){
    alert(useM?M.launchFailAlert(r):('启动失败：'+(r.error||'未知')+'\n可以在「插件中心 → QQ 对话」里改 QQ 路径/NapCat 目录。'));
    if(lb){lb.disabled=useM?M.LOGIN_IDLE.disabled:false;lb.textContent=useM?M.LOGIN_IDLE.text:'🚀 一键登录 QQ'}
    return;
  }
  // 登录过程用 1.5 秒的节奏刷，二维码能尽快出来
  const t=setInterval(qqRefresh,1500);
  setTimeout(function(){clearInterval(t)},180000);
  setTimeout(qqRefresh,600);
}
async function qqStart(){
  const M=window.__dfyQQPanel, useM=!!(M&&!M.legacyOn());
  const b=document.getElementById('qqStartBtn');if(b)b.textContent='启动中…';
  try{const r=await window.pywebview.api.qq_start('onebot');if(r&&!r.ok)alert(useM?M.startFail(r):('启动失败：'+(r.error||'未知错误')))}catch(e){alert(useM?M.startFailErr(e.message):('启动失败：'+e.message))}
  setTimeout(qqRefresh,1200);
}
async function qqStop(){
  try{await window.pywebview.api.qq_stop()}catch(e){}
  setTimeout(qqRefresh,800);
}
async function qqDoSend(){
  const M=window.__dfyQQPanel, useM=!!(M&&!M.legacyOn());
  const target=document.getElementById('qqTarget').value.trim();
  const text=document.getElementById('qqText').value.trim();
  const sticker=document.getElementById('qqSticker').value.trim();
  const kind=document.getElementById('qqKind').value;
  const bad=useM?M.sendGuard(target,text,sticker):(!target?'请填 QQ号/群号':((!text&&!sticker)?'写点什么，或填个表情名':''));
  if(bad){alert(bad);return}
  let r=null;
  try{r=await window.pywebview.api.qq_send(target,text,kind,sticker)}catch(e){}
  if(r&&r.ok){document.getElementById('qqText').value='';document.getElementById('qqSticker').value='';setTimeout(qqRefresh,600)}
  else alert(useM?M.sendFail(r):('发送失败：'+((r&&r.error)||'服务未启动？')));
}
async function qqSaveCfg(){
  try{
    const a=window.pywebview.api;
    const autoOn=document.getElementById('qqAuto').checked;
    try{await a.qq_set_autostart(autoOn)}catch(e){await a.save_setting('qq_autostart',autoOn?'1':'0')}
    await a.save_setting('qq_stickers',document.getElementById('qqEmo').checked?'1':'0');
    await a.save_setting('qq_brain_mode',document.getElementById('qqBrain').value);
    if(document.getElementById('qqPanel').classList.contains('on')){
      try{await a.qq_reload()}catch(e){}
    }
  }catch(e){}
}
async function qqReload(){
  const M=window.__dfyQQPanel, useM=!!(M&&!M.legacyOn());
  let r=null;try{r=await window.pywebview.api.qq_reload()}catch(e){}
  alert(useM?M.reloadMsg(r):(r&&r.ok?'已重载人格/记忆/表情包':'重载失败：'+((r&&r.error)||'未启动？')));
  qqRefresh();
}

// ================= 本地插件 UI：心情挂饰 + 主动搭话 =================
(function(){
  const st=document.createElement('style');
  st.textContent='#moodWidget{position:fixed;right:18px;bottom:18px;z-index:9000;display:none;align-items:center;gap:6px;padding:6px 12px;border-radius:20px;background:rgba(255,255,255,.94);box-shadow:0 4px 16px rgba(0,0,0,.18);cursor:pointer;font-size:13px;color:#333;user-select:none}'
   +'#moodWidget .mw-face{font-size:18px}'
   +'#moodPanel{position:fixed;right:18px;bottom:62px;z-index:9000;display:none;width:290px;max-height:56vh;overflow:auto;padding:14px 16px;border-radius:14px;background:#fff;color:#333;box-shadow:0 10px 34px rgba(0,0,0,.22);font-size:13px}'
   +'#moodPanel h4{margin:0 0 8px;font-size:14px}'
   +'#moodPanel .dim{display:flex;align-items:center;justify-content:space-between;gap:8px;margin:4px 0;font-size:12px;color:#666}'
   +'#moodPanel .bar{height:5px;border-radius:3px;background:linear-gradient(90deg,#7cc4ff,#4d6bfe)}'
   +'#moodPanel .tl{border-top:1px solid #eee;margin-top:10px;padding-top:8px;max-height:190px;overflow:auto}'
   +'#moodPanel .tl div{margin:5px 0;color:#666;font-size:12px}'
   +'.sticker-wrap{margin-top:6px}.sticker-wrap img{width:120px;height:120px;object-fit:contain;border-radius:10px;cursor:zoom-in}'
   +'.img-wrap{display:flex;gap:6px;flex-wrap:wrap;margin-bottom:6px}'
   +'.img-wrap img{max-width:140px;max-height:140px;border-radius:10px;border:1px solid var(--border);object-fit:cover;cursor:zoom-in;display:block}';
  document.head.appendChild(st);
  const w=document.createElement('div');w.id='moodWidget';
  w.innerHTML='<span class="mw-face">🙂</span><span class="mw-txt">一般</span>';
  document.body.appendChild(w);
  const p=document.createElement('div');p.id='moodPanel';document.body.appendChild(p);
  w.onclick=function(){
    if(p.style.display==='block'){p.style.display='none';return}
    window.pywebview.api.mood_get().then(function(m){
      if(!m||!m.ok){p.innerHTML='<div>心情插件没起来</div>';p.style.display='block';return}
      let h='<h4>🐳 心情：'+m.label+' '+m.emoji+'（'+m.mood+'）</h4>';
      for(const k in m.dims){const v=m.dims[k];if(v<1)continue;
        h+='<div class="dim"><span>'+(m.dimLabels[k]||k)+'</span><span style="width:130px"><span class="bar" style="display:block;width:'+Math.min(100,v)+'%"></span></span></div>';}
      if(m.reason)h+='<div style="margin-top:8px;color:#555">「'+m.reason+'」</div>';
      h+='<div style="margin-top:6px;color:#999;font-size:11px">心情会随时间自己回稳（半衰期 12 小时）</div>';
      h+='<div class="tl" id="moodTl">加载中…</div>';
      p.innerHTML=h;p.style.display='block';
      window.pywebview.api.mood_timeline(8).then(function(t){
        const el=document.getElementById('moodTl');if(!el)return;
        el.innerHTML=(t&&t.length)?t.map(function(x){return '<div>'+x.emoji+' '+x.mood+' · '+x.when+' · '+x.reason+'</div>'}).join(''):'<div>还没有记录</div>';
      }).catch(function(){});
    }).catch(function(){p.innerHTML='<div>心情插件没装</div>';p.style.display='block'});
  };
  window.updateMoodWidget=function(){
    if(!(window.pywebview&&window.pywebview.api))return;   // 界面还没连上主程序时别炸
    window.pywebview.api.mood_get().then(function(m){
      if(!m||!m.ok){w.style.display='none';return}
      w.style.display='flex';w.title='心情 '+m.label+'（'+m.mood+'/100）';
      w.innerHTML='<span class="mw-face">'+m.emoji+'</span><span class="mw-txt">'+m.label+'</span>';
    }).catch(function(){w.style.display='none'});
  };
  setInterval(window.updateMoodWidget,60000);
  setTimeout(window.updateMoodWidget,1500);
})();
// 语音通话上下文：19400 通过主程序 11439 来读当前对话最近消息（含 work 步骤的最终回答）
window.__dfyVoiceCtx=function(limit,chatId){
  try{
    const n=Math.max(1,Math.min(40,Number(limit)||12));
    let list=msgs||[], id=currentId, title='';
    const want=(chatId!==undefined&&chatId!==null&&String(chatId)!==''&&String(chatId)!==String(currentId))?String(chatId):'';
    if(want){
      const tc=chats.find(function(c){return String(c.id)===want});
      if(tc){list=tc.msgs||[];id=tc.id;title=tc.title||''}
    }
    const out=[];
    for(const m of list){
      if(!m)continue;
      let role=m.role,content='';
      if(role==='user')content=String(m.content||'');
      else if(role==='assistant')content=String(m.content||'');
      else if(role==='work'){content=String((m.w&&m.w.answer)||'');role='assistant'}
      else continue;
      content=content.trim();
      if(!content)continue;
      out.push({role:role,content:content,ts:m.ts||0});
    }
    if(!want){
      const cur=currentId?chats.find(function(c){return String(c.id)===String(currentId)}):null;
      title=(cur&&cur.title)||'';
    }
    return JSON.stringify({id:id,title:title,messages:out.slice(-n)});
  }catch(e){return ''}
};
// 主动搭话：后端掷中后推来它自己想说的话 → 直接作为它自己的消息落进当前会话（不再伪造用户发言）；窗口不可用/在忙/你正在打字就先不显示，后端 20 秒后会重推、最多等 15 分钟
window.__dfyEvent=function(evt,data){
  try{
    if(evt==='voice_chat'&&data&&data.content&&(data.role==='user'||data.role==='assistant')){
      msgs.push({role:data.role,content:String(data.content),ts:data.ts||Date.now(),voice:true,partial:data.partial?true:undefined});
      render();saveCurrentChat();
    }
    if(evt==='speak_up'&&data&&data.text&&data.id){
      const inp=document.getElementById('input'),typing=!!(inp&&document.activeElement===inp&&inp.value.trim());
      if(!document.hidden&&!busy&&!typing){msgs.push({role:'assistant',content:data.text,ts:Date.now(),proactive:true});render();saveCurrentChat();try{window.pywebview.api.speak_up_ack(data.id);window.pywebview.api.speak_up_note_spoke();window.pywebview.api.mood_judge('',data.text,'talk');}catch(e){}}
    }
    if(evt==='qq_msg'||evt==='qq_status'){
      if(typeof qqRefresh==='function'&&document.getElementById('qqPanel')&&document.getElementById('qqPanel').classList.contains('on'))qqRefresh();
    }
  }catch(e){}
};

// ================= 插件中心：左边插件列表，右边每个插件自己的页面（对齐 DSH） =================
function pgApi(){return (window.pywebview&&window.pywebview.api)||null}
async function pgCall(name){
  const a=pgApi();
  if(!a)return {__err:'界面还没连上主程序，等两秒再点'};
  const f=a[name];
  if(typeof f!=='function')return {__err:'接口不在：'+name+'（插件没加载？）'};
  const args=Array.prototype.slice.call(arguments,1);
  try{return await f.apply(a,args)}catch(e){return {__err:String((e&&e.message)||e)}}
}
function pgEsc(s){return String(s==null?'':s).replace(/[&<>]/g,function(c){return c==='&'?'&amp;':(c==='<'?'&lt;':'&gt;')})}
function pgTxt(id,t){const e=document.getElementById(id);if(e)e.textContent=t}
function pgShow(id,on){const e=document.getElementById(id);if(e)e.style.display=on?'':'none'}
function pgWhen(ts){
  if(!ts)return '—';
  if(typeof ts==='string'&&!/^\d+(\.\d+)?$/.test(ts))return ts;
  const n=Number(ts),d=new Date(n>1e12?n:n*1000);
  if(isNaN(d.getTime()))return String(ts);
  return (d.getMonth()+1)+'-'+('0'+d.getDate()).slice(-2)+' '+('0'+d.getHours()).slice(-2)+':'+('0'+d.getMinutes()).slice(-2);
}
function pgToast(msg){
  let t=document.getElementById('pgToast');
  if(!t){t=document.createElement('div');t.id='pgToast';
    t.style.cssText='position:fixed;left:50%;bottom:34px;transform:translateX(-50%);background:rgba(38,38,46,.94);color:#fff;padding:9px 16px;border-radius:10px;font-size:13px;z-index:99999;transition:opacity .35s;max-width:70vw;pointer-events:none';
    document.body.appendChild(t)}
  t.textContent=msg;t.style.opacity='1';
  clearTimeout(window._pgToastT);
  window._pgToastT=setTimeout(function(){t.style.opacity='0'},2800);
}

// ---- 插件中心的壳 ----
let _hubPid=null,_hubViews={},_hubOpen=false,_hubTab='installed',_HUBLIST=[];
// 给模块读的只读门面：_hubPid/_hubOpen 是 let，模块拿不到，只能这样递出去（第 120 块）
window.__dfyHubState={pid:function(){return _hubPid},open:function(){return _hubOpen}};
// 每个插件一句人话说明（DSH 每行都有描述，这里补齐）
const _hubDesc={
  feiyu_mood:'每轮聊完判一次心情涨跌，情绪和表情会跟着变。',
  bili_pond:'按关键词去 B 站淘视频、看字幕、写日报，攒进长期记忆。',
  bili_whale:'守评论区、听私信，按风控预算回一句，默认很克制。',
  speak_up:'看你忙不忙，隔一阵主动搭一句话。',
  soul_md:'长期人设和话题记忆，聊天里自然带上。',
  deep_think:'需要时多想几步再回，平时不拖慢节奏。',
  nekowhale_stickers:'表情包库，按情绪和场景自动配图。',
  live_cast:'把角色直播出去，支持弹幕互动。',
  qq_chat:'QQ 机器人通道：私聊、群聊、语音条、表情包。',
  qq_zone:'自动发 QQ 空间说说，可配图。'
};
function openPluginHub(pid){
  const m=document.getElementById('pluginHub');
  if(m)m.classList.add('show');
  _hubOpen=true;
  hubLoad(pid);
}
function closePluginHub(){
  const m=document.getElementById('pluginHub');
  if(m)m.classList.remove('show');
  _hubOpen=false;
  try{hubQQScanReset()}catch(e){}
  try{dshUiClose()}catch(e){}
}

// ---- DSH 原生界面（iframe 打开 DSH 自己的前端）已搬到 src/modules/dshui.ts（第 121 块）----
// 全局名 dshUiOpen / dshUiClose / dshUiExternal / dshUiBoot / dshUiWantAuto / dshUiSetAuto
// 由 dshui.ts 的 install() 挂回 window，index.html 的 onclick 不用改。
function _navBtn(id,ic,nm,extra){
  const b=document.createElement('button');
  b.className='hub-item';b.dataset.pid=id;
  b.innerHTML='<span class="ic">'+ic+'</span><span class="nm">'+pgEsc(nm)+'</span>'
    +(extra?'<span class="st">'+pgEsc(extra)+'</span>':'');
  b.onclick=function(){hubShow(id)};
  return b;
}
function _navPlugin(p,extra){
  const b=document.createElement('button');
  b.className='hub-item'+(p.ok?'':' off');b.dataset.pid=p.id;
  b.innerHTML='<span class="ic">'+(p.icon||'🧩')+'</span><span class="nm">'+pgEsc(p.name||p.id)+'</span>'
    +(extra?'<span class="st">'+pgEsc(extra)+'</span>':'');
  // 市场插件也有统一的详情页，异常也要能点进去看原因
  if(p.ok||p.kind==='dsh')b.onclick=function(){hubShow(p.id)};
  return b;
}
// ---- 插件中心：列表 / 市场 / 市场插件详情已搬到 src/modules/hub.ts
// 回退：window.__DFY_LEGACY_HUB=true 或 localStorage.dfy_hub_legacy='1'
function _hubOn(){
  var M=window.__dfyHub;
  return !!(M&&typeof M.installed==='function'&&!M.legacyOn());
}
function _hubHost(){
  return {
    esc:pgEsc,
    api:function(){return (window.pywebview&&window.pywebview.api)||{}},
    toast:function(m){try{pgToast(m)}catch(e){}},
    call:function(n){var a=[].slice.call(arguments,1);return pgCall.apply(null,[n].concat(a))},
    list:function(){return _HUBLIST},
    setList:function(l){_HUBLIST=l},
    el:function(id){return document.getElementById(id)},
    show:function(id){return hubShow(id)},
    reloadInstalled:function(){try{if(typeof _dfLoadInstalled==='function')_dfLoadInstalled()}catch(e){}},
    toggle:function(id,on,el){return hubSwToggle(id,on,el)},
    dshToggle:function(pkg,on,el){return hubSwToggleDsh(pkg,on,el)}
  };
}
async function hubLoad(pid){
  if(_hubOn()){return window.__dfyHub.load(pid,_hubHost());}
  const nav=document.getElementById('hubNav');
  const list=await pgCall('plugin_list');
  if(!Array.isArray(list)){
    if(nav)nav.innerHTML='<div class="hub-empty">读不到插件清单</div>';
    return;
  }
  _HUBLIST=list;
  // 左侧导航：Python 插件有自己的页面；市场装的 DSH 插件现在也有统一详情页。
  // 以前把它们整段过滤掉，结果"装了十来个市场插件，这里一个都看不到"，这才是真正让人以为没同步的原因。
  const pyOnly=list.filter(function(p){return p.kind!=='dsh'});
  const usable=pyOnly.filter(function(p){return p.ok&&p.enabled});
  const off=pyOnly.filter(function(p){return p.ok&&!p.enabled});
  const bad=pyOnly.filter(function(p){return !p.ok});
  const mkt=list.filter(function(p){return p.kind==='dsh'});
  if(nav){
    nav.innerHTML='';
    nav.appendChild(_navBtn('installed','▦','已安装',usable.length?usable.length+' 个':''));
    nav.appendChild(_navBtn('market','▤','插件市场',''));
    if(usable.length||off.length||bad.length){
      const t=document.createElement('div');t.className='hub-sec';t.textContent='已装插件';
      nav.appendChild(t);
    }
    usable.forEach(function(p){nav.appendChild(_navPlugin(p,''))});
    off.forEach(function(p){nav.appendChild(_navPlugin(p,'已关'))});
    bad.forEach(function(p){nav.appendChild(_navPlugin(p,'异常'))});
    if(mkt.length){
      const t2=document.createElement('div');t2.className='hub-sec';t2.textContent='市场插件（'+mkt.length+'）';
      nav.appendChild(t2);
      mkt.forEach(function(p){
        const tag=(p.present===false)?'缺目录':(p.ok?(p.enabled?'已开':'已关'):'异常');
        nav.appendChild(_navPlugin(p,tag));
      });
    }
    if(!usable.length&&!off.length&&!bad.length&&!mkt.length)nav.innerHTML='<div class="hub-empty">没有可用插件</div>';
  }
  const foot=document.getElementById('hubFoot');
  if(foot)foot.textContent=(usable.length+mkt.length)+' 个插件在册 · 数据都在本机';
  hubShow(pid||'installed');
}
function hubShow(x){
  if(!x)return;
  // 判定（显示哪一页、叫什么名字）已搬到 src/modules/hub.ts 的 showPlan；这里只负责贴到 DOM
  var _HM=window.__dfyHub;
  if(_HM&&typeof _HM.showPlan==='function'&&!_HM.legacyOn()){
    var _v=_hubViews[x];
    var _row=null;
    if(!_v&&String(x).indexOf('dsh:')===0){
      _row=(_HUBLIST||[]).filter(function(q){return q.id===x})[0]||{};
    }
    var pl=_HM.showPlan(x,{hasView:!!_v,viewIcon:_v&&_v.icon,viewName:_v&&_v.name,viewSub:_v&&_v.sub,marketRow:_row});
    if(!pl)return;
    if(x!=='qq_chat')hubQQScanReset();
    document.querySelectorAll('#hubNav .hub-item').forEach(function(b){
      b.classList.toggle('on',b.dataset.pid===x);
    });
    var _body=document.getElementById('hubBody');
    var _lh=document.getElementById('hubListHead');
    var _dh=document.getElementById('hubDetailHead');
    var _tb=document.getElementById('hubTabs');
    if(pl.kind==='list'){
      _hubTab=pl.tab;_hubPid=null;
      if(_lh)_lh.style.display='';
      if(_dh)_dh.style.display='none';
      if(_tb)_tb.style.display='';
      document.querySelectorAll('#hubTabs .hub-tab').forEach(function(b){
        b.classList.toggle('on',b.dataset.tab===pl.tab);
      });
      var _nm=document.getElementById('hubListName'),_sb=document.getElementById('hubListSub');
      if(_nm)_nm.textContent=pl.name;
      if(_sb)_sb.textContent=pl.sub;
      if(pl.tab==='installed')hubRenderInstalled();
      else if(pl.tab==='models')hubModelsLoad();
      else hubRenderMarket();
      return;
    }
    _hubPid=x;
    _hubTab='detail';   // 关键：不置位的话 hubRefresh() 会按旧的 'installed' 把页面弹回列表
    if(_lh)_lh.style.display='none';
    if(_dh)_dh.style.display='';
    if(_tb)_tb.style.display='none';
    if(pl.kind==='dsh'){
      var row=_row||{};
      document.getElementById('hubIco').textContent=pl.icon;
      document.getElementById('hubName').textContent=pl.name;
      document.getElementById('hubSub').textContent=pl.sub;
      if(_body){
        _body.innerHTML=_hubMktPage(row);
        var rp=document.getElementById('mktRepairBtn');
        if(rp)rp.onclick=function(){hubMktRepair(row.pkg||row.name)};
        var od=document.getElementById('mktOpenBtn');
        if(od)od.onclick=function(){try{closePluginHub()}catch(e){};dshEnter(false)};
        var sw=document.getElementById('mktSwBtn');
        if(sw)sw.onclick=function(){
          hubSwToggleDsh(row.pkg||row.name,!row.enabled,null);
          setTimeout(function(){hubLoad(x)},600);
        };
      }
      return;
    }
    document.getElementById('hubIco').textContent=pl.icon;
    document.getElementById('hubName').textContent=pl.name;
    document.getElementById('hubSub').textContent=pl.sub;
    if(pl.kind==='noView'){
      if(_body)_body.innerHTML='<div class="pg-card"><div class="pg-note">'+pl.note+'</div></div>';
      return;
    }
    try{_v.mount(_body)}catch(e){
      // 单个插件的页面出错不能把整个插件中心搞成空白，留个说明让人能退回去
      if(_body)_body.innerHTML='<div class="pg-card"><div class="pg-note">这个插件的页面加载出错：'+pgEsc(String((e&&e.message)||e))+'</div></div>';
      pgToast('这个插件的页面加载出错');
      return;
    }
    if(pl.afterBili){
      try{hubBView('report',document.querySelector('#hubBody .pg-tab'))}catch(e){}
    }
    hubRefresh();
    return;
  }
  if(x!=='qq_chat')hubQQScanReset();   // 离开 QQ 页就把扫码轮询停掉，不然会一直截窗口
  document.querySelectorAll('#hubNav .hub-item').forEach(function(b){
    b.classList.toggle('on',b.dataset.pid===x);
  });
  const body=document.getElementById('hubBody');
  const listHead=document.getElementById('hubListHead');
  const detHead=document.getElementById('hubDetailHead');
  const tabs=document.getElementById('hubTabs');
  // ---- 两个列表视图 ----
  if(x==='installed'||x==='market'||x==='models'){
    _hubTab=x;_hubPid=null;
    if(listHead)listHead.style.display='';
    if(detHead)detHead.style.display='none';
    if(tabs)tabs.style.display='';
    document.querySelectorAll('#hubTabs .hub-tab').forEach(function(b){
      b.classList.toggle('on',b.dataset.tab===x);
    });
    const nm=document.getElementById('hubListName'),sb=document.getElementById('hubListSub');
    if(x==='installed'){
      if(nm)nm.textContent='插件';
      if(sb)sb.textContent='安装、启用和配置插件';
      hubRenderInstalled();
    }else if(x==='models'){
      if(nm)nm.textContent='模型';
      if(sb)sb.textContent='自动检测：装了什么、能干什么、多大窗口';
      hubModelsLoad();
    }else{
      if(nm)nm.textContent='插件市场';
      if(sb)sb.textContent='发现社区为 DeepSeek Harness 开发的插件';
      hubRenderMarket();
    }
    return;
  }
  // ---- 插件详情页 ----
  _hubPid=x;
  _hubTab='detail';   // 关键：不置位的话 hubRefresh() 会按旧的 'installed' 把页面弹回列表
  if(listHead)listHead.style.display='none';
  if(detHead)detHead.style.display='';
  if(tabs)tabs.style.display='none';
  const v=_hubViews[x];
  if(!v){
    if(String(x).indexOf('dsh:')===0){
      const p=(_HUBLIST||[]).filter(function(q){return q.id===x})[0]||{};
      document.getElementById('hubIco').textContent=p.icon||'🐋';
      document.getElementById('hubName').textContent=(p.pkg||x.slice(4));
      document.getElementById('hubSub').textContent='市场插件 · v'+(p.version||'?');
      if(body){
        body.innerHTML=_hubMktPage(p);
        const rp=document.getElementById('mktRepairBtn');
        if(rp)rp.onclick=function(){hubMktRepair(p.pkg||p.name)};
        const od=document.getElementById('mktOpenBtn');
        if(od)od.onclick=function(){try{closePluginHub()}catch(e){};dshEnter(false)};
        const sw=document.getElementById('mktSwBtn');
        if(sw)sw.onclick=function(){
          hubSwToggleDsh(p.pkg||p.name,!p.enabled,null);
          setTimeout(function(){hubLoad(x)},600);
        };
      }
      return;
    }
    document.getElementById('hubIco').textContent='🧩';
    document.getElementById('hubName').textContent=x;
    document.getElementById('hubSub').textContent='这个插件还没做专属页面';
    if(body)body.innerHTML='<div class="pg-card"><div class="pg-note">这个插件暂时没有界面。</div></div>';
    return;
  }
  document.getElementById('hubIco').textContent=v.icon||'🧩';
  document.getElementById('hubName').textContent=v.name||x;
  document.getElementById('hubSub').textContent=v.sub||'';
  try{v.mount(body)}catch(e){
    // 单个插件的页面出错不能把整个插件中心搞成空白，留个说明让人能退回去
    if(body)body.innerHTML='<div class="pg-card"><div class="pg-note">这个插件的页面加载出错：'+pgEsc(String((e&&e.message)||e))+'</div></div>';
    pgToast('这个插件的页面加载出错');
    return;
  }
  if(x==='bili_pond'){
    try{hubBView('report',document.querySelector('#hubBody .pg-tab'))}catch(e){}
  }
  hubRefresh();
}
// ---- 市场插件（DSH 包）的统一详情页 ----
function _hubMktPage(p){
  if(_hubOn())return window.__dfyHub.mktPageHtml(p,pgEsc);
  const present=(p.present!==false), on=!!p.enabled, ok=!!p.ok;
  const green='color:#3fb950;border-color:rgba(63,185,80,.42)';
  const red='color:#f85149;border-color:rgba(248,81,73,.42)';
  function chip(t,c){return '<span class="hx-v"'+(c?' style="'+c+'"':'')+'>'+pgEsc(t)+'</span>'}
  let h='<div class="pg-card"><div class="pg-h"><span>状态</span>'
    +chip(on?'已启用':'未启用', on?green:'')
    +(!present?chip('包目录缺失',red):chip(ok?'已加载':'未加载', ok?green:red))
    +'</div><div class="pg-row" style="flex-direction:column;align-items:flex-start;gap:7px;margin-top:8px">';
  h+='<div class="pg-note">包名 <b>'+pgEsc(p.pkg||p.name||'')+'</b> · 版本 v'+pgEsc(p.version||'?')+'</div>';
  if(p.desc)h+='<div class="pg-note">'+pgEsc(p.desc)+'</div>';
  if(p.note)h+='<div class="pg-note"'+(ok?'':' style="color:#f85149"')+'>'+pgEsc(p.note)+'</div>';
  h+='</div><div class="pg-row" style="gap:8px;margin-top:12px;flex-wrap:wrap">';
  h+='<button class="opt" id="mktSwBtn" style="padding:4px 12px">'+(on?'停用':'启用')+'</button>';
  h+='<button class="opt" id="mktRepairBtn" style="padding:4px 12px">重新安装</button>';
  h+='<button class="opt" id="mktOpenBtn" style="padding:4px 12px">在插件宿主里看</button>';
  h+='</div></div>';
  h+='<div class="pg-card" style="margin-top:12px"><div class="pg-h"><span>它做什么</span></div>'
   +'<div class="pg-note">这类插件是装进 node_modules、由插件宿主统一加载的，给工作任务里的模型循环用。'
   +'开关改完要重启宿主才真正生效，所以这里的启用按钮会顺手重启一次。</div>'
   +'<div class="pg-note">'+(present?'包目录在，没加载起来多半是入口写错或依赖缺失，重装能覆盖。'
       :'这条记录还在，但包目录已经没了（被清理或当初装失败）。点「重新安装」会从市场重新拉一份。')+'</div></div>';
  return h;
}
async function hubMktRepair(pkg){
  if(_hubOn()){return window.__dfyHub.repair(_hubHost(),pkg);}
  if(!pkg)return;
  pgToast('正在重新安装 '+pkg+'，拉依赖可能要一两分钟…');
  const r=await pgCall('market_install',pkg);
  if(r&&r.ok){pgToast('装好了');await hubLoad('dsh:'+pkg);}
  else pgToast('重装失败：'+((r&&(r.error||r.__err))||'去插件市场页看日志'));
}
// ---- 已安装列表 ----
function _instRow(p){
  const row=document.createElement('div');
  row.className='hub-row';
  const isDsh=p.kind==='dsh';
  const n=(p.apis||[]).length;
  const d=_hubDesc[p.id]||p.desc||p.note||(n?n+' 个接口可用':(isDsh?'DSH 市场插件':'本地插件'));
  row.innerHTML='<div class="hub-tile">'+(p.icon||'🧩')+'</div>'
    +'<div class="hx"><div class="hx-t">'+pgEsc(p.name||p.id)
    +(p.version?'<span class="hx-v">v'+pgEsc(p.version)+'</span>':'')
    +(isDsh?'<span class="hx-v">市场</span>':'')
    +(p.ok?'':'<span class="hx-v" style="color:#f85149;border-color:rgba(248,81,73,.42)">异常</span>')
    +'</div><div class="hx-d">'+pgEsc(d)+'</div></div>';
  const sw=document.createElement('div');
  sw.className='hub-sw'+(p.enabled?' on':'')+(p.ok?'':' dis');
  sw.innerHTML='<i></i>';
  sw.title=p.ok?(p.enabled?'点击关闭':'点击开启'):'加载失败';
  sw.onclick=function(e){e.stopPropagation();
    if(isDsh)hubSwToggleDsh(p.pkg||p.name,!p.enabled,sw);
    else hubSwToggle(p.id,!p.enabled,sw);
  };
  row.appendChild(sw);
  row.onclick=function(){
    if(isDsh){hubShow(p.id);return}
    if(!p.ok){pgToast('这个插件加载失败了：'+(p.note||'原因见日志'));return}
    if(!p.enabled){pgToast('它现在是关着的，打开右侧开关并重启后就能进');return}
    hubShow(p.id);
  };
  return row;
}
// ---- 让大肥鱼自己写插件 ----
// 逻辑已搬到 src/modules/forge.ts。回退：window.__DFY_LEGACY_FORGE=true
var _forgeCode='';
function _forgeHost(){
  return {api:_forgeApi,
          tip:function(s){var e=document.getElementById('forgeTip');if(e)e.textContent=s},
          onSaved:function(){if(typeof hubLoad==='function')hubLoad()}};
}
function _forgeOn(){
  var M=window.__dfyForge;
  return !!(M&&typeof M.gen==='function'&&!M.legacyOn());
}
function _forgeApi(){return (window.pywebview&&window.pywebview.api)||null}
function _forgeTip(s){var e=document.getElementById('forgeTip');if(e)e.textContent=s}
function forgeOpen(){
  if(_forgeOn()){window.__dfyForge.open();return;}
  var b=document.getElementById('forgeBox');if(b)b.style.display='flex';
  var t=document.getElementById('forgeDesc');if(t&&!t.value)try{t.focus()}catch(e){}
}
function forgeClose(){
  if(_forgeOn()){window.__dfyForge.close();return;}
  var b=document.getElementById('forgeBox');if(b)b.style.display='none'
}
async function forgeGen(){
  if(_forgeOn()){await window.__dfyForge.gen(_forgeHost());return;}
  var api=_forgeApi();if(!api){_forgeTip('接口还没就绪');return}
  var d=document.getElementById('forgeDesc').value.trim();
  if(!d){_forgeTip('先写一句你要什么插件');return}
  var btn=document.getElementById('forgeGenBtn');if(btn)btn.disabled=true;
  _forgeCode='';
  _forgeTip('大肥鱼在写…（本地模型跑一遍可能要几十秒）');
  document.getElementById('forgeCode').textContent='（生成中…）';
  try{
    var r=await api.plugin_forge_generate(d);
    if(!r||!r.ok){
      _forgeTip((r&&r.error)||'生成失败');
      document.getElementById('forgeCode').textContent=(r&&(r.code||r.raw))||'（这次没写出能编译的代码）';
      return;
    }
    _forgeCode=r.code;
    document.getElementById('forgeCode').textContent=r.code;
    _forgeTip('写好了：'+(r.name||r.id)+'（id: '+r.id+'），先看一眼再保存');
    var sb=document.getElementById('forgeSaveBtn');if(sb)sb.disabled=false;
  }catch(e){_forgeTip('出错：'+e)}
  finally{if(btn)btn.disabled=false}
}
async function forgeSave(){
  if(_forgeOn()){await window.__dfyForge.save(_forgeHost());return;}
  var api=_forgeApi();if(!api)return;
  if(!_forgeCode){_forgeTip('还没有代码');return}
  var sb=document.getElementById('forgeSaveBtn');if(sb)sb.disabled=true;
  _forgeTip('落盘中…');
  try{
    var r=await api.plugin_forge_save(_forgeCode);
    if(!r||!r.ok){_forgeTip((r&&r.error)||'保存失败');if(sb)sb.disabled=false;return}
    _forgeTip((r.note||'已保存')+'（'+r.id+'）');
    if(typeof hubLoad==='function')hubLoad();
  }catch(e){_forgeTip('出错：'+e);if(sb)sb.disabled=false}
}
async function forgeContract(){
  if(_forgeOn()){await window.__dfyForge.contract(_forgeHost());return;}
  var api=_forgeApi();if(!api)return;
  try{
    var r=await api.plugin_forge_prompt();
    document.getElementById('forgeCode').textContent=(r&&r.contract)||'';
    _forgeTip('这是它写插件必须遵守的规矩');
  }catch(e){_forgeTip('出错：'+e)}
}
function hubRenderInstalled(){
  if(_hubOn()){return window.__dfyHub.installed(_hubHost(),function(id){return _hubDesc[id]});}
  const body=document.getElementById('hubBody');if(!body)return;
  const list=_HUBLIST||[];
  if(!list.length){body.innerHTML='<div class="pg-note">没有读到插件。</div>';return}
  body.innerHTML='';
  [['已开启',list.filter(function(p){return p.ok&&p.enabled})],
   ['已关闭',list.filter(function(p){return p.ok&&!p.enabled})],
   ['异常',list.filter(function(p){return !p.ok})]
  ].forEach(function(g){
    if(!g[1].length)return;
    const h=document.createElement('div');h.className='hub-sec-t';
    h.textContent=g[0]+'（'+g[1].length+'）';
    body.appendChild(h);
    g[1].forEach(function(p){body.appendChild(_instRow(p))});
  });
}
// ---- 插件市场 ----
const _mk={q:'',cat:'all',page:0,size:40,sort:'stars',total:0,cats:[],timer:null};
// cats 是"分类 id → 中文"的字典来源。不传就用老 hub 市场那份 _mk.cats；
// DSH 插件市场那份分类在 _dfMk.cats 里，由 _plugHost().catZh 显式传进来（否则卡片上显示的是原始 id）。
function _catZh(c,cats){
  const arr=Array.isArray(c)?c:[c];
  const pool=cats||_mk.cats||[];
  return arr.filter(Boolean).map(function(x){
    const f=pool.filter(function(k){return k.id===x})[0];
    return f?(f.zh||x):x;
  }).join(' / ')||'未分类';
}
async function hubRenderMarket(){
  if(_hubOn()){return window.__dfyHub.market(_hubHost());}
  const body=document.getElementById('hubBody');if(!body)return;
  body.innerHTML='<div class="mk-bar">'
    +'<input class="mk-search" id="mkQ" placeholder="搜索插件，例如：通知、终端、记忆…" value="'+pgEsc(_mk.q)+'">'
    +'<select class="mk-sort" id="mkSort">'
    +'<option value="stars">按星标</option><option value="downloads">按下载</option><option value="new">最新收录</option>'
    +'</select></div>'
    +'<div class="mk-chips" id="mkChips"><button class="mk-chip on" data-c="all">正在读取目录…</button></div>'
    +'<div class="mk-grid" id="mkGrid"></div>'
    +'<div class="mk-more" id="mkMore"></div>';
  const qEl=document.getElementById('mkQ'),sortEl=document.getElementById('mkSort');
  if(sortEl)sortEl.value=_mk.sort;
  if(qEl)qEl.oninput=function(){
    clearTimeout(_mk.timer);
    _mk.timer=setTimeout(function(){_mk.q=qEl.value.trim();_mk.page=0;mkLoad()},320);
  };
  if(sortEl)sortEl.onchange=function(){_mk.sort=sortEl.value;_mk.page=0;mkLoad()};
  await mkLoadCats();
  await mkLoad();
}
async function mkLoadCats(){
  if(_hubOn()){return window.__dfyHub.cats(_hubHost());}
  const st=await pgCall('market_status');
  const cats=await pgCall('market_categories');
  _mk.total=(st&&st.total)||0;
  _mk.cats=Array.isArray(cats)?cats:[];
  const box=document.getElementById('mkChips');if(!box)return;
  let h='<button class="mk-chip'+(_mk.cat==='all'?' on':'')+'" data-c="all">全部'
    +(_mk.total?' ('+_mk.total+')':'')+'</button>';
  _mk.cats.forEach(function(c){
    h+='<button class="mk-chip'+(_mk.cat===c.id?' on':'')+'" data-c="'+pgEsc(c.id)+'">'
      +pgEsc(c.zh||c.id)+(c.count?' ('+c.count+')':'')+'</button>';
  });
  box.innerHTML=h;
  box.querySelectorAll('.mk-chip').forEach(function(b){
    b.onclick=function(){_mk.cat=b.dataset.c;_mk.page=0;mkLoadCats();mkLoad()};
  });
}
function _mkCard(p){
  if(_hubOn())return window.__dfyHub.card(p,_hubHost());
  const c=document.createElement('div');c.className='mk-card';
  const nm=p.name||p.npm||'未命名';
  const meta=[p.owner,p.version?('v'+p.version):'',p.stars?('★ '+p.stars):'']
    .filter(Boolean).join(' · ');
  c.innerHTML='<div class="mk-top"><div class="hub-tile">🧩</div>'
    +'<div style="min-width:0"><div class="mk-name">'+pgEsc(nm)+'</div>'
    +'<div class="mk-meta">'+pgEsc(meta)+'</div></div></div>'
    +'<div class="mk-desc">'+pgEsc(p.desc||'（这个插件没写描述）')+'</div>'
    +'<div class="mk-foot"><span class="mk-tag">'+pgEsc(_catZh(p.category))+'</span>'
    +(p.installed?'<span class="mk-tag" style="color:#3fb950;border-color:rgba(63,185,80,.42)">已安装</span>':'')
    +'</div>';
  const btn=document.createElement('button');
  btn.className='mk-install'+(p.installed?' done':'');
  btn.textContent=p.installed?'已安装':'安装';
  if(!p.installed)btn.onclick=function(){mkInstall(p,btn)};
  c.querySelector('.mk-foot').appendChild(btn);
  return c;
}
async function mkLoad(){
  if(_hubOn()){return window.__dfyHub.mkLoad(_hubHost());}
  const grid=document.getElementById('mkGrid');if(!grid)return;
  if(_mk.page===0)grid.innerHTML='<div class="pg-note">正在读取插件目录…</div>';
  const r=await pgCall('market_search',_mk.q,_mk.cat,_mk.page,_mk.size,_mk.sort);
  if(!r||r.__err||r.ok===false){
    grid.innerHTML='<div class="pg-note">目录读不到：'
      +pgEsc((r&&(r.__err||r.error))||'联网失败')+'</div>';
    return;
  }
  const rows=r.rows||[];
  _mk.total=r.total||0;
  if(_mk.page===0)grid.innerHTML='';
  rows.forEach(function(p){grid.appendChild(_mkCard(p))});
  if(!grid.children.length)grid.innerHTML='<div class="pg-note">没找到匹配的插件。</div>';
  const more=document.getElementById('mkMore');
  if(more){
    const shown=grid.querySelectorAll('.mk-card').length;
    more.innerHTML=(shown<_mk.total&&shown>0)
      ? '<button class="hub-btn" onclick="mkMore()">加载更多（'+shown+'/'+_mk.total+'）</button>'
      : (shown?'<span style="font-size:11px;color:#5f6e82">已显示全部 '+shown+' 个</span>':'');
  }
}
function mkMore(){
  if(_hubOn()){return window.__dfyHub.mkMore(_hubHost());}
  _mk.page++;
  mkLoad();
}
async function mkInstall(p,btn){
  if(_hubOn()){return window.__dfyHub.mkInstall(p,btn,_hubHost());}
  const spec=p.npm||p.name;if(!spec)return;
  const old=btn.textContent;
  btn.textContent='安装中…';btn.disabled=true;
  const r=await pgCall('market_install',spec);
  btn.disabled=false;
  if(r&&r.ok){
    btn.textContent='已安装';btn.classList.add('done');
    p.installed=true;
    // 后端装完会顺手重启兼容宿主：这样「装完就能用」，不用人去按重启
    const tail=r.host_restarted?('，宿主已自动重启（'+(r.host_loaded_count||0)+' 个插件在线）')
              :(r.need_restart?'，重启宿主后生效':'');
    pgToast('已安装 '+spec+tail);
    const errN=Object.keys(r.host_errors||{}).length;
    if(errN)pgToast('宿主里有 '+errN+' 个插件报错，去「插件管理」看详情');
    try{if(typeof _dfLoadInstalled==='function')_dfLoadInstalled()}catch(e){}
  }else{
    btn.textContent=old;
    pgToast('装不上：'+((r&&(r.error||r.__err))||'未知错误'));
  }
}
// ================== 模型目录（DSH 式）==================
// 数据全部来自 detectModels()：/api/tags 说有哪些、/api/show 说能力与窗口、
// /api/ps 说谁在场。这页只是把这三份事实摊开，不猜。
function _mdlChips(m){
  return window.__dfyModel.chips(m,{ctxLabel:_ctxLabel,esc:pgEsc});
}
// 一行模型卡片（本地探测与配置清单共用，差别只在 chips 里有没有「未加载」）
function _mdlRowHtml(m){
  var cur=(m.id===MODEL);
  var pj=pgEsc(m.id);
  return '<div class="mdl-row'+(cur?' cur':'')+'">'
    +'<div class="mdl-main"><div class="mdl-name">'+(cur?'✓ ':'')+pgEsc(m.id)+'</div>'
    +'<div class="mdl-sub">'+_mdlChips(m)+'</div></div>'
    +'<div class="mdl-btns">'
    +(cur?'<button class="hub-btn" disabled>当前</button>'
         :'<button class="hub-btn" onclick="pickModel(\''+pj.replace(/'/g,"\\'")+'\')">设为当前</button>')
    +(m.loaded?'<button class="hub-btn" onclick="unloadModel(\''+pj.replace(/'/g,"\\'")+'\').then(hubModelsLoad)">卸载</button>':'')
    +'<button class="hub-btn" onclick="copyText(\''+pj.replace(/'/g,"\\'")+'\')" title="复制模型名">复制</button>'
    +'</div></div>';
}
async function hubModelsLoad(){
  var body=document.getElementById('hubBody');if(!body)return;
  // 配置清单模式（enabled 或本地 Basalt）：事实来源是 cloud_config 里那份清单。
  // 以前这里只有一条路——打 /api/tags，本机 8090 上根本没这个接口，页面就永远「没检测到任何模型」。
  if(cloudManaged){
    var MR=window.__dfyModel;
    var rows=(MR&&typeof MR.configRows==='function')
      ? MR.configRows(MODELS,{host:(cloudScope&&cloudScope.host)||'',srcLabel:(cloudScope&&cloudScope.srcLabel)||'配置清单'})
      : MODELS.map(function(m){return {id:m.id,short:m.short||m.id,full:m.full||m.id,ctx:m.ctx||m.context||32768,
          vision:!!m.vision,thinking:!!m.thinking,tools:!!m.tools,size:0,quant:'',family:'',param:'',
          loaded:false,vram:0,cloud:!!m.cloud,source:(cloudScope&&cloudScope.srcLabel)||'配置清单'};});
    var srcTxt=(cloudScope&&cloudScope.host)?(cloudScope.srcLabel+' · '+cloudScope.host):((cloudScope&&cloudScope.srcLabel)||'配置清单');
    var head='<div class="hub-row" style="border:0;background:transparent;padding:0 2px 6px">'
      +'<div class="hx"><div class="hx-t">共 '+rows.length+' 个 · '+pgEsc(srcTxt)+'</div>'
      +'<div class="hx-d">这份清单来自 cloud_config.json，不探测模型目录接口；能力与窗口按配置显示，空着就是没声明</div></div>'
      +'<div><button class="hub-btn" onclick="hubModelsLoad()">重新读取</button></div></div>';
    var html=head;
    rows.forEach(function(m){html+=_mdlRowHtml(m)});
    body.innerHTML=html;
    return;
  }
  body.innerHTML='<div class="hub-row" style="opacity:.75">正在检测：/api/tags → /api/show → /api/ps …</div>';
  var rows=await detectModels();
  if(!rows.length){
    var _hint=(_MODEL_SCAN.err||('端点已连上（'+API+'），但清单是空的：一个模型都没装'));
    body.innerHTML='<div class="hub-row"><div class="hx"><div class="hx-t">没检测到任何模型</div>'
      +'<div class="hx-d">'+pgEsc(_hint)
      +'<br>本地模式：用 <code>ollama pull 模型名</code> 装一个，回来点「重新检测」。'
      +'<br>云端模式：先去设置页确认渠道能连通。</div></div>'
      +'<div><button class="hub-btn" onclick="hubModelsLoad()">重新检测</button></div></div>';
    return;
  }
  var head='<div class="hub-row" style="border:0;background:transparent;padding:0 2px 6px">'
    +'<div class="hx"><div class="hx-t">共 '+rows.length+' 个'+(cloudManaged?'（配置清单）':'（本地端点）')+'</div>'
    +'<div class="hx-d">能力与窗口是真问出来的，不是按名字猜；下拉清单与这里是同一份数据</div></div>'
    +'<div><button class="hub-btn" onclick="hubModelsLoad()">重新检测</button></div></div>';
  var html=head;
  rows.forEach(function(m){
    html+=_mdlRowHtml(m);
  });
  body.innerHTML=html;
}
function pickModel(id){
  const sel=document.getElementById('modelSel');if(sel){sel.value=id}
  return window.__dfyModel.pick(id,{setModel:function(v){MODEL=v},refresh:refreshModelSel,
    changeModel:changeModel,reload:hubModelsLoad,toast:function(s){pgToast&&pgToast(s)}});
}
function copyText(t){
  try{navigator.clipboard.writeText(t);pgToast&&pgToast('已复制 '+t)}catch(e){}
}
function hubRefresh(){
  // 详情页优先：只要当前停在某个插件页，刷新就刷这个插件，绝不能借 _hubTab 把界面送回列表
  if(_hubPid&&_hubViews[_hubPid]){
    const v=_hubViews[_hubPid];
    if(!v.refresh)return Promise.resolve();
    hubStat('正在刷新…');
    return Promise.resolve().then(function(){return v.refresh()})
      .then(function(){hubStat(v.sub||'')})
      .catch(function(e){pgToast('刷新失败：'+((e&&e.message)||e))});
  }
  if(_hubTab==='market'){if(_hubOn()){window.__dfyHub.resetMarket();return window.__dfyHub.mkLoad(_hubHost())} _mk.page=0;return mkLoad()}
  if(_hubTab==='models'){return hubModelsLoad()}
  if(_hubTab==='installed'){return hubLoad('installed')}
  return Promise.resolve();
}
function hubStat(t){const e=document.getElementById('hubSub');if(e)e.textContent=t}

// ================== 鱼的心情 ==================
_hubViews.feiyu_mood={
  icon:'🐟',name:'鱼的心情',sub:'每轮判一次，会自己回稳',
  mount:function(b){
    return window.__dfyHubPages.mountMood(b);
},
  refresh:async function(){
    const m=await pgCall('mood_get');
    if(!m||m.ok===false){pgTxt('hMv','读不到状态');return}
    pgTxt('hFace',m.emoji||'🙂');
    pgTxt('hMv',(m.label||'')+'　'+m.mood+' / 100');
    pgTxt('hReason',m.reason?('「'+m.reason+'」'):'还没有明显波动');
    const on=document.getElementById('hOn');if(on)on.checked=!!m.enabled;
    let h='';
    for(const k in m.dims){
      const v=m.dims[k]||0;
      h+='<div class="pg-dim"><span class="nm">'+(m.dimLabels[k]||k)+'</span>'
        +'<span class="track"><i style="width:'+Math.min(100,v)+'%"></i></span>'
        +'<span class="val">'+Math.round(v)+'</span></div>';
    }
    const d=document.getElementById('hDims');if(d)d.innerHTML=h||'<div class="pg-note">还没有情绪数据</div>';
    hubStat((m.willSay?'有话想说':'平稳')+' · '+(m.confidence||0)+'% 把握');
    const t=await pgCall('mood_timeline',8);
    const tl=document.getElementById('hTl');
    if(tl)tl.innerHTML=(Array.isArray(t)&&t.length)?t.map(function(x){
      return '<div>'+x.emoji+' '+x.mood+' · '+x.when+' · '+pgEsc(x.reason||'')+'</div>';
    }).join(''):'还没有记录';
  }
};
async function hubMoodOn(v){
  const r=await pgCall('mood_set_enabled',v?1:0);
  const M=window.__dfyHubBiliAct;
  if(M&&!M.legacyOn())pgToast(M.moodOnMsg(!!v,r));
  else if(r&&r.ok===false)pgToast(r.error||'改不了');else pgToast(v?'已启用':'已停用');
  hubRefresh();
}
async function hubMoodReset(){
  const r=await pgCall('mood_reset');
  const M=window.__dfyHubBiliAct;
  if(M&&!M.legacyOn())pgToast(M.moodResetMsg(r));
  else if(r&&r.ok===false)pgToast(r.error||'改不了');else pgToast('已重置');
  hubRefresh();
}

// ================== B站 鱼塘 ==================
_hubViews.bili_pond={
  icon:'📺',name:'B站鱼塘',sub:'挑视频、写日报、攒记忆',
  mount:function(b){
    return window.__dfyHubBili.mountPond(b);
},
  refresh:async function(){
    const s=await pgCall('bili_status');
    if(!s||s.__err||s.ok===false){pgTxt('bBadge','不可用');pgTxt('bStat',(s&&(s.__err||s.error))||'鱼塘插件没加载');return}
    const rk=s.risk||{},rd=rk.read||{},wr=rk.write||{};
    let t='登录：'+(s.loggedIn?('已登录'+(s.user?'（'+s.user+'）':'')):('未登录'+(s.loginNote?' —— '+s.loginNote:'')))
      +'\n模型：'+(s.model||'?')+'　桥接：'+(s.bridgeAlive?'在跑':'没起'+(s.bridgeError?'（'+s.bridgeError+'）':''))
      +'\n今天收了 '+(s.dayPicked||0)+'/'+(s.dayMax||0)+' 条　判重表 '+(s.seenCount||0)+' 条'
      +'\n风控：读 '+rd.hour+'/'+rd.hourMax+' 次·时　'+rd.daily+'/'+rd.dailyMax+' 次·日　写 '+wr.hour+'/'+wr.hourMax+'·'+wr.daily+'/'+wr.dailyMax
      +'\n上一轮：'+(s.lastRunAt?pgWhen(s.lastRunAt):'还没跑')+(s.lastWhy?'　'+s.lastWhy:'');
    if(s.lastError)t+='\n上次报错：'+s.lastError;
    if(rk.blocked)t+='\n⚠ 撞风控，冷却还剩 '+Math.round((rk.blockedLeftSec||0)/60)+' 分钟';
    pgTxt('bStat',t);
    pgTxt('bBadge',(s.loggedIn?'已登录':'未登录')+(s.running?' · 正在跑':''));
    if(s.running)hubBWatch();
  }
};
let _bTimer=null,_bKind='report',_bQr=0;
function hubBWatch(){
  clearInterval(_bTimer);pgShow('bProg',true);
  const M=window.__dfyHubBiliAct, useM=!!(M&&!M.legacyOn());
  _bTimer=setInterval(async function(){
    const st=await pgCall('bili_round_status');
    if(!st||st.__err){clearInterval(_bTimer);return}
    const pct=useM?M.roundPct(st):(st.total?Math.round(100*(st.done||0)/st.total):0);
    const bar=document.getElementById('bProgBar');if(bar)bar.style.width=Math.min(100,pct)+'%';
    const last=(st.log||[]).slice(-1)[0]||'';
    pgTxt('bProgTxt',useM?M.progText(st):((st.stage||'准备中')+'　'+(st.done||0)+'/'+(st.total||0)+(last?'　'+String(last):'')));
    if(!st.running){
      clearInterval(_bTimer);
      pgTxt('bProgTxt',useM?M.endText(st):('这一轮结束：'+(st.lastError?('出错 · '+st.lastError):(st.lastWhy||'正常'))));
      hubRefresh();
      if(_bKind)hubBView(_bKind,document.querySelector('#hubBody .pg-tabs .pg-tab.on'));
    }
  },2000);
}
async function hubBRun(){
  const kw=((document.getElementById('bKw')||{}).value||'').trim();
  const M=window.__dfyHubBiliAct, useM=!!(M&&!M.legacyOn());
  const mx=useM?M.parseMax((document.getElementById('bMax')||{}).value):(parseInt(((document.getElementById('bMax')||{}).value||'6'),10)||6);
  const dry=(document.getElementById('bDry')||{}).checked?1:0;
  const btn=document.getElementById('bRunBtn');
  if(btn){btn.disabled=true;btn.textContent='跑着呢…'}
  pgShow('bProg',true);pgTxt('bProgTxt','已提交，正在检索候选…');
  const r=await pgCall('bili_run',kw,mx,dry);
  if(btn){btn.disabled=false;btn.textContent='立即跑一轮'}
  if(!r||r.__err||r.ok===false){pgTxt('bProgTxt',useM?M.runFailText(r):('没跑起来：'+((r&&(r.__err||r.error))||'未知')));return}
  hubBWatch();
}
async function hubBLogin(){
  const box=document.getElementById('bQr');
  const M=window.__dfyHubBiliAct, useM=!!(M&&!M.legacyOn());
  if(box){box.style.display='block';box.innerHTML='<div class="pg-note">正在向 B 站要二维码…（约 10 秒）</div>'}
  const r=await pgCall('bili_login_qr');
  if(!r||r.__err||r.ok===false){
    if(box)box.innerHTML=useM?M.qrFailHtml(r,pgEsc):('<div class="pg-note">拿不到二维码：'+pgEsc((r&&(r.__err||r.error))||'未知')+'</div>');
    return;
  }
  if(r.qrcode_image){
    box.innerHTML=useM?M.qrOkHtml(r)
      :('<img src="'+r.qrcode_image+'" style="width:180px;border-radius:10px;background:#fff">'
      +'<div class="pg-note" style="margin-top:6px">用 B 站 App 扫码，扫完会自动检查</div>'
      +'<div class="pg-row" style="justify-content:center"><button class="opt" onclick="hubBCheck()">我扫完了</button></div>'
      +'<div class="pg-note" id="bQmsg" style="margin-top:4px"></div>');
    setTimeout(hubBCheck,16000);
  }else{
    box.innerHTML=useM?M.qrNoImgHtml(r,pgEsc)
      :('<div class="pg-note">没拿到二维码图片：'+pgEsc((r.text||JSON.stringify(r)).slice(0,240))+'</div>');
  }
}
async function hubBCheck(){
  const r=await pgCall('bili_login_check');
  const M=window.__dfyHubBiliAct;
  const el=document.getElementById('bQmsg');
  const p=M.checkPlan(r,_bQr);
  _bQr=p.count;
  if(el)el.textContent=p.text;
  if(p.kind==='done'){pgToast('登录成功');pgShow('bQr',false);hubRefresh();return}
  if(p.kind==='wait')setTimeout(hubBCheck,5000);
  return;
}
async function hubBView(k,btn){
  _bKind=k;
  document.querySelectorAll('#hubBody .pg-tab').forEach(function(b){b.classList.remove('on')});
  if(btn)btn.classList.add('on');
  const box=document.getElementById('bView');if(!box)return;
  box.textContent='读取中…';
  if(k==='report'||k==='diary'){
    const r=await pgCall(k==='report'?'bili_report':'bili_diary');
    box.textContent=(r&&(r.text||r.__err||r.error))||'没有内容';
  }else if(k==='say'){
    const r=await pgCall('bili_say');box.textContent=(r&&(r.text||r.__err))||'';
  }else if(k==='wall'){
    const r=await pgCall('bili_wall',7);
    if(!r||r.__err||!r.items){box.textContent=(r&&(r.__err||r.error))||'没记录';return}
    box.textContent=r.items.length?r.items.map(function(i){return '· '+(i.title||i.bvid)+'　'+i.bvid}).join('\n'):'最近还没看过视频';
  }else if(k==='memory'){
    const r=await pgCall('bili_memory',30);
    if(!r||r.__err||!r.items||!r.items.length){box.textContent=(r&&(r.__err||r.error))||'还没有跨天记忆';return}
    box.textContent=r.items.map(function(i){return '· '+(i.what||i.text||JSON.stringify(i))+(i.why?'　—— '+i.why:'')}).join('\n');
  }else if(k==='seen'){
    const r=await pgCall('bili_seen',30);
    box.textContent=(r&&(r.lines||[])).join('\n')||'判重表是空的';
  }
}

// ================== B站 养鱼 ==================
_hubViews.bili_whale={
  icon:'🐋',name:'B站养鱼',sub:'听私信、守评论，按预算出手机',
  mount:function(b){
    return window.__dfyHubBili.mountWhale(b);
},
  refresh:async function(){
    const s=await pgCall('whale_status');
    if(!s||s.__err||s.ok===false){pgTxt('wBadge','不可用');pgTxt('wStat',(s&&(s.__err||s.error))||'养鱼插件没加载');return}
    const rk=s.risk||{},c=s.cfg||{};
    pgTxt('wStat',[
      '监听：'+(s.listening?'在听':'停着')+'　作息窗口：'+(s.window||'未设置')+'（现在'+(s.inWindow?'可以动':'不该动')+'）',
      '今天回了 '+(s.repliedToday||0)+' 条　主人 UID：'+(s.ownerUid||'没认出来'),
      '上次检查：'+(s.lastPollAt?pgWhen(s.lastPollAt):'还没检查')+(s.lastPollNote?'　'+s.lastPollNote:''),
      rk.blocked?('⚠ 风控冷却，还剩 '+Math.round((rk.blockedLeftSec||0)/60)+' 分钟'):'风控正常'
    ].join('\n'));
    pgTxt('wBadge',(s.listening?'监听中':'已停止')+' · '+(s.inWindow?'窗口内':'窗口外'));
    const cb=function(id,v){const e=document.getElementById(id);if(e&&document.activeElement!==e)e.checked=!!v};
    cb('wDm',c.listenDm);cb('wCm',c.listenComment);cb('wRep',c.replyEnabled);cb('wWin',c.onlyWindow);
    const nm=function(id,v){const e=document.getElementById(id);if(e&&document.activeElement!==e)e.value=v};
    nm('wPoll',c.pollMinutes);nm('wPerDay',c.replyPerDay);
  }
};
async function hubWSet(k,v){
  const r=await pgCall('whale_config',k,v?1:0);
  const M=window.__dfyHubWhale;
  pgToast((M&&!M.legacyOn())?M.setMsg(r,!!v):(r&&r.ok?('已'+(v?'开启':'关闭')):('改不了：'+((r&&(r.error||r.__err))||''))));
  hubRefresh();
}
async function hubWNum(k,v){
  const r=await pgCall('whale_config',k,parseInt(v,10)||0);
  const M=window.__dfyHubWhale;
  pgToast((M&&!M.legacyOn())?M.numMsg(r):(r&&r.ok?'已保存':('改不了：'+((r&&(r.error||r.__err))||''))));
  hubRefresh();
}
async function hubWStart(){
  const r=await pgCall('whale_start');
  const M=window.__dfyHubWhale;
  pgToast((M&&!M.legacyOn())?M.startMsg(r):(r&&r.ok?(r.note||'已开始'):('没起来：'+((r&&(r.error||r.__err))||''))));
  hubRefresh();
}
async function hubWStop(){await pgCall('whale_stop');pgToast('已停止监听');hubRefresh()}
async function hubWScan(){
  const box=document.getElementById('wOut');pgShow('wOut',true);
  if(box)box.textContent='扫评论区…（要几秒）';
  const r=await pgCall('whale_scan');
  const M=window.__dfyHubWhale;
  const plan=M.scanPlan(r,pgEsc);
  if(plan.kind!=='list'){if(box)box.textContent=plan.text;return}
  if(box){
    box.innerHTML='';
    plan.rows.forEach(function(row){
      const d=document.createElement('div');
      d.style.cssText='border-bottom:1px dashed var(--border);padding:6px 0';
      d.innerHTML=row.html;
      if(row.btn){const b=d.querySelector('button');if(b)b.onclick=function(){hubWReply(row.bv,row.rp)}}
      box.appendChild(d);
    });
  }
  return;
}
async function hubWReply(bv,rp){
  pgToast('让大肥鱼想一句…');
  const r=await pgCall('whale_reply',bv,rp,null);
  const M=window.__dfyHubWhale;
  pgToast((M&&!M.legacyOn())?M.replyMsg(r):(r&&r.ok?('回了：'+(r.text||'（已发出）')):('没回：'+((r&&(r.error||r.__err))||''))));
}
async function hubWDm(){
  const box=document.getElementById('wOut');pgShow('wOut',true);
  if(box)box.textContent='读私信…';
  const r=await pgCall('whale_dm',10);
  const M=window.__dfyHubWhale;
  const plan=M.dmPlan(r,pgEsc);
  if(plan.kind!=='list'){if(box)box.textContent=plan.text;return}
  if(box){
    box.innerHTML='';
    plan.rows.forEach(function(row){
      const d=document.createElement('div');
      d.style.cssText='border-bottom:1px dashed var(--border);padding:5px 0';
      d.innerHTML=row.html;
      box.appendChild(d);
    });
  }
  return;
}

// ================== 主动搭话 ==================
_hubViews.speak_up={
  icon:'💬',name:'主动搭话',sub:'本地掷骰子 + 本机模型生成台词，自己找话说',
  mount:function(b){return window.__dfyHubPages.mountSpeak(b)},
  refresh:function(){const S=window.__dfySpeakUp;return S?S.refresh():null}
};
async function hubSpSave(){const S=window.__dfySpeakUp;if(S)return S.save()}
async function hubSpRoll(){const S=window.__dfySpeakUp;if(S)return S.roll()}
async function hubSpNow(){const S=window.__dfySpeakUp;if(S)return S.now()}
async function hubSpReset(){const S=window.__dfySpeakUp;if(S)return S.reset()}

// ================== 灵魂记忆 ==================
_hubViews.soul_md={
  icon:'🧠',name:'灵魂记忆',sub:'人格卡 + 分层记忆 + 按话题召回',
  mount:function(b){return window.__dfyHubPages.mountSoul(b)},
  refresh:function(){const S=window.__dfySoul;return S?S.refresh():null}
};
async function hubSCardSave(){const S=window.__dfySoul;if(S)return S.cardSave()}
async function hubSCardRegen(){const S=window.__dfySoul;if(S)return S.cardRegen()}
async function hubSTopic(t){const S=window.__dfySoul;if(S)return S.topic(t)}
async function hubSAdd(){const S=window.__dfySoul;if(S)return S.addItem()}
async function hubSRecall(){const S=window.__dfySoul;if(S)return S.recall()}

// ================== 深度思考 ==================
_hubViews.deep_think={
  icon:'🔬',name:'深度思考',sub:'开：认真拆问题；关：人格优先、不做分析',
  mount:function(b){
    return window.__dfyHubPages.mountThink(b);
},
  refresh:async function(){
    const s=await pgCall('deep_think_state');
    if(!s||s.__err||s.ok===false){pgTxt('dtBadge','不可用');pgTxt('dtStat',(s&&(s.__err||s.error))||'插件没加载');return}
    pgTxt('dtBadge',s.label);
    pgTxt('dtStat',s.note||'');
    const b=document.getElementById('dtSw');if(b)b.textContent=s.on?'关掉':'打开';
    const c=await pgCall('deep_think_context');
    const p=document.getElementById('dtPrompt');
    if(p)p.textContent=(c&&c.prompt)||'读不到提示词';
  }
};
async function hubDToggle(){
  const s=await pgCall('deep_think_state');
  const M=window.__dfyHubSoul, useM=!!(M&&!M.legacyOn());
  const on=useM?M.dtNext(s):!(s&&s.on);
  const r=await pgCall('deep_think_set',on);
  const p=M.dtPlan(s,r);
  if(p.apply){deepThink=p.on;paintDeepThink()}
  pgToast(p.toast);hubRefresh();return;
}

// ================== 表情包 ==================
_hubViews.nekowhale_stickers={
  icon:'🐱',name:'表情包',sub:'322 张标注好的表情，本地检索',
  mount:function(b){
    return window.__dfyHubPages.mountSticker(b);
},
  refresh:async function(){
    const r=await pgCall('sticker_stats');
    if(!r||r.__err||r.ok===false){
      pgTxt('kBadge','不可用');
      const why=(r&&(r.error||r.__err))||'读取失败';
      pgTxt('kStat','没读到索引：'+why+'（本机缺表情包素材，非报错）');
      return;
    }
    pgTxt('kBadge','共 '+(r.total||0)+' 张');
    pgTxt('kStat','索引 '+(r.total||0)+' 张　已下载 '+(r.cached||0)+' 张　占用 '+(r.mb||0)+' MB');
  }
};
async function hubKSearch(){
  const q=((document.getElementById('kQ')||{}).value||'').trim();
  if(!q){pgToast('写个场景或关键词');return}
  const box=document.getElementById('kOut');if(!box)return;
  box.innerHTML='<span class="pg-note">搜…</span>';
  const list=await pgCall('sticker_search',q,'',6);
  const M=window.__dfyHubSoul, useM=!!(M&&!M.legacyOn());
  if(useM?M.kEmpty(list):(!Array.isArray(list)||!list.length)){box.innerHTML='<span class="pg-note">没搜到</span>';return}
  box.innerHTML='';
  for(const it of list){
    const loc=await pgCall('sticker_local',it.id);
    if(!loc||!loc.ok||!loc.path)continue;
    const src=useM?M.kSrc(loc.path):('file:///'+String(loc.path).replace(/\\/g,'/'));
    const img=document.createElement('img');
    img.src=src;img.title=useM?M.kTitle(it):((it.code||it.name||it.id)+' · '+(it.emotion||''));
    img.onclick=function(){showLightbox(src)};
    box.appendChild(img);
  }
}

// ================== 插件开关 ==================
// ================== 大肥鱼直播 ==================
_hubViews.live_cast={
  icon:'🎙',name:'大肥鱼直播',sub:'AI 自己开播，闲聊陪伴',
  mount:function(b){
    const _HL0=window.__dfyHubLive;
    if(_HL0&&!_HL0.legacyOn()){_HL0.mount(b);hubLiveVoices();return}
    b.innerHTML=
      '<div class="pg-card">'
      +'<div class="pg-h"><span>直播状态</span><span class="pg-badge" id="lcBadge">未开播</span></div>'
      +'<div class="pg-note" id="lcStat">还没开始。点「开播」之后它会自己找话说。</div>'
      +'<div class="pg-view" id="lcLine" style="margin-top:8px;min-height:46px">—</div>'
      +'<div class="pg-row"><button class="opt" onclick="hubLiveStart()">开播</button>'
      +'<button class="opt" onclick="hubLiveStop()">停播</button>'
      +'<button class="opt" onclick="hubLiveScreen()">打开直播画面</button></div>'
      +'<div class="pg-note" id="lcErr" style="color:#e06c75;margin-top:6px"></div>'
      +'</div>'
      +'<div class="pg-card"><div class="pg-h"><span>让它说一句</span></div>'
      +'<div class="pg-row"><input class="pg-input" id="lcSay" placeholder="临时接管，插一句话进去" '
      +'onkeydown="if(event.key===\'Enter\')hubLiveSay()">'
      +'<button class="opt" onclick="hubLiveSay()">发送</button></div>'
      +'<div class="pg-note">不打断循环，当前这句念完就轮到它。</div></div>'
      +'<div class="pg-card"><div class="pg-h"><span>设置</span></div>'
      +'<div class="pg-row"><span class="pg-note" style="margin:0;min-width:64px">音色</span>'
      +'<select class="pg-input" id="lcVoice" onchange="hubLiveCfg(\'live_voice\',this.value)"></select></div>'
      +'<div class="pg-row"><span class="pg-note" style="margin:0;min-width:64px">句间停顿</span>'
      +'<input class="pg-num" id="lcGapMin" type="number" min="1" max="120" onchange="hubLiveCfg(\'live_gap_min\',this.value)">'
      +'<span class="pg-note" style="margin:0">~</span>'
      +'<input class="pg-num" id="lcGapMax" type="number" min="1" max="120" onchange="hubLiveCfg(\'live_gap_max\',this.value)">'
      +'<span class="pg-note" style="margin:0">秒</span></div>'
      +'<div class="pg-row"><span class="pg-note" style="margin:0;min-width:64px">标题</span>'
      +'<input class="pg-input" id="lcTitle" onchange="hubLiveCfg(\'live_title\',this.value)"></div>'
      +'<div class="pg-note">模型固定用 qwen2.5vl:7b（qwen3:4b 在本机会复述任务，不适合直播）。</div></div>'
      +'<div class="pg-card"><div class="pg-h"><span>怎么真的开播</span></div>'
      +'<div class="pg-note">① 点「打开直播画面」→ 浏览器按 <b>F11</b> 全屏<br>'
      +'② 装抖音「直播伴侣」→ 添加来源 → <b>窗口捕获</b> → 选这个浏览器窗口<br>'
      +'③ 声音：装 <b>VB-CABLE</b> 虚拟声卡，直播伴侣麦克风选 <b>CABLE Output</b><br>'
      +'④ 画面已标注「AI 生成内容」——抖音要求这么做，别删</div></div>';
    hubLiveVoices();
  },
  refresh:async function(){ await hubLiveRefresh(); }
};

async function hubLiveVoices(){
  const r=await pgCall('live_voices');
  const sel=document.getElementById('lcVoice');
  if(!sel||!Array.isArray(r))return;
  const _HL=window.__dfyHubLive;
  if(_HL&&!_HL.legacyOn()){sel.innerHTML=_HL.voiceOptions(r,pgEsc);return}
  sel.innerHTML=r.map(function(v){
    return '<option value="'+pgEsc(v.id)+'">'+pgEsc(v.name)+'</option>';
  }).join('');
}

async function hubLiveRefresh(){
  if(document.hidden||!_hubOpen)return;
  const s=await pgCall('live_state');
  if(!s||s.__err){pgTxt('lcBadge','读不到');return}
  const _HL=window.__dfyHubLive;
  pgTxt('lcBadge',_HL.badgeText(s));
  pgTxt('lcStat',_HL.statText(s));
  const ln=document.getElementById('lcLine');
  if(ln)ln.textContent=_HL.lineText(s);
  pgTxt('lcErr',s.last_err||'');
  if(document.getElementById('lcVoice'))document.getElementById('lcVoice').value=s.voice||'';
  if(document.getElementById('lcGapMin'))document.getElementById('lcGapMin').value=s.gap_min||3;
  if(document.getElementById('lcGapMax'))document.getElementById('lcGapMax').value=s.gap_max||8;
  const t=document.getElementById('lcTitle');
  if(t&&document.activeElement!==t)t.value=s.title||'';
}

async function hubLiveStart(){
  const r=await pgCall('live_start');
  if(!r||r.ok===false){pgToast((r&&r.msg)||'开播失败');return}
  pgToast(r.msg||'开播了');hubLiveRefresh();
}
async function hubLiveStop(){
  const r=await pgCall('live_stop');
  pgToast((r&&r.msg)||'已停播');hubLiveRefresh();
}
async function hubLiveScreen(){
  const r=await pgCall('live_open_screen');
  pgToast((r&&r.msg)||(r&&r.url)||'打不开');
}
async function hubLiveSay(){
  const el=document.getElementById('lcSay');
  if(!el||!el.value.trim()){pgToast('先写一句');return}
  const r=await pgCall('live_say',el.value.trim());
  pgToast((r&&r.msg)||'已发送');el.value='';
}
async function hubLiveCfg(k,v){
  const r=await pgCall('live_config',k,v);
  if(!r||r.ok===false){pgToast((r&&r.msg)||'改不了');return}
  pgToast('已保存');hubLiveRefresh();
}

// 直播页开着时每 2 秒刷一次状态
setInterval(function(){
  if(_hubOpen && _hubPid==='live_cast') hubLiveRefresh();
}, 2000);

_hubViews.qq_chat={
  icon:'🐧',name:'QQ 对话',sub:'一键登录 · 收发消息 · 自动配表情包',
  mount:function(b){
    return window.__dfyHubQQ.mountChat(b);
},
  refresh:async function(){await hubQQLoadCfg();await hubQQRefresh();hubQQScanStart();hubDshLoad();hubBuddyLoad();hubMarketStatus()}
};

// ===== QQ 空间（说说）：让大肥鱼自己发空间 =====
_hubViews.qq_zone={
  icon:'🌌',name:'QQ 空间',sub:'自己发说说 · AI 代写 · 自动配图',
  mount:function(b){
    return window.__dfyHubQQ.mountZone(b);
},
  refresh:async function(){await qzLoadCfg();await qzRefresh()}
};
// ---- QQ 空间「圈子发布」页：拼 HTML 与判定已搬到 src/modules/zone.ts
// 回退：__DFY_LEGACY_ZONE=true 或 localStorage.dfy_zone_legacy='1'
function _zoneOn(){
  var M=window.__dfyZone;
  return !!(M&&typeof M.statusHtml==='function'&&!M.legacyOn());
}
function _qzEsc(s){
  var M=window.__dfyZone;
  if(M&&typeof M.esc==='function'&&!_zoneOn()){return M.esc(s);}
  return String(s||'').replace(/[&<>]/g,function(c){return({'&':'&amp;','<':'&lt;','>':'&gt;'}[c])})
}
async function qzLoadCfg(){
  var M=window.__dfyZone;
  try{
    const r=await window.pywebview.api.qq_zone_cfg();
    M.applyPlan((r&&r.cfg)||{}).forEach(function(w){
      const e=document.getElementById(w.id);if(!e)return;
      if(w.kind==='checked')e.checked=!!w.v;else e.value=w.v;
    });
    // 后端 keys / 返回的 cfg / 页面控件 三份清单对一次，漂了就落日志
    if(typeof M.keysCheck==='function'){
      const kc=M.keysCheck((r&&r.keys)||[],(r&&r.cfg)||{});
      if(!kc.ok){
        try{window.pywebview.api.log_ui_error('zonecfg','cfg keys mismatch',JSON.stringify(kc));}catch(e2){}
      }
      M.stats.keysBad=kc.ok?0:(M.stats.keysBad||0)+1;
    }
  }catch(e){}
  return;
}
async function qzSaveCfg(){
  var M=window.__dfyZone;
  try{
    const g=function(id){const e=document.getElementById(id);return e?e.value:''};
    const ck=function(id){const e=document.getElementById(id);return e?!!e.checked:false};
    const r=await window.pywebview.api.qq_zone_set_cfg(M.cfgPayload(g,ck));
    const h=document.getElementById('qzHint');
    if(h){
      if(r&&r.ok){
        const sk=(r.skipped||[]).length;
        const sv=(r.saved||Object.keys(r.changed||{})).length;
        h.textContent=sk?('已保存 '+sv+' 项，忽略 '+sk+' 项未知键'):('已保存'+(sv?(' '+sv+' 项'):''));
      }else{
        h.textContent='保存失败：'+((r&&r.error)||'未知错误');
      }
    }
    qzRefresh();
  }catch(e){}
  return;
}
function qzImgModeChange(){
  var M=window.__dfyZone;
  const m=document.getElementById('qzImgMode'),n=document.getElementById('qzImgName');
  if(n)n.style.display=M.imgNameVisible((m&&m.value)||'')?'':'none';
  return;
}
async function qzRefresh(){
  const sd=document.getElementById('qzStatus');
  let st=null;try{st=await window.pywebview.api.qq_zone_status()}catch(e){}
  if(!st||!st.ok){if(sd)sd.textContent='状态读取失败'+((st&&st.error)?'：'+st.error:'');return}
  var _qM=window.__dfyZone;
  if(_qM&&typeof _qM.statusHtml==='function'&&!_zoneOn()){
    if(sd)sd.innerHTML=_qM.statusHtml(st);
    const _hb=document.getElementById('qzHist');
    if(!_hb)return;
    _hb.innerHTML=_qM.historyHtml(st.history||[]);
    return;
  }
  if(sd){
    const nxt=st.next_auto_at?new Date(st.next_auto_at*1000).toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit'}):'—';
    sd.innerHTML=(st.online?'✅ NapCat 已连接':'⭕ NapCat 未连接（先启动 QQ 对话并登录）')
      +' · QQ '+(st.uin||'?')+(st.nick?' '+_qzEsc(st.nick):'')
      +'<br>图库 '+st.sticker_count+' 张 · 今日已发 <b>'+st.today+'</b>/'+st.daily_limit+' 条'
      +' · 自动发 '+(st.auto?('开'+(st.dry_run?'（试运行）':'')+'，下次 '+nxt):'关')
      +(st.last_error?'<br><span style="color:#e08080">上次错误：'+_qzEsc(st.last_error)+'</span>':'');
  }
  const box=document.getElementById('qzHist');
  if(!box)return;
  const list=(st.history||[]);
  if(!list.length){box.innerHTML='<div class="pg-note">还没发过。上面的「发到空间」或「让大肥鱼写一条」试试。</div>';return}
  box.innerHTML=list.map(function(h){
    return '<div style="padding:7px 0;border-bottom:1px solid var(--border)">'
      +'<div style="color:var(--text2);font-size:11px">'+_qzEsc(h.time)+' · '
      +(h.mode==='auto'?'自动':(h.mode==='ai'?'AI 代写':'手动'))
      +(h.ok?' · <span style="color:#5fbf7f">已发布</span>':' · <span style="color:#e08080">失败</span>')
      +(h.images&&h.images.length?' · 🖼':'')+'</div>'
      +'<div style="margin:3px 0;line-height:1.5">'+_qzEsc(h.text)+'</div>'
      +(h.err?'<div style="color:#e08080;font-size:11px">'+_qzEsc(h.err)+'</div>':'')
      +(h.tid?'<button class="opt" style="padding:1px 8px;font-size:11px;margin-top:3px" onclick="qzDelete(\''+_qzEsc(h.tid)+'\')">删除这条</button>':'')
      +'</div>';
  }).join('');
}
async function qzPreview(){
  var M=window.__dfyZone;
  const t=document.getElementById('qzText'),h=document.getElementById('qzHint');
  const hint0=t?t.value.trim():'';
  if(h)h.textContent='正在写…';
  try{
    const r=await window.pywebview.api.qq_zone_preview(hint0);
    if(r&&r.ok){
      if(t)t.value=r.text;
      if(h)h.textContent=M.previewHint(r);
      qzImgModeChange();
    }else if(h)h.textContent=M.previewHint(r);
  }catch(e){if(h)h.textContent=M.MSG.genFail;}
  return;
}
async function qzPublish(){
  var M=window.__dfyZone;
  const t=document.getElementById('qzText'),h=document.getElementById('qzHint');
  const text=t?t.value.trim():'';
  const mode=(document.getElementById('qzImgMode')||{}).value||'auto';
  const name=(document.getElementById('qzImgName')||{}).value||'';
  const ck=M.publishCheck(text,mode,name);
  if(!ck.ok){if(h)h.textContent=ck.hint;return}
  if(h)h.textContent='正在发…';
  try{
    const r=await window.pywebview.api.qq_zone_publish(text,mode==='pick'?name:'',mode==='auto');
    if(r&&r.ok){
      if(h)h.textContent=M.publishHint(r);
      if(t)t.value='';
      qzRefresh();
    }else if(h)h.textContent=M.publishHint(r);
  }catch(e){if(h)h.textContent=M.MSG.publishFailPrefix+M.MSG.publishFail;}
  return;
}
async function qzDelete(tid){
  if(!confirm('确定删掉这条说说？'))return;
  try{
    const r=await window.pywebview.api.qq_zone_delete(tid);
    if(!(r&&r.ok))alert('删除失败：'+((r&&r.error)||'未知'));
    qzRefresh();
  }catch(e){alert('删除失败');}
}
async function hubQQLoadCfg(){
  try{
    const a=window.pywebview.api;
    const M=window.__dfyHubQQAct, useM=!!(M&&!M.legacyOn());
    const auto=await a.load_setting('qq_autostart'),emo=await a.load_setting('qq_stickers'),bm=await a.load_setting('qq_brain_mode');
    const ae=document.getElementById('qqHubAuto'),ee=document.getElementById('qqHubEmo'),bs=document.getElementById('qqHubBrain');
    if(ae)ae.checked=String(auto)==='1';
    if(ee)ee.checked=(String(emo)!=='0');
    if(bs)bs.value=(bm||'desktop');
    // 语音设置
    try{
      const vOn=await a.load_setting('qq_voice_enabled'),vName=await a.load_setting('qq_voice_name'),
            vRate=await a.load_setting('qq_voice_rate'),vProb=await a.load_setting('qq_voice_prob'),
            vText=await a.load_setting('qq_voice_text');
      _qqFillVoices(vName||'zh-CN-XiaoyiNeural');
      const ve=document.getElementById('qqHubVoice'),vn=document.getElementById('qqHubVoiceName'),
            vr=document.getElementById('qqHubVoiceRate'),vp=document.getElementById('qqHubVoiceProb'),
            vt=document.getElementById('qqHubVoiceText');
      if(ve)ve.checked=(String(vOn)==='1');
      if(vr)vr.value=(vRate||'+8%');
      if(vp){vp.value=useM?M.voiceProb(vProb):((vProb==null||vProb==='')?25:parseInt(vProb,10));
             const l=document.getElementById('qqVoiceProbV');if(l)l.textContent=vp.value+'%';}
      if(vt)vt.checked=(String(vText)==='1');
    }catch(e){}
    const p=await a.qq_paths();
    const c=(p&&p.cfg)||{};
    const set=function(id,v){const e=document.getElementById(id);if(e)e.value=(v==null?'':v)};
    set('qqHubBot',c.qq_bot);set('qqHubApiPort',c.api_port);set('qqHubPort',c.bridge_port);
    set('qqHubExe',c.qq_exe);set('qqHubNap',c.napcat_dir);
    const pm=document.getElementById('qqHubPathMsg');
    if(pm)pm.textContent=useM?M.pathMsg(p):((p&&p.ok)?'文件都在 ✓':('缺：'+((p&&p.missing)||[]).join('、')));
  }catch(e){}
}
let _QQ_VOICES=null;
async function _qqFillVoices(cur){
  const sel=document.getElementById('qqHubVoiceName');if(!sel)return;
  const M=window.__dfyHubQQAct, useM=!!(M&&!M.legacyOn());
  if(!_QQ_VOICES){
    try{const r=await window.pywebview.api.qq_voice_list();_QQ_VOICES=(r&&r.voices)||[]}catch(e){_QQ_VOICES=[]}
    if(!_QQ_VOICES||!_QQ_VOICES.length)_QQ_VOICES=[
      ['zh-CN-XiaoyiNeural','晓伊（少女，默认）'],
      ['zh-CN-XiaoxiaoNeural','晓晓（温柔女声）'],
      ['zh-CN-YunxiNeural','云希（少年男声）']];
  }
  sel.innerHTML=useM?M.voiceOptions(_QQ_VOICES):_QQ_VOICES.map(function(v){return '<option value="'+v[0]+'">'+v[1]+'</option>'}).join('');
  if(cur)sel.value=cur;
}
// ===== DeepBuddy 执行层 =====
// 第 119 块起动作在 hubqqact.ts（buddyLoad / buddyLaunch / buddyTools），这里只转发；
// 回退开关打开时走下面这段老实现。
async function hubBuddyLoad(){
  const M=window.__dfyHubQQAct;
  if(M&&!M.legacyOn()&&M.buddyLoad) return M.buddyLoad();
  const el=document.getElementById('qqBuddyStat'); if(!el)return;
  let s={};
  try{ s=await pywebview.api.qq_buddy_status(); }catch(e){ el.textContent='读不到状态'; return; }
  el.innerHTML=(s.running?'🟢 运行中':'⚪ 未启动')
    +(s.loaded?(' · 工具 '+(s.tools||0)+' 个'):'')
    +((s.exists===false)?' · 找不到文件':'');
}
async function hubBuddyLaunch(){
  const M=window.__dfyHubQQAct;
  if(M&&!M.legacyOn()&&M.buddyLaunch) return M.buddyLaunch();
  const el=document.getElementById('qqBuddyStat'); if(el)el.textContent='启动中…';
  let r={};
  try{ r=await pywebview.api.qq_buddy_launch(); }catch(e){ r={ok:false,error:String(e)}; }
  if(!r.ok) alert('启动失败：'+(r.error||''));
  setTimeout(hubBuddyLoad,1500);
}
async function hubBuddyTools(){
  const M=window.__dfyHubQQAct;
  if(M&&!M.legacyOn()&&M.buddyTools) return M.buddyTools();
  const box=document.getElementById('qqBuddyTools'); if(!box)return;
  if(box.style.display!=='none'){ box.style.display='none'; return; }
  box.style.display='block'; box.textContent='读取中…';
  let r={tools:[]};
  try{ r=await pywebview.api.qq_buddy_tools(); }catch(e){}
  const ts=r.tools||[];
  box.textContent = ts.length
    ? ts.map(t=>'· '+t.name+(t.description?('  — '+t.description.slice(0,70)):'')).join('\n')
    : '（没加载到工具）';
}

// ===== DSH 插件转接口 =====
async function hubDshLoad(){
  const el=document.getElementById('qqDshStat'); if(!el)return;
  let st={};
  try{ st=await pywebview.api.qq_dsh_status(); }catch(e){ el.textContent='读不到状态'; return; }
  const M=window.__dfyHubQQAct, useM=!!(M&&!M.legacyOn());
  el.innerHTML=useM?M.dshStatHtml(st)
    :((st.online?'✅ 在线':'⚪ 离线')
    +(st.online?(' · 注入 '+(st.context_len||0)+' 字 · 工具 '+(st.tools||0)+' 个'):'')
    +(st.enabled?'':'（设置里已关闭）'));
  const box=document.getElementById('qqDshPlugins'); if(!box)return;
  const list=st.installed||[];
  if(!list.length){ box.textContent='还没装插件'; return; }
  if(useM){ box.innerHTML=M.dshPluginsHtml(list); return; }
  box.innerHTML=list.map(p=>{
    const ok=p.loaded?'<span style="color:#2e9e5b">已加载</span>':'<span style="opacity:.6">未加载</span>';
    return '<label class="pg-chk" style="display:block;margin:6px 0">'
      +'<input type="checkbox" '+(p.enabled?'checked':'')+' onchange="hubDshToggle(\''+p.name+'\',this.checked)"> '
      +'<b>'+p.name+'</b> <span class="pg-note">v'+(p.version||'?')+' · '+ok+'</span>'
      +'<div class="pg-note" style="margin-left:22px">'+((p.description||'').slice(0,110))+'</div></label>';
  }).join('');
}
async function hubDshStart(){
  const el=document.getElementById('qqDshStat'); if(el)el.textContent='启动中…';
  const M=window.__dfyHubQQAct;
  try{ const r=await pywebview.api.qq_dsh_start(); if(!r.ok)alert((M&&!M.legacyOn())?M.buddyLaunchFail(r):('启动失败：'+(r.error||''))); }catch(e){}
  await hubDshLoad();
}
// ================= 引擎准备条：首次启动下载插件引擎 =================
// 引擎不随安装包分发，第一次用时才从分发源拉（分卷 + 断点续传 + SHA256 校验）。
// 这里只负责把进度显示出来，不打断用户；下完自动刷新插件列表。
let _engPollTimer = null;
let _engHadShown = false;
let _engDoneHideTimer = null;

function _engBar() { return document.getElementById('engBar'); }
function _engSet(cls) {
  const d = document.getElementById('engDot');
  if (d) d.className = 'engdot' + (cls ? ' ' + cls : '');
}

function _engFmt(n) {
  const _M = window.__dfyEngine;
  if (_M && !_M.legacyOn()) return _M.fmt(n);
  if (!n || n < 1024) return (n || 0) + ' B';
  const u = ['KB', 'MB', 'GB'];
  let i = -1;
  do { n /= 1024; i++; } while (n >= 1024 && i < 2);
  return n.toFixed(1) + ' ' + u[i];
}

function engineShowBar(text, pct, mode) {
  const bar = _engBar(); if (!bar) return;
  bar.style.display = 'flex';
  _engHadShown = true;
  if (_engDoneHideTimer) { clearTimeout(_engDoneHideTimer); _engDoneHideTimer = null; }
  const _M = window.__dfyEngine, useM = !!(_M && !_M.legacyOn());
  const t = document.getElementById('engTxt');
  const f = document.getElementById('engFill');
  const p = document.getElementById('engPct');
  const retry = document.getElementById('engRetry');
  const hide = document.getElementById('engHide');
  const bp = useM ? _M.barPlan(mode) : {
    retry: mode === 'err' ? 'inline-block' : 'none',
    hide: mode === 'done' ? 'inline-block' : 'none',
    trackHidden: mode === 'done' || mode === 'err',
    pctHidden: mode === 'done' || mode === 'err',
    dot: mode === 'done' ? 'ok' : (mode === 'err' ? 'err' : '')
  };
  if (t) t.textContent = text;
  if (f) f.style.width = (useM ? _M.clampPct(pct) : Math.max(0, Math.min(100, pct))) + '%';
  if (p) p.textContent = useM ? _M.pctText(pct) : (Math.round(pct) + '%');
  if (retry) retry.style.display = bp.retry;
  if (hide) hide.style.display = bp.hide;
  const track = bar.querySelector('.engtrack');
  if (track) track.style.display = bp.trackHidden ? 'none' : '';
  if (p) p.style.display = bp.pctHidden ? 'none' : '';
  _engSet(bp.dot);
}

function engineHideBar() {
  const bar = _engBar(); if (bar) bar.style.display = 'none';
}

function _engApplyStatus(st) {
  const _M = window.__dfyEngine, useM = !!(_M && !_M.legacyOn());
  const p = _M.statusPlan(st);
  if (p.kind === 'skip') return;
  if (p.kind === 'installed') {
    if (_engPollTimer) { clearInterval(_engPollTimer); _engPollTimer = null; }
    if (_engHadShown) {
      engineShowBar(p.text, p.pct, 'done');
      _engDoneHideTimer = setTimeout(engineHideBar, 4000);
      _engHadShown = false;
      // 引擎刚到时刷新一次插件列表，让市场装的插件显示出来
      try { _engRefreshPlugins(); } catch (e) {}
    }
    return;
  }
  if (p.kind === 'running') {
    engineShowBar(p.text, p.pct, 'run');
    if (!_engPollTimer) _engPollTimer = setInterval(enginePoll, 1200);
    return;
  }
  if (p.kind === 'error') {
    engineShowBar(p.text, p.pct, 'err');
    if (_engPollTimer) { clearInterval(_engPollTimer); _engPollTimer = null; }
    return;
  }
  // idle：还没开始。有下载源就等一下自动流程，没源就提示一次。
  if (p.noSource && !_engHadShown) {
    engineShowBar(_M.NO_SOURCE_TEXT, 0, 'err');
    const r = document.getElementById('engRetry');
    if (r) r.style.display = 'none';
    const h = document.getElementById('engHide');
    if (h) h.style.display = 'inline-block';
  }
  return;
}

async function enginePoll() {
  if(document.hidden||!window.pywebview)return;
  try {
    const st = await pywebview.api.engine_status();
    _engApplyStatus(st);
  } catch (e) {}
}

async function engineRetry() {
  const _M = window.__dfyEngine, useM = !!(_M && !_M.legacyOn());
  engineShowBar(useM ? _M.RETRY_TEXT : '正在重新准备插件引擎…', 0, 'run');
  try {
    const r = await pywebview.api.engine_install();
    if (!r || !r.ok) engineShowBar(useM ? _M.retryFail(r) : ('启动失败：' + ((r && r.error) || '未知')), 0, 'err');
    if (!_engPollTimer) _engPollTimer = setInterval(enginePoll, 1200);
  } catch (e) {
    engineShowBar(useM ? _M.retryErr(e.message) : ('启动失败：' + e.message), 0, 'err');
  }
}

// 后端主动推的事件（开始/完成/失败）
window.__dfyEngineEvent = function (payload) {
  try {
    const _M = window.__dfyEngine, useM = !!(_M && !_M.legacyOn());
    if (useM) {
      const p = _M.eventPlan(payload);
      if (p.kind === 'start') {
        engineShowBar(p.text, p.pct, 'run');
        if (!_engPollTimer) _engPollTimer = setInterval(enginePoll, 1200);
      } else if (p.kind === 'done') {
        _engHadShown = true;
        engineShowBar(p.text, p.pct, 'done');
        _engDoneHideTimer = setTimeout(engineHideBar, 4000);
        try { _engRefreshPlugins(); } catch (e) {}
      } else if (p.kind === 'error') {
        engineShowBar(p.text, p.pct, 'err');
      }
      // no_source 静默、其他忽略，与老代码一致
      return;
    }
    const p = typeof payload === 'string' ? JSON.parse(payload) : payload;
    if (!p) return;
    if (p.kind === 'start') {
      engineShowBar('正在准备插件引擎…', 0, 'run');
      if (!_engPollTimer) _engPollTimer = setInterval(enginePoll, 1200);
    } else if (p.kind === 'done') {
      _engHadShown = true;
      engineShowBar('插件引擎已就绪' + (p.detail ? ' · ' + p.detail : ''), 100, 'done');
      _engDoneHideTimer = setTimeout(engineHideBar, 4000);
      try { _engRefreshPlugins(); } catch (e) {}
    } else if (p.kind === 'error') {
      engineShowBar('插件引擎准备失败：' + (p.detail || '未知原因'), 0, 'err');
    } else if (p.kind === 'no_source') {
      // 没配下载源：静默，不打扰
    }
  } catch (e) {}
};

// 引擎到位后刷新一次插件视图，让市场装的插件立刻出现在列表里
function _engRefreshPlugins() {
  try { window._dfList = []; } catch (e) {}
  try { if (typeof _dfLoadInstalled === 'function') _dfLoadInstalled(); } catch (e) {}
  try { if (typeof renderPluginDock === 'function') renderPluginDock(); } catch (e) {}
}

// 启动即查一次；在跑就开轮询
setTimeout(enginePoll, 800);

async function hubMarketOpen(){
  const el=document.getElementById('qqMarketStat');
  const M=window.__dfyHubQQAct, useM=!!(M&&!M.legacyOn());
  try{
    const r=await pywebview.api.qq_market_open();
    if(r&&r.embedded){
      // 安装版没有独立市场窗口：在应用内打开插件中心并切到市场页
      if(el) el.textContent=useM?M.marketOpenMsg(r).text:'已在应用内打开插件市场';
      openPluginHub();
      hubShow('market');
      return;
    }
    if(r.ok){
      if(el) el.textContent=useM?M.marketOpenMsg(r).text:(r.already ? '窗口已开着（已切到前面）' : '窗口已打开');
      if(!r.already) setTimeout(hubMarketStatus, 2500);
    }else{
      if(el) el.textContent=useM?M.marketOpenMsg(r).text:('打开失败：'+(r.error||''));
      alert('插件市场打不开：' + (r.error||'未知原因'));
    }
  }catch(e){
    if(el) el.textContent='打开失败：'+e.message;
    alert('插件市场打不开：' + e.message);
  }
}
async function hubMarketStatus(){
  const el=document.getElementById('qqMarketStat'); if(!el) return;
  try{
    const s=await pywebview.api.qq_market_status();
    const M=window.__dfyHubQQAct;
    if(M&&!M.legacyOn()){el.textContent=M.marketBits(s);return}
    const bits=[];
    if(s.total) bits.push(s.total+' 个插件');
    if(s.pid) bits.push('窗口开着');
    if(s.fetching) bits.push('联网中');
    else if(s.age!=null) bits.push(s.age<90?'刚更新':Math.round(s.age/60)+' 分钟前');
    if(s.error) bits.push('⚠ '+String(s.error).slice(0,40));
    el.textContent = bits.join(' · ') || '与官方市场同源 · 联网';
  }catch(e){ el.textContent='状态读取失败'; }
}
async function hubDshRestart(){
  const el=document.getElementById('qqDshStat'); if(el)el.textContent='重启中…（约 10 秒）';
  const M=window.__dfyHubQQAct;
  try{ const r=await pywebview.api.qq_dsh_restart(); if(!r.ok)alert((M&&!M.legacyOn())?M.dshRestartFail(r):('重启失败：'+(r.error||''))); }catch(e){}
  setTimeout(hubDshLoad,3000);
}
async function hubDshToggle(name,on){
  const M=window.__dfyHubQQAct, useM=!!(M&&!M.legacyOn());
  try{
    const r=await pywebview.api.qq_dsh_toggle(name,on);
    if(r.ok&&r.need_restart){
      if(confirm(useM?M.dshToggleConfirm(name,on):((on?'已启用 ':'已停用 ')+name+'，需要重启宿主才生效。现在重启？'))) await hubDshRestart();
    }
  }catch(e){}
  await hubDshLoad();
}
async function hubDshSearch(hot){
  const box=document.getElementById('qqDshMarket'); if(!box)return;
  const q=hot?'':(document.getElementById('qqDshQ').value||'').trim();
  box.textContent='搜索中…';
  let r={items:[]};
  try{ r=await pywebview.api.qq_dsh_search(q); }catch(e){ box.textContent='搜索失败'; return; }
  const items=r.items||[];
  if(!items.length){ box.textContent='没搜到相关插件'; return; }
  const M=window.__dfyHubQQAct;
  if(M&&!M.legacyOn()){box.innerHTML=M.dshMarketHtml(items);return}
  box.innerHTML=items.map(p=>
    '<div style="display:flex;gap:8px;align-items:flex-start;padding:6px 0;border-bottom:1px solid rgba(128,128,128,.15)">'
    +'<div style="flex:1"><b>'+p.name+'</b> '
    +'<span class="pg-note">['+(p.source||'npm')+']</span>'
    +(p.version?' <span class="pg-note">v'+p.version+'</span>':'')
    +(p.stars?' <span class="pg-note">★'+p.stars+'</span>':'')
    +'<div class="pg-note">'+((p.description||'').slice(0,120))+'</div></div>'
    +(p.installed
      ?'<span class="pg-note" style="white-space:nowrap">已装</span>'
      :'<button class="opt" onclick="hubDshInstall(\''+(p.install||p.name).replace(/'/g,'')+'\')">安装</button>')
    +'</div>').join('');
}
async function hubDshInstall(name){
  const M=window.__dfyHubQQAct, useM=!!(M&&!M.legacyOn());
  if(!confirm(useM?M.dshInstallConfirm(name):('安装 '+name+' 到插件宿主？装完需要重启宿主。')))return;
  const box=document.getElementById('qqDshMarket');
  if(box)box.insertAdjacentHTML('afterbegin',useM?M.dshInstallTipHtml(name):('<div id="qqDshInstalling" class="pg-note">正在安装 '+name+'…（可能要 1~2 分钟）</div>'));
  let r={};
  try{ r=await pywebview.api.qq_dsh_install(name); }catch(e){ r={ok:false,error:String(e)}; }
  const tip=document.getElementById('qqDshInstalling'); if(tip)tip.remove();
  if(r.ok){ alert('装好了。重启宿主后生效。'); await hubDshRestart(); }
  else alert(useM?M.dshInstallFailText(r):('安装失败：\n'+(r.error||'').slice(0,400)));
}
async function hubDshCtx(){
  const box=document.getElementById('qqDshCtxBox'); if(!box)return;
  if(box.style.display!=='none'){ box.style.display='none'; return; }
  box.style.display='block'; box.textContent='读取中…';
  let r={parts:[]};
  try{ r=await pywebview.api.qq_dsh_context(); }catch(e){}
  const M=window.__dfyHubQQAct;
  if(M&&!M.legacyOn()){box.textContent=M.dshCtxText(r);return}
  const rows=(r.parts||[]).map(p=>'【'+p.name+' / '+p.kind+'】\n'+p.text).join('\n\n');
  box.textContent=(r.mood?('心情：'+r.mood+'\n\n'):'')+(rows||'（当前没有注入内容）');
}

async function hubQQVoiceTry(){
  const g=function(id){const e=document.getElementById(id);return e?(e.value||'').trim():''};
  const txt=g('qqVoiceTry')||'在的呀，我在听你说呢。';
  pgToast('正在合成语音…');
  let r=null;
  try{r=await window.pywebview.api.qq_voice_say(txt,g('qqHubTarget'))}catch(e){r={ok:false,error:e.message}}
  const M=window.__dfyHubQQAct;
  const vn=((document.getElementById('qqHubVoiceName')||{}).value||'');
  if(M&&!M.legacyOn())pgToast(M.voiceTryMsg(r,vn));
  else if(r&&r.ok)pgToast('已发到你 QQ（'+r.kb+'KB，音色 '+vn+'）');
  else pgToast('发不出去：'+((r&&r.error)||'未知'));
}
async function hubQQSavePath(){
  const g=function(id){const e=document.getElementById(id);return e?e.value.trim():''};
  const pm=document.getElementById('qqHubPathMsg');
  const M=window.__dfyHubQQAct, useM=!!(M&&!M.legacyOn());
  if(pm)pm.textContent='保存中…';
  try{
    const r=await window.pywebview.api.qq_cfg_save({qq_bot:g('qqHubBot'),qq_api_port:g('qqHubApiPort'),
      qq_exe:g('qqHubExe'),qq_napcat_dir:g('qqHubNap')});
    if(pm)pm.textContent=useM?M.savePathMsg(r):((r&&r.ok)?'已保存 ✓':'保存失败');
    if(r&&r.ok)hubQQLoadCfg();
  }catch(e){if(pm)pm.textContent='保存失败';}
}
async function hubQQSave(){
  try{
    const a=window.pywebview.api;
    const on=document.getElementById('qqHubAuto').checked;
    try{await a.qq_set_autostart(on)}catch(e){await a.save_setting('qq_autostart',on?'1':'0')}
    await a.save_setting('qq_stickers',document.getElementById('qqHubEmo').checked?'1':'0');
    await a.save_setting('qq_brain_mode',document.getElementById('qqHubBrain').value);
    // 语音
    const vg=function(id){const e=document.getElementById(id);return e?e:null};
    const vOn=vg('qqHubVoice'),vName=vg('qqHubVoiceName'),vRate=vg('qqHubVoiceRate'),
          vProb=vg('qqHubVoiceProb'),vText=vg('qqHubVoiceText');
    if(vOn)await a.save_setting('qq_voice_enabled',vOn.checked?'1':'0');
    if(vName)await a.save_setting('qq_voice_name',vName.value);
    if(vRate)await a.save_setting('qq_voice_rate',vRate.value||'+8%');
    if(vProb)await a.save_setting('qq_voice_prob',String(vProb.value));
    if(vText)await a.save_setting('qq_voice_text',vText.checked?'1':'0');
    await a.qq_reload();
  }catch(e){}
}
// ---- 一键启动 / 关 QQ / 拿窗口 ----
async function hubQQLaunch(force){
  const M=window.__dfyQQLaunch, useM=!!(M&&!M.legacyOn());
  const b=document.getElementById('qqHubGo'),msg=document.getElementById('qqHubLaunchMsg');
  const _busy=useM?M.BUSY:{disabled:true,text:'启动中…'};
  const _idle=useM?M.IDLE:{disabled:false,text:'🚀 启动 QQ 并登录'};
  const restore=function(){if(b){b.disabled=_idle.disabled;b.textContent=_idle.text}};
  if(b){b.disabled=_busy.disabled;b.textContent=_busy.text}
  if(msg)msg.textContent=useM?M.PREP:'正在准备…';
  let r=null;
  try{r=await window.pywebview.api.qq_launch(!!force)}catch(e){if(msg)msg.textContent=useM?M.launchErr(e.message):('启动失败：'+e.message);restore();return}
  // 机器上还开着你的 QQ：机器人注入不进去，问一句再关
  if(r&&!r.ok&&r.need_confirm){
    const ok=confirm(useM?M.needConfirm(r.count):('机器人要独占 QQ 客户端才能注入 NapCat。\n\n现在开着 QQ（约 '+r.count+' 个窗口），会被一起关掉——你自己的号也会下线，登录好之后可以再开回来。\n\n继续？'));
    if(!ok){if(msg)msg.textContent=useM?M.CANCEL:'已取消。你自己的 QQ 没动。';restore();return}
    try{r=await window.pywebview.api.qq_launch(true)}catch(e){if(msg)msg.textContent=useM?M.launchErr(e.message):('启动失败：'+e.message);restore();return}
  }
  if(r&&!r.ok){if(msg)msg.textContent=useM?M.launchFail(r):('启动失败：'+(r.error||'未知'));restore()}
  hubQQTick(true);
}
async function hubQQForce(){
  const M=window.__dfyQQLaunch, useM=!!(M&&!M.legacyOn());
  if(!confirm(useM?M.FORCE_ASK:'会关掉现在开着的所有 QQ（包括你自己在用的号），然后重新注入机器人。\n\n登录好之后你可以再把 QQ 开回来。确定？'))return;
  hubQQLaunch(true);
}
async function hubQQKill(){
  const M=window.__dfyQQLaunch, useM=!!(M&&!M.legacyOn());
  if(!confirm(useM?M.KILL_ASK:'关掉机器人那个 QQ？你自己登着的 QQ 不会被关。'))return;
  try{await window.pywebview.api.qq_kill('bot')}catch(e){}
  hubQQTick(true);
}
async function hubQQBring(){
  let r=null;try{r=await window.pywebview.api.qq_bring()}catch(e){}
  if(!(r&&r.ok)){
    const M=window.__dfyQQLaunch;
    pgToast((M&&!M.legacyOn())?M.BRING_FAIL:'没找到 QQ 窗口，先点「启动 QQ 并登录」');
  }
}
// ---- QQ 对话页运行层（扫码面板 / 进度轮询 / 发消息）已搬到 src/modules/qqpage.ts（第 120 块）----
// 全局名 hubQQScan / hubQQScanStart / hubQQScanStop / hubQQScanReset / hubQQScanBring / hubQQTick /
// hubQQRefresh / hubQQFixReport / hubQQSend 由 qqpage.ts 的 install() 挂回 window，onclick 不用改。

_hubViews.__switches={
  icon:'⚙',name:'插件开关',sub:'改完重启大肥鱼生效',
  mount:function(b){
    return window.__dfyHubSwitch.mount(b);
},
  refresh:async function(){
    const list=await pgCall('plugin_list');
    const box=document.getElementById('swList');if(!box)return;
    if(!Array.isArray(list)){box.textContent='拿不到清单';return}
    box.innerHTML='';
    list.forEach(function(p){
      const n=(p.apis||[]).length;
      const it=document.createElement('div');it.className='pg-item';
      const _SW=window.__dfyHubSwitch;
      const _D=window.__dfyDock;
      if(_SW&&!_SW.legacyOn())it.innerHTML=_SW.rowInner(p,pgEsc);
      else if(_D&&!_D.legacyOn())it.innerHTML=_D.swRowHtml(p,pgEsc);
      else it.innerHTML='<input type="checkbox" '+(p.enabled?'checked':'')+(p.ok?'':' disabled')+'>'
        +'<span class="nm">'+pgEsc(p.name)+' <span class="sub">v'+pgEsc(p.version||'?')
        +(n?' · '+n+' 个接口':' · 没接口')+(p.ok?'':' · '+pgEsc(p.note||'加载失败'))+'</span></span>'
        +'<span class="sub">'+pgEsc(p.id)+'</span>';
      const cb=it.querySelector('input');
      cb.onchange=function(){hubSwToggle(p.id,this.checked,this)};
      box.appendChild(it);
    });
  }
};
async function hubSwToggle(id,on,el){
  const _D=window.__dfyDock, useD=!!(_D&&!_D.legacyOn());
  const r=await pgCall('plugin_set_enabled',id,on?1:0);
  if(r&&r.ok){
    if(el){
      if(el.classList&&el.classList.contains('hub-sw'))el.classList.toggle('on',!!on);
      else el.checked=!!on;
    }
    const p=(_HUBLIST||[]).filter(function(x){return x.id===id})[0];
    if(p)p.enabled=!!on;
    pgToast(useD?_D.swToggleMsg(r):(r.note||'已保存，重启后生效'));
    if(_hubTab==='installed')hubRenderInstalled();
  }else{
    pgToast(useD?_D.swToggleFail(r):('改不了：'+((r&&(r.error||r.__err))||'')));
    if(el&&el.checked!==undefined)el.checked=!on;
  }
}

async function hubSwToggleDsh(pkg,on,el){
  const _D=window.__dfyDock, useD=!!(_D&&!_D.legacyOn());
  const r=await pgCall('qq_dsh_toggle',pkg,on?1:0);
  if(r&&r.ok){
    if(el){
      if(el.classList&&el.classList.contains('hub-sw'))el.classList.toggle('on',!!on);
      else el.checked=!!on;
    }
    const p=(_HUBLIST||[]).filter(function(x){return x.kind==='dsh'&&(x.pkg||x.name)===pkg})[0];
    if(p)p.enabled=!!on;
    // 名单变了必须重启宿主才真正加载，顺手重启，避免"点了没反应"
    const rr=await pgCall('qq_dsh_restart');
    pgToast(useD?_D.dshToggleMsg(rr,on):((rr&&rr.ok)?('已'+(on?'启用':'停用')+'，宿主已重启'):'已保存，宿主重启后生效'));
    if(_hubTab==='installed')hubRenderInstalled();
  }else{
    pgToast(useD?_D.swToggleFail(r):('改不了：'+((r&&(r.error||r.__err))||'')));
  }
}

// ---- 左侧插件停靠栏（点图标直接进插件中心对应页）----
async function renderPluginDock(){
  const _D=window.__dfyDock, useD=!!(_D&&!_D.legacyOn());
  const row=document.getElementById('pluginDockRow');if(!row)return;
  const list=await pgCall('plugin_list');
  if(!Array.isArray(list)){
    row.innerHTML=useD?_D.DOCK_FAIL:'<span style="font-size:11px;color:var(--text2)">插件没加载</span>';
    return;
  }
  row.innerHTML='';
  const items=useD?_D.dockList(list):list.filter(function(p){return p.ok&&p.enabled&&p.kind!=='dsh'});
  items.forEach(function(p){
    const it=useD?_D.dockItem(p):{icon:p.icon||'🧩',title:p.name+'（点开插件中心）',id:p.id};
    const b=document.createElement('div');
    b.className='pd';b.textContent=it.icon;b.title=it.title;
    b.onclick=function(){openPluginHub(it.id)};
    row.appendChild(b);
  });
  if(!row.children.length)row.innerHTML=useD?_D.DOCK_EMPTY:'<span style="font-size:11px;color:var(--text2)">没有可用插件</span>';
}

async function __dfyKick(){for(let i=0;i<200&&!(window.__dfyModel&&window.__dfySettings&&window.__dfyChatList);i++)await new Promise(r=>setTimeout(r,50));refreshModelSel();setMode('balanced');setLang('zh-CN');setThemeMode('auto');boot();render();} // 模块脚本是 defer，先等 TS 模块挂好再启动
async function waitApi(){
  if(window.pywebview&&window.pywebview.api)return true;
  for(let i=0;i<300;i++){
    if(window.pywebview&&window.pywebview.api)return true;
    await new Promise(r=>setTimeout(r,100));
  }
  return !!(window.pywebview&&window.pywebview.api);
}
// D 包（2026-12-15）：下面这些模块的老实现已经删掉了，只剩模块这一条路。
// 模块要是没加载上，功能会直接报错而不是悄悄降级——所以启动时先点一次名，
// 缺了就把名字喊出来，不要让人对着"某块面板空白"猜半天。
const _DFY_REQUIRED_NS=['__dfyModel','__dfyCloud','__dfySettings','__dfyEngine',
  '__dfyHubPages','__dfyHubBili','__dfyHubQQ','__dfyHubSwitch','__dfyHubSoul','__dfySoul'];
function _dfyCheckModules(){
  const miss=_DFY_REQUIRED_NS.filter(function(n){return !window[n]});
  if(!miss.length)return true;
  const msg='前端模块没加载上：'+miss.join('、')+'（这些模块的老实现已删除，相关功能会报错，请重新构建 web 前端）';
  try{console.error('[dfy] '+msg)}catch(e){}
  try{if(typeof pgToast==='function')pgToast(msg)}catch(e){}
  return false;
}
async function boot(){
  await waitApi();
  _dfyCheckModules();
  try{await applyCloudConfig()}catch(e){}
  await loadChats();
  loadSampling();   // 采样温度缓存，提示词模块启动就要用
  try{renderPluginDock()}catch(e){}
  // 默认打开主对话
  if(currentId===null){loadChat('main')}
  applySumMode();   // 恢复摘要面板上次选的形态（浮层 / 抽屉）
  // 恢复保存的设置
  try{
    const eng=await window.pywebview.api.load_setting('searchEngine');searchEngine=eng||'duckduckgo';{const es=document.getElementById('engineSel');if(es)es.value=searchEngine}
    const av=await window.pywebview.api.load_setting('aiAvatar');if(av){setAiAvatar(av)}
    const tm=await window.pywebview.api.load_setting('themeMode');if(tm){setThemeMode(tm)}else{setThemeMode('auto')};
    // 原生 DSH 已并入「新工作任务」，启动时不再自动进那个全屏框架；顺手把旧标记清掉
    try{const dm=await window.pywebview.api.load_setting('dshMode');if(dm==='1')window.pywebview.api.save_setting('dshMode','0')}catch(e){}const ws=await window.pywebview.api.load_setting('webSearchOn');webSearchOn=(ws==='1');setSearchState('auto');
    try{if(window.__dfyWork&&__dfyWork.loadFollow)await __dfyWork.loadFollow()}catch(e){}
    const mi=await window.pywebview.api.load_setting('mutterMin');const miEl=document.getElementById('mutterMin');if(miEl)miEl.value=mi||'20';
    const nn=await window.pywebview.api.load_setting('ai_name');const nnEl=document.getElementById('aiNameInput');if(nnEl)nnEl.value=nn||'';
    // 恢复上次选的模型。注意只在"这个 id 还在当前清单里"时才认——
    // 云端模式换过渠道后清单会变，认一个不在清单里的旧 id 会让下拉框空白。
    try{await syncInstalledModels()}catch(e){}   // 按 Ollama 实装清单校准下拉，新装的模型自动出现
    const md=await window.pywebview.api.load_setting('model');
    if(md&&!MODELS.some(m=>m.id===md)){MODELS.push({id:md,short:_shortOf(md),full:md+'（上次使用）',ctx:32768})}
    if(md&&MODELS.some(m=>m.id===md)){MODEL=md;refreshModelSel()}
    try{await initCtxLimit()}catch(e){}   // 恢复模型后按该模型重算上下文窗口
    try{const ds=await window.pywebview.api.deep_think_state();if(ds&&ds.ok){deepThink=!!ds.on;paintDeepThink()}}catch(e){}
    try{await probeModelCaps(MODEL);paintDeepThink()}catch(e){}
    // Git 自动更新：后台线程启动时已查过，这里只取结果提示，不额外发网络请求
    try{
      const ac=await window.pywebview.api.load_setting('autoCheck');
      if(ac!=='0'){
        await autoCheckUpdate();
        // 后台每 30 分钟 fetch 一次；前端每分钟读一次本地状态，不发网络请求
        setInterval(autoCheckUpdate,60000);
      }
    }catch(e){}
  }catch(e){setThemeMode('auto')}
  // 支持 file:///.../大肥鱼AI.html#cloud 打开就停在某个设置页（截图、排查用）
  try{
    const _h=(location.hash||'').replace('#','');
    if(_h&&document.getElementById('page-'+_h))switchTab(_h);
  }catch(e){}
}
__dfyKick();
// ===== 开屏风车已取消：直接进主页（2026-12-12）=====
// 原来这里是「开始探索」风车，点一下才进界面。保留空实现，
// 万一有缓存里的旧 onclick 或别处调用，也不会报错。
function openSplash(){}
// 连接状态要在 boot() 之后查：云端模式下 API 会被改成 11435 代理，
// 早一步查会打到 11434，把状态点显示成"本地通"，其实云端才是当前通道。
setTimeout(checkConn,600);
function showLightbox(src){document.getElementById('lightboxImg').src=src;document.getElementById('lightbox').style.display='flex'}
// ================= 新前端（TS 模块）用的稳定出口 =================
// legacy 里的 let 变量不是 window 属性，模块拿不到；这里统一开一个只读门面。
// 只允许"读状态 + 调动作"，模块不要直接改这些变量，避免两边状态打架。
window.__dfy = {
  get busy() { return busy; },
  get msgs() { return msgs; },
  set msgs(v) { msgs = v; },
  get chats() { return chats; },
  get currentId() { return currentId; },
  get model() { return MODEL; },
  get apiBase() { return API; },
  get ctxLimit() { return CTX_LIMIT; },
  get deepThink() { return deepThink; },
  get cloudEnabled() { return cloudEnabled; },
  send: function () { return send.apply(null, arguments); },
  render: function () { return render.apply(null, arguments); },
  saveCurrentChat: function () { return saveCurrentChat.apply(null, arguments); }
};

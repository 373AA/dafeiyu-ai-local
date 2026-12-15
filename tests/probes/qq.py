# -*- coding: utf-8 -*-
# 从 大肥鱼AI.py 迁出的验收探针（A 包，2026-12-15）。
# 本文件由 dfy_probes.load() exec 进主模块命名空间，因此可直接用主程序里的
# 业务函数、os、路径变量；改名或删函数前先确认没有探针在用。

# ===== QQ 对话页 / DSH 转接口搬家验收（DFY_HUBQQACTTEST=1）=====
# 状态行、插件行、市场卡片、注入上下文、语音下拉与提示，全部与老表达式逐字对拍。
_HQA_JS = r"""
(function(){
var out={checks:{},detail:{}},M=window.__dfyHubQQAct;
try{
  out.checks.facade=!!(M&&M.version==='0.1.0');

  var vlOld=function(r){var v=(r&&r.voices)||[];return v&&v.length?v:[
    ['zh-CN-XiaoyiNeural','晓伊（少女，默认）'],
    ['zh-CN-XiaoxiaoNeural','晓晓（温柔女声）'],
    ['zh-CN-YunxiNeural','云希（少年男声）']]};
  out.checks.voice_list=JSON.stringify(M.voiceList(null))===JSON.stringify(vlOld(null))
    &&JSON.stringify(M.voiceList({voices:[]}))===JSON.stringify(vlOld({voices:[]}))
    &&JSON.stringify(M.voiceList({voices:[['a','b']]}))===JSON.stringify(vlOld({voices:[['a','b']]}))
    &&JSON.stringify(M.voiceList({}))===JSON.stringify(vlOld({}));

  var voOld=function(v){return v.map(function(x){return '<option value="'+x[0]+'">'+x[1]+'</option>'}).join('')};
  out.checks.voice_options=M.voiceOptions(M.VOICE_FALLBACK)===voOld(M.VOICE_FALLBACK)
    &&M.voiceOptions([])==='';

  var vpOld=function(v){return (v==null||v==='')?25:parseInt(v,10)};
  var vpOk=true;
  [null,'',25,'25','0',0,'7.5',undefined].forEach(function(v){if(M.voiceProb(v)!==vpOld(v))vpOk=false});
  out.checks.voice_prob=vpOk;

  out.checks.path_msg=(M.pathMsg({ok:true})==='文件都在 ✓')
    &&(M.pathMsg({ok:false,missing:['a','b']})==='缺：a、b')
    &&(M.pathMsg({ok:false})==='缺：')
    &&(M.pathMsg(null)==='缺：');

  var bsOld=function(s){return (s.running?'🟢 运行中':'⚪ 未启动')+(s.loaded?(' · 工具 '+(s.tools||0)+' 个'):'')+((s.exists===false)?' · 找不到文件':'')};
  var bsOk=true,bd=[];
  [{running:true,loaded:true,tools:5},{running:false,loaded:false},{running:true,exists:false},{},null].forEach(function(s){
    var a=M.buddyStatHtml(s||{}),b=bsOld(s||{});
    if(a!==b)bsOk=false;bd.push(a);
  });
  out.checks.buddy_stat=bsOk;out.detail.buddy=bd;

  var btOld=function(r){var ts=r.tools||[];return ts.length?ts.map(function(t){return '· '+t.name+(t.description?('  — '+t.description.slice(0,70)):'')}).join('\n'):'（没加载到工具）'};
  var btOk=true;
  [{tools:[]},{},{tools:[{name:'a',description:'0123456789'}]},{tools:[{name:'b'}]},{tools:[{name:'c',description:null}]}].forEach(function(r){
    if(M.buddyToolsText(r)!==btOld(r))btOk=false;
  });
  out.checks.buddy_tools=btOk;
  out.detail.tools_70=(function(){
    var d='';for(var i=0;i<100;i++)d+='x';
    var s=M.buddyToolsText({tools:[{name:'t',description:d}]});
    return s.length;
  })();

  out.checks.buddy_fail=(M.buddyLaunchFail({error:'x'})==='启动失败：x')&&(M.buddyLaunchFail({})==='启动失败：');

  var dsOld=function(st){return (st.online?'✅ 在线':'⚪ 离线')+(st.online?(' · 注入 '+(st.context_len||0)+' 字 · 工具 '+(st.tools||0)+' 个'):'')+(st.enabled?'':'（设置里已关闭）')};
  var dsOk=true,dd=[];
  [{online:true,context_len:1200,tools:9,enabled:true},{online:false,enabled:false},{online:true,enabled:false},{},null].forEach(function(st){
    var a=M.dshStatHtml(st||{}),b=dsOld(st||{});
    if(a!==b)dsOk=false;dd.push(a);
  });
  out.checks.dsh_stat=dsOk;out.detail.dsh=dd;

  var drOld=function(p){
    var ok=p.loaded?'<span style="color:#2e9e5b">已加载</span>':'<span style="opacity:.6">未加载</span>';
    return '<label class="pg-chk" style="display:block;margin:6px 0">'
      +'<input type="checkbox" '+(p.enabled?'checked':'')+' onchange="hubDshToggle(\''+p.name+'\',this.checked)"> '
      +'<b>'+p.name+'</b> <span class="pg-note">v'+(p.version||'?')+' · '+ok+'</span>'
      +'<div class="pg-note" style="margin-left:22px">'+((p.description||'').slice(0,110))+'</div></label>';
  };
  var drOk=true;
  [{name:'p1',loaded:true,enabled:true,version:'1.0.0',description:'d'},{name:'p2',loaded:false,enabled:false},{name:"o'k",loaded:true},{}].forEach(function(p){
    if(M.dshPluginRow(p)!==drOld(p))drOk=false;
  });
  out.checks.dsh_plugin_row=drOk;
  out.checks.dsh_plugins_html=(M.dshPluginsHtml([])==='')
    &&(M.dshPluginsHtml([{name:'a'},{name:'b'}])===drOld({name:'a'})+drOld({name:'b'}));

  out.checks.dsh_toggle_cf=(M.dshToggleConfirm('x',true)==='已启用 x，需要重启宿主才生效。现在重启？')
    &&(M.dshToggleConfirm('y',false)==='已停用 y，需要重启宿主才生效。现在重启？');
  out.checks.dsh_restart_fail=(M.dshRestartFail({error:'e'})==='重启失败：e')&&(M.dshRestartFail(null)==='重启失败：');

  var dmOld=function(items){return items.map(function(p){
    return '<div style="display:flex;gap:8px;align-items:flex-start;padding:6px 0;border-bottom:1px solid rgba(128,128,128,.15)">'
    +'<div style="flex:1"><b>'+p.name+'</b> '
    +'<span class="pg-note">['+(p.source||'npm')+']</span>'
    +(p.version?' <span class="pg-note">v'+p.version+'</span>':'')
    +(p.stars?' <span class="pg-note">★'+p.stars+'</span>':'')
    +'<div class="pg-note">'+((p.description||'').slice(0,120))+'</div></div>'
    +(p.installed?'<span class="pg-note" style="white-space:nowrap">已装</span>'
      :'<button class="opt" onclick="hubDshInstall(\''+(p.install||p.name).replace(/'/g,'')+'\')">安装</button>')
    +'</div>'}).join('')};
  var dmCases=[
    [],
    [{name:'a'}],
    [{name:'b',source:'git',version:'2.0',stars:33,description:'desc',installed:true}],
    [{name:"c'q",install:"x'y",description:'d'}],
    [{}]
  ];
  var dmOk=true,dmd=[];
  dmCases.forEach(function(c,i){
    var a,b,ea=false,eb=false;
    try{a=M.dshMarketHtml(c)}catch(e){a=String(e&&e.message);ea=true}
    try{b=dmOld(c)}catch(e){b=String(e&&e.message);eb=true}
    if(a!==b)dmOk=false;
    dmd.push((ea===eb)+':'+(a===b));
  });
  out.checks.dsh_market=dmOk;out.detail.market=dmd;

  out.checks.dsh_install_cf=(M.dshInstallConfirm('z')==='安装 z 到 DSH profile？装完需要重启宿主。');
  out.checks.dsh_install_tip=(M.dshInstallTipHtml('z')==='<div id="qqDshInstalling" class="pg-note">正在安装 z…（可能要 1~2 分钟）</div>');
  out.checks.dsh_install_fail=(M.dshInstallFailText({error:'bad'})==='安装失败：\nbad')
    &&(M.dshInstallFailText({})==='安装失败：\n');

  var dcOld=function(r){
    var rows=(r.parts||[]).map(function(p){return '【'+p.name+' / '+p.kind+'】\n'+p.text}).join('\n\n');
    return (r.mood?('心情：'+r.mood+'\n\n'):'')+(rows||'（当前没有注入内容）');
  };
  var dcOk=true,dcd=[];
  [{parts:[]},{mood:'开心'},{parts:[{name:'a',kind:'k',text:'t'}],mood:'累'},{parts:[{name:'b',kind:'k2',text:'t2'}]},{}].forEach(function(r){
    var a=M.dshCtxText(r),b=dcOld(r);
    if(a!==b)dcOk=false;dcd.push(a===b);
  });
  out.checks.dsh_ctx=dcOk;out.detail.ctx=dcd;

  out.checks.voice_try=(M.voiceTryMsg({ok:true,kb:'12'},'晓伊')==='已发到你 QQ（12KB，音色 晓伊）')
    &&(M.voiceTryMsg({ok:false,error:'x'},'v')==='发不出去：x')
    &&(M.voiceTryMsg(null,'v')==='发不出去：未知');

  out.checks.save_path=(M.savePathMsg({ok:true})==='已保存 ✓')&&(M.savePathMsg({})==='保存失败');

  var mbOld=function(s){
    var bits=[];
    if(s.total)bits.push(s.total+' 个插件');
    if(s.pid)bits.push('窗口开着');
    if(s.fetching)bits.push('联网中');
    else if(s.age!=null)bits.push(s.age<90?'刚更新':Math.round(s.age/60)+' 分钟前');
    if(s.error)bits.push('⚠ '+String(s.error).slice(0,40));
    return bits.join(' · ')||'与 DSH 同源 · 联网';
  };
  var mbOk=true,mbd=[];
  [{},{total:0,pid:0},{total:12,pid:88,fetching:true},{total:3,age:30},{age:600},{age:null,error:'x'},{error:'很长很长很长很长很长很长很长很长很长很长很长很长'}].forEach(function(s){
    var a=M.marketBits(s),b=mbOld(s);
    if(a!==b)mbOk=false;mbd.push(a);
  });
  out.checks.market_bits=mbOk;out.detail.mbits=mbd;

  var moOld=function(r){
    if(r&&r.embedded)return {kind:'embedded',text:'已在应用内打开插件市场'};
    if(r&&r.ok)return r.already?{kind:'already',text:'窗口已开着（已切到前面）'}:{kind:'opened',text:'窗口已打开'};
    return {kind:'fail',text:'打开失败：'+((r&&r.error)||'')};
  };
  var moOk=true;
  [{embedded:true},{ok:true,already:true},{ok:true},{ok:false,error:'x'},{},null].forEach(function(r){
    if(JSON.stringify(M.marketOpenMsg(r))!==JSON.stringify(moOld(r)))moOk=false;
  });
  out.checks.market_open=moOk;

  out.checks.hooked=(String(hubQQLoadCfg).indexOf('__dfyHubQQAct')>0)
    &&(String(_qqFillVoices).indexOf('__dfyHubQQAct')>0)
    &&(String(hubBuddyLoad).indexOf('__dfyHubQQAct')>0)
    &&(String(hubBuddyLaunch).indexOf('__dfyHubQQAct')>0)
    &&(String(hubBuddyTools).indexOf('__dfyHubQQAct')>0)
    &&(String(hubDshLoad).indexOf('__dfyHubQQAct')>0)
    &&(String(hubDshStart).indexOf('__dfyHubQQAct')>0)
    &&(String(hubDshRestart).indexOf('__dfyHubQQAct')>0)
    &&(String(hubDshToggle).indexOf('__dfyHubQQAct')>0)
    &&(String(hubDshSearch).indexOf('__dfyHubQQAct')>0)
    &&(String(hubDshInstall).indexOf('__dfyHubQQAct')>0)
    &&(String(hubDshCtx).indexOf('__dfyHubQQAct')>0)
    &&(String(hubQQVoiceTry).indexOf('__dfyHubQQAct')>0)
    &&(String(hubQQSavePath).indexOf('__dfyHubQQAct')>0)
    &&(String(hubMarketOpen).indexOf('__dfyHubQQAct')>0)
    &&(String(hubMarketStatus).indexOf('__dfyHubQQAct')>0);
  out.checks.stats_used=(M.stats.rows>0&&M.stats.msgs>0);
}catch(e){out.err=String((e&&e.stack)||e)}
var bad=Object.keys(out.checks).filter(function(k){return !out.checks[k]});
out.fail=bad;out.pass=Object.keys(out.checks).length-bad.length;
return JSON.stringify(out);
})()
"""


def _run_hubqqacttest():
    import traceback as _tb52
    out = os.path.join(cache_dir, "_hubqqacttest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_HQA_JS)
        except Exception:
            res["error"] = _tb52.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== QQ 一键启动 / 扫码状态机搬家验收（DFY_QQLAUNCHTEST=1）=====
_QL_JS = r"""
(function(){
var out={checks:{},detail:{}},M=window.__dfyQQLaunch;
var ok=[];
function eq(name,a,b){out.checks[name]=(a===b);if(a!==b)ok.push(name)}
try{
  out.checks.facade=!!(M&&M.version==='0.1.0');

  // ---------- stepsHtml ----------
  var ST=['关闭旧 QQ','注入 NapCat','等待 OneBot','启动桥接'];
  function shOld(st){
    var cur=st.step||'';var idx=-1;
    for(var i=0;i<ST.length;i++)if(cur===ST[i]){idx=i;break}
    var done=st.step==='完成';
    var failed=!!st.error||st.step==='未登录';
    var h='';
    ST.forEach(function(name,i){
      var icon='○',col='var(--text2)';
      if(done){icon='✓';col='#5fbf7f'}
      else if(failed&&i===idx){icon='!';col='#e08080'}
      else if(i<idx){icon='✓';col='#5fbf7f'}
      else if(i===idx){icon='⏳';col='var(--accent)'}
      h+='<div style="display:flex;gap:8px;align-items:center;font-size:12px;color:'+col+';padding:2px 0">'
        +'<span style="width:14px;text-align:center">'+icon+'</span><span>'+name+'</span></div>';
    });
    return h;
  }
  var stepCases=[
    {}, {step:''}, {step:'关闭旧 QQ'}, {step:'注入 NapCat'}, {step:'等待 OneBot'},
    {step:'启动桥接'}, {step:'完成'}, {step:'未登录'}, {step:'等待 OneBot',error:'boom'},
    {step:'不认识的步骤'}, {step:'完成',error:'x'}, {step:'未登录',error:'y'}
  ];
  var shOk=true,shd=[];
  stepCases.forEach(function(s){var a=M.stepsHtml(s),b=shOld(s);if(a!==b)shOk=false;shd.push(a===b)});
  out.checks.steps_html=shOk;out.detail.steps=shd;
  out.detail.steps_len=M.stepsHtml({step:'注入 NapCat'}).length;

  var ssOk=true;
  [{running:true},{finished:true},{logged_in:true},{running:false,finished:false,logged_in:false},{}].forEach(function(s){
    var a=M.stepsShown(s),b=(s.running||s.finished||s.logged_in)?shOld(s):'';
    if(a!==b)ssOk=false;
  });
  out.checks.steps_shown=ssOk;

  // ---------- tickMsg ----------
  function tkOld(st){
    var t=st.msg||'';
    if(st.running)t+='（已 '+(st.elapsed||0)+' 秒）';
    return {text:t||'未启动。点上面按钮开始。',bad:!!(st.error||st.account_wrong)};
  }
  var tkOk=true,tkd=[];
  [{},{msg:'准备'},{running:true},{running:true,elapsed:37},{error:'x'},{account_wrong:1},{msg:'',running:true,elapsed:0}].forEach(function(s){
    var a=M.tickMsg(s),b=tkOld(s);
    if(a.text!==b.text||a.bad!==b.bad)tkOk=false;tkd.push(a.text+'|'+a.bad);
  });
  out.checks.tick_msg=tkOk;out.detail.tick=tkd;

  // ---------- goState ----------
  function goOld(st){return {disabled:!!st.running,text:st.running?'启动中…':(st.logged_in?'🔁 重新登录机器人':'🚀 启动 QQ 并登录')}}
  var goOk=true;
  [{},{running:true},{logged_in:true},{running:true,logged_in:true},{}].forEach(function(s){
    var a=M.goState(s),b=goOld(s);if(a.disabled!==b.disabled||a.text!==b.text)goOk=false;
  });
  out.checks.go_state=goOk;
  out.checks.busy_idle=(M.BUSY.disabled===true&&M.BUSY.text==='启动中…')&&(M.IDLE.disabled===false&&M.IDLE.text==='🚀 启动 QQ 并登录')&&(M.PREP==='正在准备…');

  // ---------- logHtml ----------
  function lgOld(st,esc){
    var lg=(st.log||[]).slice(-8);
    return lg.map(function(x){
      return '<div style="'+(x.lv==='err'?'color:#e08080':(x.lv==='warn'?'color:#e0b060':''))+'">'+esc(x.t)+' '+esc(x.m)+'</div>';
    }).join('');
  }
  var lgCases=[
    {}, {log:[]},
    {log:[{lv:'info',t:'[1]',m:'ok'}]},
    {log:[{lv:'err',t:'[2]',m:'<坏>'}]},
    {log:[{lv:'warn',t:'[3]',m:'a&b'}]},
    {log:Array.from({length:12},function(_,i){return {lv:i%3===0?'err':'info',t:'['+i+']',m:'m'+i}})},
    {log:[{t:'x'}]}
  ];
  var lgOk=true,lgd=[];
  lgCases.forEach(function(s){var a=M.logHtml(s,pgEsc),b=lgOld(s,pgEsc);if(a!==b)lgOk=false;lgd.push(a===b)});
  out.checks.log_html=lgOk;out.detail.log=lgd;
  out.detail.log_tail=M.logHtml(lgCases[5],pgEsc).indexOf('[4]')>0;

  // ---------- shotPlan ----------
  function spOld(st){
    var botKnown=!!(st.bot_pids&&st.bot_pids.length)||!!st.need_qr;
    var scan=botKnown&&!st.logged_in;
    return {scan:!!scan,stop:!scan&&!!st.logged_in};
  }
  var spOk=true;
  [{},{bot_pids:[1]},{bot_pids:[1],logged_in:true},{need_qr:true},{need_qr:true,logged_in:true},{bot_pids:[]},{logged_in:true}].forEach(function(s){
    var a=M.shotPlan(s),b=spOld(s);if(a.scan!==b.scan||a.stop!==b.stop)spOk=false;
  });
  out.checks.shot_plan=spOk;

  // ---------- statusLine / statusHtml / voiceStat ----------
  function lineOld(st){
    var login=st.login||{};
    var line=[];
    line.push(st.qq_running?'<span style="color:#5fbf7f">✅ QQ 客户端在跑</span>':'<span style="color:#e08080">⭕ QQ 客户端没开</span>');
    line.push(st.onebot_api?'<span style="color:#5fbf7f">✅ OneBot 已连通</span>':'<span style="color:#e08080">⭕ OneBot 未连通</span>');
    line.push(login.user_id?'<span style="color:#5fbf7f">✅ 已登录 '+(login.nickname||'')+'('+login.user_id+')</span>':'<span style="color:#e08080">⭕ 未登录</span>');
    line.push(st.online?'<span style="color:#5fbf7f">✅ 桥接在跑</span>':'<span style="color:#e08080">⭕ 桥接没起</span>');
    return line.join(' · ');
  }
  function subOld(st){
    return '<br><span style="opacity:.75">表情包 '+(st.sticker_count||0)+' 张 · 待处理 '+(st.pending||0)+(st.embedded?' · 内嵌运行':'')
      +(st.qq_count>1?' · 机器上一共 '+(st.qq_count)+' 个 QQ 进程（其中 1 个是机器人）':'')
      +' · '+(st.voice_enabled?'🔊 语音 '+(st.voice_name||'').replace('zh-CN-','').replace('Neural','')+'（已说 '+(st.voice_said||0)+' 句）':'🔇 语音关')+'</span>';
  }
  var stCases=[
    {},
    {qq_running:true,onebot_api:true,online:true,login:{user_id:1001,nickname:'鱼'}},
    {qq_running:false,onebot_api:false,online:false,login:{}},
    {sticker_count:0,pending:0},
    {sticker_count:12,pending:3,embedded:true},
    {qq_count:3},
    {qq_count:1},
    {voice_enabled:true,voice_name:'zh-CN-XiaoyiNeural',voice_said:5},
    {voice_enabled:false},
    {voice_enabled:true}
  ];
  var slOk=true,sh2Ok=true,vsOk=true;
  stCases.forEach(function(s){
    if(M.statusLine(s)!==lineOld(s))slOk=false;
    if(M.statusHtml(s)!==(lineOld(s)+subOld(s)))sh2Ok=false;
    var a=M.voiceStat(s),b=s.voice_enabled?('已说 '+(s.voice_said||0)+' 句'):'未开启';
    if(a!==b)vsOk=false;
  });
  out.checks.status_line=slOk;out.checks.status_html=sh2Ok;out.checks.voice_stat=vsOk;
  out.detail.status=M.statusHtml(stCases[5]);

  // ---------- noPostPlan ----------
  var NOW=1765900000000;  // 固定毫秒，避免两次调用跨毫秒
  function nppOld(st,nowMs,cur){
    var upSec=(typeof st.running_since==='number'&&st.running_since>0)?(Math.floor(nowMs/1000)-st.running_since):-1;
    var graceOk=(upSec<0)||(upSec>=60);
    var noPost=(typeof st.post_count==='number')&&st.post_count===0&&st.onebot_api&&graceOk&&st.online;
    var next=noPost?(cur+1):0;
    var msg='机器人已登录、OneBot 也通，但本次桥接启动后（已跑 '+Math.floor((upSec<0?0:upSec)/60)+' 分钟）一直没收到 NapCat 的事件上报。'
      +'先直接在 QQ 里发一条消息试试：能收到并回复就是这个自检在误报（桥接重启后计数会归零，属正常）。'
      +'真收不到再点「修复上报配置」→「重启 QQ 并登录」。';
    return {upSec:upSec,next:next,show:next>=3,msg:msg};
  }
  var sec=Math.floor(NOW/1000);
  var npCases=[
    [{post_count:0,onebot_api:true,online:true,running_since:sec-30},0],
    [{post_count:0,onebot_api:true,online:true,running_since:sec-59},2],
    [{post_count:0,onebot_api:true,online:true,running_since:sec-60},2],
    [{post_count:0,onebot_api:true,online:true,running_since:sec-600},2],
    [{post_count:0,onebot_api:true,online:true},0],
    [{post_count:0,onebot_api:true,online:true},2],
    [{post_count:5,onebot_api:true,online:true,running_since:sec-600},2],
    [{post_count:'0',onebot_api:true,online:true,running_since:sec-600},1],
    [{post_count:0,onebot_api:false,online:true,running_since:sec-600},1],
    [{post_count:0,onebot_api:true,online:false,running_since:sec-600},1],
    [{post_count:0,onebot_api:true,online:true,running_since:0},0],
    [{post_count:0,onebot_api:true,online:true,running_since:'100'},0],
    [{post_count:0,onebot_api:true,online:true,running_since:sec-3600},0]
  ];
  var npOk=true,npd=[];
  npCases.forEach(function(c){
    var a=M.noPostPlan(c[0],NOW,c[1]),b=nppOld(c[0],NOW,c[1]);
    if(a.upSec!==b.upSec||a.next!==b.next||a.show!==b.show||a.msg!==b.msg)npOk=false;
    npd.push(a.upSec+'/'+a.next+'/'+a.show);
  });
  out.checks.nopost= npOk;out.detail.nopost=npd;
  out.detail.nopost_min=M.noPostPlan({post_count:0,onebot_api:true,online:true,running_since:sec-600},NOW,2).msg.indexOf('已跑 10 分钟')>0;

  // ---------- whoPlan ----------
  function whoOld(login){
    var l=login||{};var u=String(l.user_id||'');
    return {show:!!l.user_id,uin:u,
      avatar:'https://q1.qlogo.cn/g?b=sdk&nk='+encodeURIComponent(u)+'&s=100',
      who:(l.nickname||'（无昵称）')+'（'+u+'）',sub:'这是真正在跑机器人的那个号'};
  }
  var whOk=true;
  [null,{},{user_id:0},{user_id:1001},{user_id:1001,nickname:'鱼'},{user_id:'a b'}].forEach(function(l){
    var a=M.whoPlan(l),b=whoOld(l);
    if(JSON.stringify(a)!==JSON.stringify(b))whOk=false;
  });
  out.checks.who_plan=whOk;

  // ---------- msgsPlan ----------
  function msOld(st){
    var list=(st.recent||[]).slice(-30);
    if(!list.length)return {empty:true,sig:'',html:'<div class="pg-note">还没有消息，给机器人发一句试试。</div>'};
    var sig=list.map(function(m){return m.t+m.dir+m.text}).join('|');
    var esc=function(s){return String(s||'').replace(/[&<>]/g,function(c){return({'&':'&amp;','<':'&lt;','>':'&gt;'}[c])})};
    var html=list.map(function(m){
      return '<div style="padding:5px 0;border-bottom:1px solid var(--border)"><span style="color:var(--text2);font-size:11px">'+esc(m.t)+' '+(m.dir==='out'?'↗':'↙')+' '+esc(m.who)+'</span><div>'+esc(m.text)+(m.sticker?' <b>🖼'+esc(m.sticker)+'</b>':'')+'</div></div>';
    }).join('');
    return {empty:false,sig:sig,html:html};
  }
  var thirty=[];for(var i=0;i<35;i++)thirty.push({t:'10:0'+i,dir:i%2?'out':'in',who:'u'+i,text:'m'+i});
  var msCases=[
    {},{recent:[]},
    {recent:[{t:'10:00',dir:'in',who:'鱼',text:'你好'}]},
    {recent:[{t:'10:00',dir:'out',who:'我',text:'<b>&'}]},
    {recent:[{t:'10:00',dir:'in',who:'鱼',text:'嗨',sticker:'cat.png'}]},
    {recent:[{t:'10:00',dir:'weird',who:'',text:null}]},
    {recent:thirty},
    {recent:[{t:1,dir:2,text:3}]}
  ];
  var msOk=true,msd=[];
  msCases.forEach(function(s){
    var a=M.msgsPlan(s),b=msOld(s);
    if(a.empty!==b.empty||a.sig!==b.sig||a.html!==b.html)msOk=false;
    msd.push(a.empty?'E':(a.sig.length));
  });
  out.checks.msgs_plan=msOk;out.detail.msgs=msd;
  out.detail.msgs_slice30=(M.msgsPlan({recent:thirty}).html.indexOf('>m5<')>0)&&(M.msgsPlan({recent:thirty}).html.indexOf('>m4<')<0);
  out.detail.msgs_sig=M.msgsPlan({recent:[{t:1,dir:2,text:3}]}).sig;

  // ---------- scanPlan ----------
  function scOld(r,doReveal){
    var logged=!!(r&&r.ok&&r.logged_in);
    var hasQr=!!(r&&r.qr);
    return {reveal:doReveal,stop:logged,boxShow:!logged,hasQr:hasQr,
      title:hasQr?'手机 QQ 扫码登录机器人':'需要登录机器人 QQ',
      note:hasQr?((r.note||'')+(r.running?'（正在拉起）':'')):(r&&r.running?'正在拉起 QQ…':''),
      emptyText:((r&&(r.note||r.error))||'机器人 QQ 的登录窗还没出来')
        +'　如果一直不出来，点「🚀 拉起 QQ 并登录」，还不行就用「重启 QQ 并登录（关全部）」',
      autoLaunch:!!(doReveal&&r&&r.ok&&r.need_start&&!r.qq_running)};
  }
  var scCases=[
    [null,false],[{},false],
    [{ok:true,qr:'data:img'},false],
    [{ok:true,qr:'data:img',note:'已就绪',running:true},true],
    [{ok:true,qr:'data:img'},true],
    [{ok:false,error:'x'},false],
    [{ok:true,note:'wait'},false],
    [{ok:true,need_start:true},true],
    [{ok:true,need_start:true,qq_running:true},true],
    [{ok:true,logged_in:true},true],
    [{ok:true,running:true},false]
  ];
  var scOk=true,scd=[];
  scCases.forEach(function(c){
    var a=M.scanPlan(c[0],c[1]),b=scOld(c[0],c[1]);
    if(JSON.stringify(a)!==JSON.stringify(b))scOk=false;
    scd.push(a.stop?'S':(a.hasQr?'Q':'E'));
  });
  out.checks.scan_plan=scOk;out.detail.scan=scd;
  out.detail.scan_empty=M.scanPlan(null,false).emptyText.length;

  // ---------- 文案 ----------
  out.checks.launch_fail=(M.launchFail({error:'e'})==='启动失败：e')&&(M.launchFail({})==='启动失败：未知')&&(M.launchFail(null)==='启动失败：未知');
  out.checks.launch_err=(M.launchErr('boom')==='启动失败：boom')&&(M.launchErr(undefined)==='启动失败：undefined');
  out.checks.need_confirm=(M.needConfirm(3).indexOf('约 3 个窗口')>0)&&(M.needConfirm(3).indexOf('继续？')>0)
    &&(M.needConfirm(3)===('机器人要独占 QQ 客户端才能注入 NapCat。\n\n现在开着 QQ（约 3 个窗口），会被一起关掉——你自己的号也会下线，登录好之后可以再开回来。\n\n继续？'));
  out.checks.consts=(M.CANCEL==='已取消。你自己的 QQ 没动。')
    &&(M.FORCE_ASK==='会关掉现在开着的所有 QQ（包括你自己在用的号），然后重新注入机器人。\n\n登录好之后你可以再把 QQ 开回来。确定？')
    &&(M.KILL_ASK==='关掉机器人那个 QQ？你自己登着的 QQ 不会被关。')
    &&(M.BRING_FAIL==='没找到 QQ 窗口，先点「启动 QQ 并登录」')
    &&(M.SCAN_BRING_FAIL==='机器人 QQ 登录窗还没出来，先点「拉起 QQ 并登录」');
  out.checks.fix_report=(M.fixReportMsg({ok:true,hint:'好了'})==='好了')&&(M.fixReportMsg({ok:true})==='已检查完毕')
    &&(M.fixReportMsg({ok:false,error:'x'})==='修复失败：x')&&(M.fixReportMsg(null)==='修复失败：未知');
  out.checks.send_fail=(M.sendFail({error:'x'})==='发送失败：x')&&(M.sendFail({})==='发送失败：未启动')&&(M.sendFail(null)==='发送失败：未启动');

  // ---------- 薄壳接入 ----------
  out.checks.hooked=(String(_qqStepsHtml).indexOf('__dfyQQLaunch')>0)
    &&(String(hubQQLaunch).indexOf('__dfyQQLaunch')>0)
    &&(String(hubQQForce).indexOf('__dfyQQLaunch')>0)
    &&(String(hubQQKill).indexOf('__dfyQQLaunch')>0)
    &&(String(hubQQBring).indexOf('__dfyQQLaunch')>0)
    &&(String(hubQQScanBring).indexOf('__dfyQQLaunch')>0)
    &&(String(hubQQScan).indexOf('__dfyQQLaunch')>0)
    &&(String(hubQQTick).indexOf('__dfyQQLaunch')>0)
    &&(String(hubQQRefresh).indexOf('__dfyQQLaunch')>0)
    &&(String(hubQQFixReport).indexOf('__dfyQQLaunch')>0)
    &&(String(hubQQSend).indexOf('__dfyQQLaunch')>0);
  out.checks.stats_used=(M.stats.steps>0&&M.stats.plans>0&&M.stats.msgs>0);
}catch(e){out.err=String((e&&e.stack)||e)}
var bad=Object.keys(out.checks).filter(function(k){return !out.checks[k]});
out.fail=bad;out.pass=Object.keys(out.checks).length-bad.length;
out.note=ok;
return JSON.stringify(out);
})()
"""


def _run_qqlaunchtest():
    import traceback as _tb53
    out = os.path.join(cache_dir, "_qqlaunchtest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_QL_JS)
        except Exception:
            res["error"] = _tb53.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== 主界面 QQ 检测框搬家验收（DFY_QQPANELTEST=1）=====
_QP_JS = r"""
(function(){
var out={checks:{},detail:{}},M=window.__dfyQQPanel;
try{
  out.checks.facade=!!(M&&M.version==='0.1.0');

  // ---------- wantOn ----------
  function wo(force,isOn){return force===undefined?!isOn:!!force}
  var woOk=true;
  [[undefined,true],[undefined,false],[true,false],[false,true],[0,true],[1,false],['',true]].forEach(function(c){
    if(M.wantOn(c[0],c[1])!==wo(c[0],c[1]))woOk=false;
  });
  out.checks.want_on=woOk;

  out.checks.dot=(M.DOT_OFF==='qq-dot')&&(M.dotClass(true)==='qq-dot on')&&(M.dotClass(false)==='qq-dot')&&(M.dotClass(1)==='qq-dot on');
  out.checks.start_btn=(M.startBtnText(true)==='桥接已启动')&&(M.startBtnText(false)==='启动服务')&&(M.startBtnText(0)==='启动服务');

  // ---------- loginBtn ----------
  function lbOld(ls,logged){return {disabled:!!(ls&&ls.running),text:(ls&&ls.running)?'登录中…':(logged?'🔁 重新登录':'🚀 一键登录 QQ')}}
  var lbOk=true,lbD=[];
  [[null,false],[{},true],[{},false],[{running:true},false],[{running:true},true],[{running:false},true],[{error:'x'},false]].forEach(function(c){
    var a=M.loginBtn(c[0],c[1]),b=lbOld(c[0],c[1]);
    if(a.disabled!==b.disabled||a.text!==b.text)lbOk=false;lbD.push(a.text);
  });
  out.checks.login_btn=lbOk;out.detail.loginbtn=lbD;

  // ---------- modeText ----------
  function mdOld(st){return (st.brain_mode==='desktop'?'🧠 桌面大脑':(st.brain_mode||'独立大脑'))+(st.embedded?' · 内嵌':'')}
  var mdOk=true,mdD=[];
  [{},{brain_mode:'desktop'},{brain_mode:'独立'},{brain_mode:''},{embedded:true},{brain_mode:'desktop',embedded:true},{brain_mode:0}].forEach(function(s){
    var a=M.modeText(s);if(a!==mdOld(s))mdOk=false;mdD.push(a);
  });
  out.checks.mode_text=mdOk;out.detail.mode=mdD;

  out.checks.status_fail=(M.statusFail({error:'e'})==='状态读取失败：e')&&(M.statusFail({})==='状态读取失败：接口不可用')&&(M.statusFail(null)==='状态读取失败：接口不可用');

  // ---------- statusPlan ----------
  function spOld(st,ls){
    var login=st.login||{},logged=!!login.user_id,on=!!st.online;
    if(ls&&(ls.running||ls.error)){
      var pre=ls.error?'❌ ':(logged?'✅ ':'⏳ ');
      return {text:pre+(ls.msg||ls.step||'处理中…')+(ls.running?'（'+(ls.elapsed||0)+' 秒）':''),color:ls.error?'#e08080':''};
    }
    var bits=[];
    bits.push(st.qq_running?('QQ 进程 '+(st.qq_count||1)+' 个'):'QQ 客户端没开');
    bits.push(st.bot_alive?'机器人实例在':'机器人实例没起');
    bits.push(st.onebot_api?'OneBot 通':'OneBot 未通');
    bits.push(logged?('已登录 '+(login.nickname||login.user_id)):'未登录');
    var text=(on&&logged?'✅ ':'⚠ ')+bits.join(' · ')
      +' · 表情包 '+(st.sticker_count||0)+' 张'
      +(st.post_count===0&&st.onebot_api?' · <span style="color:#e0b060">⚠ 收消息通道没通（点插件中心→QQ 对话→修复上报）</span>':'')
      +(st.need_relogin?' · <span style="color:#e05050">⚠ OneBot 断了，需要重登 QQ（会自动重试）</span>':'')
      +(st.slow_model?' · <span style="color:#e0b060">主模型超时，暂用兜底小模型</span>':'')
      +(on&&logged?'':'　→ 点「🚀 一键登录 QQ」自动搞定');
    return {text:text,color:''};
  }
  var spCases=[
    [{}, null],
    [{online:true,login:{user_id:1,nickname:'鱼'}}, null],
    [{online:true,login:{user_id:1}}, {running:true,elapsed:12,step:'注入 NapCat'}],
    [{}, {running:true,msg:'正在准备'}],
    [{}, {error:'炸了',step:'x'}],
    [{online:true,login:{user_id:1}}, {error:'y',running:true}],
    [{qq_running:true,qq_count:3,bot_alive:true,onebot_api:true,login:{user_id:9}}, null],
    [{post_count:0,onebot_api:true}, null],
    [{post_count:'0',onebot_api:true}, null],
    [{need_relogin:true}, null],
    [{slow_model:true}, null],
    [{sticker_count:7,online:true,login:{user_id:1}}, null],
    [{login:{user_id:0}}, null]
  ];
  var spOk=true,spD=[];
  spCases.forEach(function(c){
    var a=M.statusPlan(c[0],c[1]),b=spOld(c[0],c[1]);
    if(a.text!==b.text||a.color!==b.color)spOk=false;spD.push(a.color||'-');
  });
  out.checks.status_plan=spOk;out.detail.status_colors=spD;
  out.detail.status_sample=M.statusPlan({online:true,login:{user_id:1,nickname:'鱼'},qq_running:true,qq_count:2,bot_alive:true,onebot_api:true,sticker_count:5},null).text;
  out.detail.status_warn=M.statusPlan({post_count:0,onebot_api:true,need_relogin:true,slow_model:true},null).text.length;

  // ---------- qrNeed ----------
  function qrOld(st,ls,logged){return !logged&&(!!st.bot_alive||!!(ls&&ls.need_qr))}
  var qrOk=true,qrD=[];
  [[{},null,false],[{},null,true],[{bot_alive:true},null,false],[{}, {need_qr:true},false],[{bot_alive:true},null,true],[{}, {need_qr:false},false]].forEach(function(c){
    var a=M.qrNeed(c[0],c[1],c[2]);if(a!==qrOld(c[0],c[1],c[2]))qrOk=false;qrD.push(a);
  });
  out.checks.qr_need=qrOk;out.detail.qr=qrD;

  // ---------- cfgFill ----------
  var cfOk=true,cfD=[];
  [['1','1','desktop'],['0','0','x'],[null,null,null],[1,0,''],[true,false,undefined],['',undefined,'desktop'],['1','',null]].forEach(function(c){
    var a=M.cfgFill(c[0],c[1],c[2]);
    var b={auto:String(c[0])==='1',emo:String(c[1])!=='0',brain:c[2]||'desktop'};
    if(a.auto!==b.auto||a.emo!==b.emo||a.brain!==b.brain)cfOk=false;
    cfD.push(a.auto+'/'+a.emo+'/'+a.brain);
  });
  out.checks.cfg_fill=cfOk;out.detail.cfg=cfD;

  // ---------- msgsPlan ----------
  function mpOld(st){
    var list=(st.recent||[]).slice(-40);
    var sig=list.map(function(m){return m.t+m.dir+m.text}).join('|');
    if(!list.length)return {empty:true,sig:sig,html:'<div class="qq-empty">还没有消息。启动服务后，QQ 里发消息就会显示在这里。</div>'};
    var esc=function(s){return String(s||'').replace(/[&<>]/g,function(c){return({'&':'&amp;','<':'&lt;','>':'&gt;'}[c])})};
    var html=list.map(function(m){
      var cls=m.dir==='out'?'out':'in';
      return '<div class="qq-msg '+cls+'"><span class="who">'+esc(m.t)+(m.who?' · '+esc(m.who):'')+'</span>'
        +esc(m.text)+(m.sticker?'<div class="stk">🖼 '+esc(m.sticker)+'</div>':'')+'</div>';
    }).join('');
    return {empty:false,sig:sig,html:html};
  }
  var forty=[];for(var i=0;i<45;i++)forty.push({t:'t'+i,dir:i%2?'out':'in',who:'u'+i,text:'x'+i});
  var mpCases=[
    {},{recent:[]},
    {recent:[{t:'10:00',dir:'in',who:'鱼',text:'你好'}]},
    {recent:[{t:'10:00',dir:'out',who:'我',text:'<b>&'}]},
    {recent:[{t:'10:00',dir:'in',who:'鱼',text:'嗨',sticker:'cat.png'}]},
    {recent:[{t:'10:00',dir:'in',who:'',text:null}]},
    {recent:forty},
    {recent:[{t:1,dir:2,text:3}]},
    {recent:[{t:'a',dir:'in',text:'b',who:0}]}
  ];
  var mpOk=true,mpD=[];
  mpCases.forEach(function(s){
    var a=M.msgsPlan(s),b=mpOld(s);
    if(a.empty!==b.empty||a.sig!==b.sig||a.html!==b.html)mpOk=false;
    mpD.push(a.empty?'E':a.sig.length);
  });
  out.checks.msgs_plan=mpOk;out.detail.msgs=mpD;
  var m45=M.msgsPlan({recent:forty});
  out.detail.msgs_slice40=(m45.html.indexOf('>x5<')>0)&&(m45.html.indexOf('>x4<')<0);
  out.detail.msgs_sig=M.msgsPlan({recent:[{t:1,dir:2,text:3}]}).sig;
  out.detail.msgs_empty_sig=M.msgsPlan({recent:[]}).sig===''?'""':M.msgsPlan({recent:[]}).sig;

  // ---------- 文案 ----------
  out.checks.login_consts=(M.LOGIN_BUSY.disabled===true&&M.LOGIN_BUSY.text==='登录中…')&&(M.LOGIN_IDLE.disabled===false&&M.LOGIN_IDLE.text==='🚀 一键登录 QQ');
  out.checks.need_confirm=(M.needConfirm(2)===('机器人要独占 QQ 客户端才能注入 NapCat。\n\n现在开着 QQ（约 2 个窗口），会被一起关掉——你自己的号也会下线，登录好之后可以再开回来。\n\n继续？'));
  out.checks.launch_alert=(M.launchFailAlert({error:'e'})==='启动失败：e\n可以在「插件中心 → QQ 对话」里改 QQ 路径/NapCat 目录。')
    &&(M.launchFailAlert({})==='启动失败：未知\n可以在「插件中心 → QQ 对话」里改 QQ 路径/NapCat 目录。');
  out.checks.start_fail=(M.startFail({error:'e'})==='启动失败：e')&&(M.startFail({})==='启动失败：未知错误')&&(M.startFailErr('boom')==='启动失败：boom');

  out.checks.send_guard=(M.sendGuard('','a','')==='请填 QQ号/群号')
    &&(M.sendGuard('1','','')==='写点什么，或填个表情名')
    &&(M.sendGuard('1','','cat')==='')
    &&(M.sendGuard('1','hi','')==='')
    &&(M.sendGuard('','','')==='请填 QQ号/群号');
  out.checks.send_fail=(M.sendFail({error:'x'})==='发送失败：x')&&(M.sendFail({})==='发送失败：服务未启动？')&&(M.sendFail(null)==='发送失败：服务未启动？');
  out.checks.reload_msg=(M.reloadMsg({ok:true})==='已重载人格/记忆/表情包')&&(M.reloadMsg({ok:false,error:'e'})==='重载失败：e')&&(M.reloadMsg(null)==='重载失败：未启动？');

  // ---------- 薄壳 ----------
  out.checks.hooked=(String(toggleQQPanel).indexOf('__dfyQQPanel')>0)
    &&(String(qqRefresh).indexOf('__dfyQQPanel')>0)
    &&(String(qqLogin).indexOf('__dfyQQPanel')>0)
    &&(String(qqStart).indexOf('__dfyQQPanel')>0)
    &&(String(qqDoSend).indexOf('__dfyQQPanel')>0)
    &&(String(qqReload).indexOf('__dfyQQPanel')>0);
  out.checks.stats_used=(M.stats.rows>0&&M.stats.msgs>0);
}catch(e){out.err=String((e&&e.stack)||e)}
var bad=Object.keys(out.checks).filter(function(k){return !out.checks[k]});
out.fail=bad;out.pass=Object.keys(out.checks).length-bad.length;
return JSON.stringify(out);
})()
"""


def _run_qqpaneltest():
    import traceback as _tb54
    out = os.path.join(cache_dir, "_qqpaneltest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_QP_JS)
        except Exception:
            res["error"] = _tb54.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


def _run_qqpanelshot():
    import traceback as _tb55
    shot = os.path.join(cache_dir, "_shot_qqpanel.png")
    out = os.path.join(cache_dir, "_qqpanelshot.json")

    def _run():
        time.sleep(1.2)
        try:
            h = _win_hwnd()
            if h:
                ctypes.windll.user32.MoveWindow(h, 2560, 0, 1280, 860, 1)
        except Exception:
            pass
        time.sleep(0.8)
        res = {}
        try:
            res["open"] = window.evaluate_js(_QS_JS_OPEN)
        except Exception:
            res["open_error"] = _tb55.format_exc()
        time.sleep(2.5)
        try:
            res["read"] = window.evaluate_js(_QS_JS_READ)
        except Exception:
            res["read_error"] = _tb55.format_exc()
        try:
            h = _win_hwnd()
            if h:
                _grab_window(h).save(shot, "PNG")
                res["shot"] = shot
            else:
                res["shot_error"] = "no hwnd"
        except Exception:
            res["shot_error"] = _tb55.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== hub QQ 页界面截图（DFY_HUBQQSHOT=1）=====
_HUBQQSHOT_JS = r"""
(async () => {
  const out = {ok:false, err:'', tab:'', cards:0, len:0, title:''};
  try{
    openPluginHub('qq_chat');
    await new Promise(r=>setTimeout(r,400));
    hubShow('qq_chat');
  }catch(e){ out.err = String((e && e.stack) || e); }
  window.__hubqqshot = JSON.stringify(out);
  return 'started';
})()
"""


def _run_hubqqshot():
    import traceback as _tb24
    out = os.path.join(cache_dir, "_hubqqshot.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["eval"] = window.evaluate_js(_HUBQQSHOT_JS)
            time.sleep(3.5)
            try:
                res["panel"] = window.evaluate_js(_HUBQQSHOT_READ)
            except Exception:
                res["panel_error"] = _tb24.format_exc()
            try:
                h = _win_hwnd()
                if h:
                    p = os.path.join(cache_dir, "_shot_hubqq.png")
                    _grab_window(h).save(p, "PNG")
                    res["shot"] = p
            except Exception:
                res["shot_error"] = _tb24.format_exc()
        except Exception:
            res["error"] = _tb24.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


# ===== hub 大厅 QQ 两页外壳验收（DFY_HUBQQTEST=1）=====
_HUBQQTEST_JS = r"""
(async () => {
  const out = {ok:false, err:'', checks:{}, detail:{}};
  const diff = function(a,b){
    if(a===b) return '';
    let i = 0; while(i<a.length && i<b.length && a[i]===b[i]) i++;
    return JSON.stringify({at:i, old:a.slice(Math.max(0,i-40), i+40), now:b.slice(Math.max(0,i-40), i+40)});
  };
  try{
    const s0 = window.DFY && window.DFY.hubQQStats ? window.DFY.hubQQStats.chats + '/' + window.DFY.hubQQStats.zones : 'none';

    // ---- QQ 对话页 ----
    const a1 = document.createElement('div'), b1 = document.createElement('div');
    window.__DFY_LEGACY_HUBQQ = true;  _hubViews.qq_chat.mount(a1);
    window.__DFY_LEGACY_HUBQQ = false; _hubViews.qq_chat.mount(b1);
    const h1a = a1.innerHTML, h1b = b1.innerHTML;

    // ---- QQ 空间页 ----
    const a2 = document.createElement('div'), b2 = document.createElement('div');
    window.__DFY_LEGACY_HUBQQ = true;  _hubViews.qq_zone.mount(a2);
    window.__DFY_LEGACY_HUBQQ = false; _hubViews.qq_zone.mount(b2);
    const h2a = a2.innerHTML, h2b = b2.innerHTML;

    out.checks.chat_same = h1a === h1b;
    out.checks.zone_same = h2a === h2b;
    out.checks.chat_len_same = h1a.length === h1b.length && h1a.length > 8000;
    out.checks.zone_len_same = h2a.length === h2b.length && h2a.length > 3000;

    // 结构抽查：六段卡片、二维码面板、语音滑条、DSH 市场、手动发一条
    out.checks.chat_sections = ['① 登录 QQ','② 连接状态','③ 设置','④ 语音条','⑤ DeepBuddy','⑥ DSH 插件','最近消息','手动发一条']
      .every(function(t){return h1b.indexOf(t) > 0});
    out.checks.chat_ids = ['qqHubScan','qqHubQr','qqHubWhoRow','qqHubBrain','qqHubVoiceProb','qqBuddyTools','qqDshMarket','qqHubMsgs','qqHubText']
      .every(function(id){return h1b.indexOf('id="' + id + '"') > 0});
    out.checks.chat_style = (h1b.match(/var\(--bg\);color:var\(--text\)/g) || []).length === (h1a.match(/var\(--bg\);color:var\(--text\)/g) || []).length;
    out.checks.zone_parts = ['连接状态','发一条说说','自动发','最近发过的','qzHist','qzImgMode','qzQuietA']
      .every(function(t){return h2b.indexOf(t) > 0});

    const st = (window.DFY && window.DFY.hubQQStats) ? window.DFY.hubQQStats : null;
    out.detail.stats = {before:s0, after: st ? st.chats + '/' + st.zones : 'none'};
    out.checks.stats_wired = !!st && st.chats >= 1 && st.zones >= 1;

    window.__DFY_LEGACY_HUBQQ = false;
    out.checks.legacy_switch = !window.__dfyHubQQ.legacyOn();
    out.detail.diffs = {chat:diff(h1a,h1b), zone:diff(h2a,h2b)};
    out.detail.lens = {chat:[h1a.length,h1b.length], zone:[h2a.length,h2b.length]};
    out.ok = Object.keys(out.checks).every(function(k){return out.checks[k]});
  }catch(e){ out.err = String((e && e.stack) || e); }
  window.__hubqq = JSON.stringify(out);
  return window.__hubqq;
})()
"""


def _run_hubqqtest():
    import traceback as _tb23
    out = os.path.join(cache_dir, "_hubqqtest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["eval"] = window.evaluate_js(_HUBQQTEST_JS)
            time.sleep(1.0)
            try:
                res["result"] = window.evaluate_js("window.__hubqq||String(null)")
            except Exception:
                res["result_error"] = "取不到结果"
        except Exception:
            res["error"] = _tb23.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


_QS_JS_OPEN = r"""
(function(){ try{ toggleQQPanel(true); }catch(e){ return 'error:'+e; } return 'ok'; })()
"""


_QS_JS_READ = r"""
(function(){ try{
  var p=document.getElementById('qqPanel');
  var sd=document.getElementById('qqStatus');
  var lb=document.getElementById('qqLoginBtn');
  var sb=document.getElementById('qqStartBtn');
  var md=document.getElementById('qqMode');
  var box=document.getElementById('qqMsgs');
  return JSON.stringify({
    cls:p?p.className:'(no panel)',
    status:sd?sd.textContent.slice(0,80):'',
    color:sd?sd.style.color:'',
    login:lb?lb.textContent:'',
    start:sb?sb.textContent:'',
    mode:md?md.textContent:'',
    msgs:box?box.innerHTML.length:-1,
    dot:document.getElementById('qqDot')?document.getElementById('qqDot').className:''
  });
}catch(e){ return 'error:'+e; } })()
"""


_HUBQQSHOT_READ = r"""
(function(){
  const out = {ok:false, err:'', tab:'', cards:0, len:0, title:''};
  try{
    const body = document.getElementById('hubBody');
    out.len = body ? body.innerHTML.length : 0;
    out.cards = body ? body.querySelectorAll('.pg-card').length : 0;
    out.tab = String(_hubPid || '');
    out.title = (document.querySelector('#hubName')||{}).textContent || '';
    out.ok = out.cards >= 8 && out.len > 8000;
  }catch(e){ out.err = String((e && e.message) || e); }
  return JSON.stringify(out);
})()
"""

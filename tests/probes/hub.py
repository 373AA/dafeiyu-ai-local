# -*- coding: utf-8 -*-
# 从 大肥鱼AI.py 迁出的验收探针（A 包，2026-12-15）。
# 本文件由 dfy_probes.load() exec 进主模块命名空间，因此可直接用主程序里的
# 业务函数、os、路径变量；改名或删函数前先确认没有探针在用。

_HUBTEST_JS = r"""
(() => {
  window.__hubtest = {done:false, res:{}};
  (async () => {
    const pids = Object.keys(_hubViews || {});
    for (const pid of pids){
      try{
        openPluginHub(pid);
        await new Promise(r => setTimeout(r, 1200));
        const v = _hubViews[pid];
        if (v && v.refresh) await v.refresh();
        const body = document.getElementById('hubBody');
        window.__hubtest.res[pid] = {
          name: (document.getElementById('hubName')||{}).textContent,
          sub: (document.getElementById('hubSub')||{}).textContent,
          len: body ? body.innerText.trim().length : 0,
          head: body ? body.innerText.replace(/\s+/g,' ').slice(0,80) : ''
        };
      }catch(e){
        window.__hubtest.res[pid] = {err: String((e && e.message) || e)};
      }
    }
    closePluginHub();
    window.__hubtest.done = true;
  })();
  return 'started';
})()
"""


_MARKETTEST_JS = r"""
(() => {
  window.__mkttest = {done:false};
  (async () => {
    const st = window.__mkttest;
    try{
      const api = window.pywebview.api;
      // 1. frozen 安装版：qq_market_open 必须返回 embedded，绝不能报「找不到脚本」
      const op = await api.qq_market_open();
      st.open = op;
      st.openEmbedded = !!(op && op.ok && op.embedded);
      // 2. 市场状态：结构必须是带 ok 的对象
      const status = await api.market_status();
      st.statusOk = !!(status && status.ok);
      st.statusTotal = status ? status.total : null;
      st.statusFetching = status ? status.fetching : null;
      // 3. 搜索：目录可能仍在后台下载，但必须返回带 rows 数组的对象，不能抛错
      const search = await api.market_search('', 'all', 0, 8, 'stars');
      st.searchReturned = !!search;
      st.searchRowsIsArray = Array.isArray(search && search.rows);
      st.searchTotal = search ? search.total : null;
      // 4. 走真实前端入口 hubMarketOpen：确认插件中心被打开并切到 market 页
      await hubMarketOpen();
      const hub = document.getElementById('pluginHub');
      st.hubOpened = !!(hub && hub.classList.contains('show'));
      st.hubTab = (typeof _hubTab !== 'undefined') ? _hubTab : null;
      st.done = true;
    }catch(e){
      st.err = String((e && (e.stack || e.message)) || e);
      st.done = true;
    }
  })();
  return 'started';
})()
"""


# ===== 插件中心列表/市场验收（DFY_HUBLISTTEST=1）=====
# 假 api 喂同一份插件清单 / 分类 / 市场结果，老路径与模块路径各画一遍：
# 左侧导航、已安装列表、市场整页、市场插件详情，逐字比 HTML；再验市场取数层的调用序列。
# （DFY_HUBTEST 是更早那套"逐个详情页 mount"的验收，别混用）
_HUBLISTTEST_JS = r"""
(() => {
  const out = {ok:false, err:'', checks:{}, detail:{}, stage:'start'};
  window.__hublisttest = out;
  const html = (id) => { const e = document.getElementById(id); return e ? e.innerHTML : '(no '+id+')' };
  const clone = (o) => JSON.parse(JSON.stringify(o));

  const LIST = [
    {id:'feiyu_mood', name:'鱼的心情', kind:'py', ok:true, enabled:true, icon:'🐟', apis:[{},{}], version:'1.2.0', desc:''},
    {id:'bili_pond', name:'B 站鱼塘', kind:'py', ok:true, enabled:false, icon:'📺', version:'0.9', desc:''},
    {id:'qq_chat', name:'QQ 机器人', kind:'py', ok:false, enabled:false, note:'入口缺失'},
    {id:'dsh:md-notes', name:'md-notes', pkg:'md-notes', kind:'dsh', ok:true, enabled:true, present:true, version:'2.0.1', icon:'🧩'},
    {id:'dsh:term', name:'term', pkg:'term', kind:'dsh', ok:false, enabled:false, present:false, version:'0.3', note:'包目录缺失'}
  ];
  const CATS = [{id:'memory', zh:'记忆', count:5}, {id:'ui', zh:'界面', count:3}];
  const ROWS = [
    {name:'a-note', npm:'a-note', owner:'x', version:'1.0.0', stars:12, desc:'通知', category:['memory'], installed:false},
    {name:'b-ui', npm:'b-ui', owner:'y', version:'2', stars:3, desc:'', category:'ui', installed:true},
    {name:'c-term', npm:'c-term', owner:'z', version:'1', stars:0, desc:'终端', category:['ui','memory'], installed:false}
  ];
  const calls = [];
  const fake = {
    plugin_list: () => { calls.push(['plugin_list']); return Promise.resolve(clone(LIST)) },
    market_status: () => { calls.push(['market_status']); return Promise.resolve({total:37}) },
    market_categories: () => { calls.push(['market_categories']); return Promise.resolve(clone(CATS)) },
    market_search: (q,cat,page,size,sort) => { calls.push(['market_search',q,cat,page,size,sort]);
      return Promise.resolve({rows: clone(ROWS), total:37}) },
    market_install: (spec) => { calls.push(['market_install',spec]);
      return Promise.resolve({ok:true, host_restarted:true, host_loaded_count:3, host_errors:{}}) },
    plugin_set_enabled: (id,on) => { calls.push(['plugin_set_enabled',id,on]); return Promise.resolve({ok:true, note:'已保存'}) },
    qq_dsh_toggle: (pkg,on) => { calls.push(['qq_dsh_toggle',pkg,on]); return Promise.resolve({ok:true}) },
    qq_dsh_restart: () => { calls.push(['qq_dsh_restart']); return Promise.resolve({ok:true}) }
  };

  (async () => {
    const oldWeb = window.pywebview;
    const oldList = window._HUBLIST;
    try {
      window.pywebview = {api: fake};
      const H = window.__dfyHub;
      if (!H) throw new Error('没有 __dfyHub');

      // 1) 左侧导航 + 已安装列表
      window.__DFY_LEGACY_HUB = true;
      window._HUBLIST = clone(LIST);
      await hubLoad('installed');
      const navOld = html('hubNav'), bodyOld = html('hubBody'), footOld = html('hubFoot');

      window.__DFY_LEGACY_HUB = false;
      window._HUBLIST = clone(LIST);
      await hubLoad('installed');
      const navNew = html('hubNav'), bodyNew = html('hubBody'), footNew = html('hubFoot');

      out.detail.navLen = navNew.length;
      out.detail.bodyLen = bodyNew.length;
      out.checks.nav_same = navOld === navNew;
      out.checks.installed_same = bodyOld === bodyNew;
      out.checks.foot_same = footOld === footNew;
      if (!out.checks.nav_same) out.detail.navDiff = {old:navOld.slice(0,900), new:navNew.slice(0,900)};
      if (!out.checks.installed_same) out.detail.bodyDiff = {old:bodyOld.slice(0,900), new:bodyNew.slice(0,900)};

      // 2) 市场整页（外壳 + chips + 卡片 + 加载更多）
      window.__DFY_LEGACY_HUB = true;
      try { _mk.q=''; _mk.cat='all'; _mk.sort='stars'; _mk.page=0 } catch(e){}
      await hubRenderMarket();
      const mktOld = html('hubBody');

      window.__DFY_LEGACY_HUB = false;
      const st = H.marketState();
      st.q=''; st.cat='all'; st.sort='stars'; H.resetMarket();
      await hubRenderMarket();
      const mktNew = html('hubBody');

      out.detail.mktLen = mktNew.length;
      out.detail.cards = document.querySelectorAll('#mkGrid .mk-card').length;
      out.checks.market_same = mktOld === mktNew;
      if (!out.checks.market_same) out.detail.mktDiff = {old:mktOld.slice(0,1400), new:mktNew.slice(0,1400)};

      // 3) 市场插件详情（两种状态）
      const p1 = {pkg:'md-notes', name:'md-notes', version:'2.0.1', desc:'记笔记', enabled:true, ok:true, present:true};
      const p2 = {pkg:'term', name:'term', version:'0.3', enabled:false, ok:false, present:false, note:'包目录缺失'};
      window.__DFY_LEGACY_HUB = true;
      const d1 = _hubMktPage(p1), d2 = _hubMktPage(p2);
      window.__DFY_LEGACY_HUB = false;
      const n1 = H.mktPageHtml(p1, pgEsc), n2 = H.mktPageHtml(p2, pgEsc);
      out.checks.mktpage_same = (d1 === n1) && (d2 === n2);

      // 4) 取数层调用序列：status → categories → search，参数不多不少
      calls.length = 0;
      const host = {
        esc: pgEsc, api: () => window.pywebview.api, toast: () => {}, call: pgCall,
        list: () => window._HUBLIST, setList: (l) => { window._HUBLIST = l },
        el: (id) => document.getElementById(id), show: () => {}, reloadInstalled: () => {},
        toggle: () => Promise.resolve(), dshToggle: () => Promise.resolve()
      };
      const st2 = H.marketState();
      st2.q = '通知'; st2.cat = 'memory'; st2.sort = 'downloads'; H.resetMarket();
      await H.market(host);
      const seq = calls.map(c => c[0]);
      const sr = calls.filter(c => c[0] === 'market_search')[0] || [];
      out.detail.calls = seq;
      out.checks.seq_ok = JSON.stringify(seq) === JSON.stringify(['market_status','market_categories','market_search']);
      out.checks.args_ok = sr[1] === '通知' && sr[2] === 'memory' && sr[3] === 0 && sr[4] === 40 && sr[5] === 'downloads';
      out.checks.stats_wired = !!(window.DFY && window.DFY.hubStats && window.DFY.hubStats.markets >= 1
        && window.DFY.marketStats && window.DFY.marketStats.searches >= 1);
      out.stage = 'done';
    } catch (e) {
      out.err = String((e && e.stack) || e);
    } finally {
      try { window.pywebview = oldWeb } catch (e) {}
      try { window._HUBLIST = oldList } catch (e) {}
      try { window.__DFY_LEGACY_HUB = false } catch (e) {}
      out.ok = Object.keys(out.checks).every(k => out.checks[k]) && !out.err;
      out.stage = 'done';
    }
  })();
})()
"""


def _run_hublisttest():
    import traceback as _tb14
    out = os.path.join(cache_dir, "_hublisttest.json")

    def _run():
        time.sleep(3.0)
        res = {}
        try:
            window.evaluate_js(_HUBLISTTEST_JS)
            for _i in range(12):
                time.sleep(1.0)
                try:
                    raw = window.evaluate_js("JSON.stringify(window.__hublisttest||{})")
                    res["result"] = raw
                    if raw and '"stage":"done"' in raw.replace(" ", ""):
                        break
                except Exception:
                    pass
        except Exception:
            res["error"] = _tb14.format_exc()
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
        threading.Thread(target=lambda: (time.sleep(14.0), _run()), daemon=True).start()


# ===== 鱼塘鲸鱼页动作搬家验收（DFY_HUBWHALETEST=1）=====
# 只搬 toast 文案与「这段返回渲染成什么」；探针把老表达式镜像成 OLD 逐字对拍。
_HW_JS = r"""
(function(){
var out={checks:{},detail:{}},M=window.__dfyHubWhale;
try{
  out.checks.facade=!!(M&&M.version==='0.1.0');
  var esc=pgEsc;

  out.checks.clean_ok=M.cleanId('BV1x_y!')==='BV1x_y';
  out.checks.clean_null=M.cleanId(null)==='';
  out.checks.clean_num=M.cleanId(123)==='123';

  var setOld=function(r,on){return r&&r.ok?('已'+(on?'开启':'关闭')):('改不了：'+((r&&(r.error||r.__err))||''))};
  var numOld=function(r){return r&&r.ok?'已保存':('改不了：'+((r&&(r.error||r.__err))||''))};
  var startOld=function(r){return r&&r.ok?(r.note||'已开始'):('没起来：'+((r&&(r.error||r.__err))||''))};
  var repOld=function(r){return r&&r.ok?('回了：'+(r.text||'（已发出）')):('没回：'+((r&&(r.error||r.__err))||''))};

  var rs=[{ok:true},{ok:true,note:'监听已开',text:'好呀'},{ok:false,error:'风控'},{ok:false,__err:'boom'},null,{__err:0}];
  var sOk=true,nOk=true,stOk=true,reOk=true;
  rs.forEach(function(r){
    if(M.setMsg(r,true)!==setOld(r,true))sOk=false;
    if(M.setMsg(r,false)!==setOld(r,false))sOk=false;
    if(M.numMsg(r)!==numOld(r))nOk=false;
    if(M.startMsg(r)!==startOld(r))stOk=false;
    if(M.replyMsg(r)!==repOld(r))reOk=false;
  });
  out.checks.set_msg=sOk;
  out.checks.num_msg=nOk;
  out.checks.start_msg=stOk;
  out.checks.reply_msg=reOk;

  var scanOld=function(r){
    if(!r||r.__err||r.ok===false)return {kind:'err',text:'扫不了：'+((r&&(r.error||r.__err))||'未知')};
    var items=r.items||[];
    if(!items.length)return {kind:'empty',text:'评论区没有值得回的，或者风控限额到了'};
    var rows=items.map(function(c){
      var bv=String(c.bvid||'').replace(/[^\w]/g,''),rp=String(c.rpid||'').replace(/[^\w]/g,'');
      return {bv:bv,rp:rp,btn:!!(c.worth&&bv&&rp),
        html:'<div>'+(c.worth?'✅ 值得回':'· 跳过')+'　分 '+c.score+'　'+esc(c.why)+'</div>'
          +'<div style="color:var(--text);margin:3px 0">'+esc(c.text)+'</div>'
          +(c.worth&&bv&&rp?'<button class="opt" style="padding:2px 9px;font-size:11px">让大肥鱼回一句</button>':'')};
    });
    return {kind:'list',rows:rows};
  };
  var dmOld=function(r){
    if(!r||r.__err||r.ok===false)return {kind:'err',text:'读不到：'+((r&&(r.error||r.__err))||'')};
    var items=r.items||[];
    if(!items.length)return {kind:'empty',text:'私信是空的'};
    var rows=items.map(function(m){
      var who=m.sender_name||m.name||m.uid||m.sender_uid||'某人';
      var txt=m.content||m.text||m.msg_content||JSON.stringify(m).slice(0,120);
      return {who:String(who),txt:String(txt),html:'<b>'+esc(who)+'</b>：'+esc(txt)};
    });
    return {kind:'list',rows:rows};
  };

  var scanCases=[
    null,
    {ok:false,error:'没登录'},
    {ok:true,items:[]},
    {ok:true,items:[{bvid:'BV1x_y!',rpid:'99<8>',worth:true,score:9,why:'<b>问得好</b>',text:'怎么部署的?'}]},
    {ok:true,items:[{bvid:'BV2',rpid:'',worth:true,score:5,why:'w',text:'t'}]},
    {ok:true,items:[{bvid:'BV3',rpid:'1',worth:false,score:1,why:'广告',text:'加微信'}]}
  ];
  var scOk=true,scd=[];
  scanCases.forEach(function(r,i){
    var a=JSON.stringify(M.scanPlan(r,esc)),b=JSON.stringify(scanOld(r));
    if(a!==b)scOk=false;
    scd.push(i+':'+(a===b));
  });
  out.checks.scan_plan=scOk;out.detail.scan=scd;

  var dmCases=[
    null,
    {ok:false,error:'x'},
    {ok:true,items:[]},
    {ok:true,items:[{sender_name:'小明',content:'在吗'}]},
    {ok:true,items:[{uid:12345,msg_content:'<hi>'}]},
    {ok:true,items:[{foo:'bar'}]}
  ];
  var dmOk2=true,dmd=[];
  dmCases.forEach(function(r,i){
    var a=JSON.stringify(M.dmPlan(r,esc)),b=JSON.stringify(dmOld(r));
    if(a!==b)dmOk2=false;
    dmd.push(i+':'+(a===b));
  });
  out.checks.dm_plan=dmOk2;out.detail.dm=dmd;

  out.checks.btn_rule=(function(){
    var p=M.scanPlan({ok:true,items:[{bvid:'BV1',rpid:'2',worth:true,score:1,why:'',text:''}]},esc);
    var p2=M.scanPlan({ok:true,items:[{bvid:'BV1',rpid:'',worth:true,score:1,why:'',text:''}]},esc);
    return p.rows[0].btn===true&&p2.rows[0].btn===false;
  })();

  out.checks.hooked=(String(hubWSet).indexOf('__dfyHubWhale')>0)
    &&(String(hubWNum).indexOf('__dfyHubWhale')>0)
    &&(String(hubWStart).indexOf('__dfyHubWhale')>0)
    &&(String(hubWScan).indexOf('__dfyHubWhale')>0)
    &&(String(hubWReply).indexOf('__dfyHubWhale')>0)
    &&(String(hubWDm).indexOf('__dfyHubWhale')>0);
  out.checks.stats_used=(M.stats.plans>0&&M.stats.msgs>0);
}catch(e){out.err=String((e&&e.stack)||e)}
var bad=Object.keys(out.checks).filter(function(k){return !out.checks[k]});
out.fail=bad;out.pass=Object.keys(out.checks).length-bad.length;
return JSON.stringify(out);
})()
"""


def _run_hubwhaletest():
    import traceback as _tb49
    out = os.path.join(cache_dir, "_hubwhaletest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_HW_JS)
        except Exception:
            res["error"] = _tb49.format_exc()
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


# ===== 心情页 + B站鱼塘动作搬家验收（DFY_HUBBILIACTTEST=1）=====
# 心情两条 toast、跑一轮进度、二维码三种 HTML、登录检查四态，全部与老表达式逐字对拍。
_HBA_JS = r"""
(function(){
var out={checks:{},detail:{}},M=window.__dfyHubBiliAct;
try{
  out.checks.facade=!!(M&&M.version==='0.1.0');
  var esc=pgEsc;

  var mOldOn=function(v,r){if(r&&r.ok===false)return r.error||'改不了';return v?'已启用':'已停用'};
  var mOldRe=function(r){if(r&&r.ok===false)return r.error||'改不了';return '已重置'};
  var mr=[{ok:true},{ok:false,error:'风控中'},{ok:false},{},null];
  var aOk=true,bOk=true;
  mr.forEach(function(r){
    if(M.moodOnMsg(true,r)!==mOldOn(true,r))aOk=false;
    if(M.moodOnMsg(false,r)!==mOldOn(false,r))aOk=false;
    if(M.moodResetMsg(r)!==mOldRe(r))bOk=false;
  });
  out.checks.mood_on=aOk;
  out.checks.mood_reset=bOk;

  var pOk=true,pd=[];
  [['6','6'],['12','12'],['','6'],[undefined,'6'],['abc','6'],['0','6'],['30','30'],['7.9','7']].forEach(function(c){
    var a=M.parseMax(c[0]),b=c[1];
    if(String(a)!==b)pOk=false;
    pd.push(String(c[0])+':'+a);
  });
  out.checks.parse_max=pOk;out.detail.max=pd;

  var pctOk=true,pctd=[];
  [{total:0,done:0},{total:6,done:3},{total:6,done:6},{total:3,done:1},{total:8,done:9},{total:7}].forEach(function(st){
    var a=M.roundPct(st),b=st.total?Math.round(100*(st.done||0)/st.total):0;
    if(a!==b)pctOk=false;
    pctd.push(a);
  });
  out.checks.round_pct=pctOk;out.detail.pct=pctd;

  var ptOld=function(st){
    var last=(st.log||[]).slice(-1)[0]||'';
    return (st.stage||'准备中')+'　'+(st.done||0)+'/'+(st.total||0)+(last?'　'+String(last):'');
  };
  var pts=[{},{stage:'检索',done:2,total:6,log:['a','b c']},{stage:'写日报',done:1,total:1,log:[]},{done:0,total:0,log:[0]},{stage:'',log:[null]}];
  var ptOk=true,ptd=[];
  pts.forEach(function(st){var a=M.progText(st),b=ptOld(st);if(a!==b)ptOk=false;ptd.push(a)});
  out.checks.prog_text=ptOk;out.detail.prog=ptd;

  var endOld=function(st){return '这一轮结束：'+(st.lastError?('出错 · '+st.lastError):(st.lastWhy||'正常'))};
  var eOk=true;
  [{lastError:'桥接挂了'},{lastWhy:'今天够了'},{},null].forEach(function(st){
    if(M.endText(st||{})!==endOld(st||{}))eOk=false;
  });
  out.checks.end_text=eOk;

  var rfOk=true;
  [{__err:'超时'},{error:'没登录'},{ok:false},{},null].forEach(function(r){
    if(M.runFailText(r)!==('没跑起来：'+((r&&(r.__err||r.error))||'未知')))rfOk=false;
  });
  out.checks.run_fail=rfOk;

  var qfOk=M.qrFailHtml({__err:'<x>'},esc)==='<div class="pg-note">拿不到二维码：&lt;x&gt;</div>'
    && M.qrFailHtml(null,esc)==='<div class="pg-note">拿不到二维码：未知</div>';
  out.checks.qr_fail=qfOk;

  var qnoOk=M.qrNoImgHtml({text:'没图'},esc)==='<div class="pg-note">没拿到二维码图片：没图</div>'
    && M.qrNoImgHtml({},esc).length>0;
  out.checks.qr_noimg=qnoOk;

  var qo=M.qrOkHtml({qrcode_image:'data:image/png;base64,AA'});
  out.checks.qr_ok=qo.indexOf('<img src="data:image/png;base64,AA"')===0
    && qo.indexOf('onclick="hubBCheck()"')>0
    && qo.endsWith('<div class="pg-note" id="bQmsg" style="margin-top:4px"></div>');

  var cpOld=function(r,count){
    var st=(r&&(r.status||''))||'';
    if(st==='done')return {kind:'done',text:'✅ 登录成功',count:0};
    if(st==='timeout')return {kind:'timeout',text:'二维码过期了，重新点扫码登录',count:0};
    var n=count+1;
    if(n>60)return {kind:'tooMany',text:'等太久了，重开一次二维码',count:0};
    return {kind:'wait',text:'还没确认（第 '+n+' 次检查）',count:n};
  };
  var cOk=true,cd=[];
  [[{status:'done'},3],[{status:'timeout'},7],[{},0],[{status:''},59],[{},60],[null,5],[{status:'waiting'},12]].forEach(function(c){
    var a=JSON.stringify(M.checkPlan(c[0],c[1])),b=JSON.stringify(cpOld(c[0],c[1]));
    if(a!==b)cOk=false;cd.push(a===b);
  });
  out.checks.check_plan=cOk;out.detail.check=cd;

  out.checks.hooked=(String(hubMoodOn).indexOf('__dfyHubBiliAct')>0)
    &&(String(hubMoodReset).indexOf('__dfyHubBiliAct')>0)
    &&(String(hubBWatch).indexOf('__dfyHubBiliAct')>0)
    &&(String(hubBRun).indexOf('__dfyHubBiliAct')>0)
    &&(String(hubBLogin).indexOf('__dfyHubBiliAct')>0)
    &&(String(hubBCheck).indexOf('__dfyHubBiliAct')>0);
  out.checks.stats_used=(M.stats.plans>0&&M.stats.msgs>0);
}catch(e){out.err=String((e&&e.stack)||e)}
var bad=Object.keys(out.checks).filter(function(k){return !out.checks[k]});
out.fail=bad;out.pass=Object.keys(out.checks).length-bad.length;
return JSON.stringify(out);
})()
"""


def _run_hubbiliacttest():
    import traceback as _tb50
    out = os.path.join(cache_dir, "_hubbiliacttest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_HBA_JS)
        except Exception:
            res["error"] = _tb50.format_exc()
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


# ===== hub 四组动作搬家验收（DFY_HUBSOULTEST=1）=====
# 主动搭话 / 灵魂记忆 / 深度思考 / 知识搜索的文案与计划，与老表达式逐字对拍。
_HS_JS = r"""
(function(){
var out={checks:{},detail:{}},M=window.__dfyHubSoul;
try{
  out.checks.facade=!!(M&&M.version==='0.1.0');

  var gOld=function(v){return parseInt((v||'30'),10)||30};
  var gOk=true,gd=[];
  [['15','15'],['','30'],[undefined,'30'],['abc','30'],['0','30'],['45','45'],['30.9','30']].forEach(function(c){
    var a=M.spGap(c[0]),b=gOld(c[0]);
    if(String(a)!==String(b))gOk=false;
    gd.push(String(c[0])+':'+a);
  });
  out.checks.sp_gap=gOk;out.detail.gap=gd;

  out.checks.sp_save=(M.spSaveMsg({ok:true})==='已保存')
    &&(M.spSaveMsg({ok:false,error:'x'})==='改不了：x')
    &&(M.spSaveMsg({ok:false,__err:'y'})==='改不了：y')
    &&(M.spSaveMsg({})==='改不了：')
    &&(M.spSaveMsg(null)==='改不了：');

  var rollOld=function(r){
    var rec=(r&&r.rec)||{};
    if(rec.hit)return '🎲 掷中了（'+rec.roll+' < '+rec.line+'）：'+(rec.note||'');
    if(rec.roll==null)return '🎲 '+(rec.note||'这次没掷');
    return '🎲 没中（'+rec.roll+' ≥ '+rec.line+'）';
  };
  var rOk=true,rd=[];
  [{rec:{hit:true,roll:3,line:20,note:'说点什么'}},{rec:{roll:null,note:'冷却中'}},{rec:{roll:null}},{rec:{roll:45,line:20}},{rec:{}},{},{rec:{hit:true,roll:0,line:5}}].forEach(function(r){
    var a=M.spRollMsg(r),b=rollOld(r);
    if(a!==b)rOk=false;
    rd.push(a);
  });
  out.checks.sp_roll=rOk;out.detail.roll=rd;

  var tpOld=function(arr){
    if(!Array.isArray(arr))return {kind:'err',text:'读不到：'+((arr&&(arr.__err||arr.error))||'')};
    if(!arr.length)return {kind:'empty',text:'这个话题是空的'};
    return {kind:'list',text:arr.map(function(x){return '· '+(x.when?('['+x.when+'] '):'')+x.text}).join('\n')};
  };
  var tOk=true,td=[];
  [null,{__err:'挂了'},{error:'没装'},[],[{when:'12-12',text:'喜欢雨天'},{text:'怕吵'}],[{when:'',text:'空时间'}]].forEach(function(a){
    var x=JSON.stringify(M.topicPlan(a)),y=JSON.stringify(tpOld(a));
    if(x!==y)tOk=false;td.push(x===y);
  });
  out.checks.topic_plan=tOk;out.detail.topic=td;
  out.detail.topic_multi=M.topicPlan([{when:'12-12',text:'喜欢雨天'},{text:'怕吵'}]).text;

  out.checks.recall=(M.recallText('想到你昨天说的')==='想到你昨天说的')
    &&(M.recallText('')==='没想起什么相关的')
    &&(M.recallText(null)==='没想起什么相关的')
    &&(M.recallText({a:1})==='没想起什么相关的')
    &&(M.recallText(0)==='没想起什么相关的');

  out.checks.dt_next=(M.dtNext({on:true})===false)&&(M.dtNext({on:false})===true)&&(M.dtNext(null)===true)&&(M.dtNext({})===true);

  var dtOld=function(s,r){
    var on=!!(s&&s.on);
    if(r&&r.ok)return {apply:true,on:!!r.on,toast:r.on?'🔬 已开启深度思考':'💬 已关闭，回到人格模式'};
    return {apply:false,on:on,toast:'切换失败：'+((r&&(r.error||r.__err))||'')};
  };
  var dOk=true;
  [[{on:false},{ok:true,on:true}],[{on:true},{ok:true,on:false}],[{on:false},{ok:false,error:'x'}],[null,{}],[{on:true},null]].forEach(function(c){
    if(JSON.stringify(M.dtPlan(c[0],c[1]))!==JSON.stringify(dtOld(c[0],c[1])))dOk=false;
  });
  out.checks.dt_plan=dOk;

  out.checks.k_src=M.kSrc('G:\\a\\b.png')==='file:///G:/a/b.png'
    &&M.kSrc('E:/x/y.jpg')==='file:///E:/x/y.jpg';
  out.checks.k_title=(M.kTitle({code:'doge',emotion:'开心'})==='doge · 开心')
    &&(M.kTitle({name:'猫'})==='猫 · ')
    &&(M.kTitle({id:7})==='7 · ');
  out.checks.k_empty=(M.kEmpty(null)===true)&&(M.kEmpty([])===true)&&(M.kEmpty([1])===false)&&(M.kEmpty('x')===true);

  out.checks.hooked=(String(hubSpSave).indexOf('__dfyHubSoul')>0)
    &&(String(hubSpRoll).indexOf('__dfyHubSoul')>0)
    &&(String(hubSTopic).indexOf('__dfyHubSoul')>0)
    &&(String(hubSRecall).indexOf('__dfyHubSoul')>0)
    &&(String(hubDToggle).indexOf('__dfyHubSoul')>0)
    &&(String(hubKSearch).indexOf('__dfyHubSoul')>0);
  out.checks.stats_used=(M.stats.plans>0&&M.stats.msgs>0);
}catch(e){out.err=String((e&&e.stack)||e)}
var bad=Object.keys(out.checks).filter(function(k){return !out.checks[k]});
out.fail=bad;out.pass=Object.keys(out.checks).length-bad.length;
return JSON.stringify(out);
})()
"""


def _run_hubsoultest():
    import traceback as _tb51
    out = os.path.join(cache_dir, "_hubsoultest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_HS_JS)
        except Exception:
            res["error"] = _tb51.format_exc()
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


def _run_hubswitchshot():
    import traceback as _tb33
    out = os.path.join(cache_dir, "_hubswitchshot.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            window.evaluate_js("(function(){openPluginHub('feiyu_mood');hubShow('feiyu_mood');return 'ok'})()")
            time.sleep(4.0)
            window.evaluate_js("(function(){hubShow('__switches');return 'ok'})()")
            time.sleep(2.5)
            try:
                res["panel"] = json.loads(window.evaluate_js(_HUBPAGESSHOT_READ))
            except Exception:
                res["panel_error"] = _tb33.format_exc()
            try:
                res["rows"] = window.evaluate_js(
                    "(function(){var b=document.getElementById('swList');"
                    "return JSON.stringify({items:b?b.querySelectorAll('.pg-item').length:-1,"
                    "cb:b?b.querySelectorAll('input[type=checkbox]').length:-1,"
                    "len:b?b.innerHTML.length:-1})})()"
                )
            except Exception:
                res["rows_error"] = _tb33.format_exc()
            try:
                h = _win_hwnd()
                if h:
                    p = os.path.join(cache_dir, "_shot_pg_switch.png")
                    _grab_window(h).save(p, "PNG")
                    res["shot"] = p
            except Exception:
                res["shot_error"] = _tb33.format_exc()
        except Exception:
            res["error"] = _tb33.format_exc()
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


# ===== hub 插件开关页验收（DFY_HUBSWITCHTEST=1）=====
_HUBSWITCHTEST_JS = r"""
(function(){
  const out = {ok:false, err:'', checks:{}, detail:{}};
  try{
    const SW = window.__dfyHubSwitch;

    // 1) 外壳：老模板 vs 模块
    const a = document.createElement('div'), b = document.createElement('div');
    window.__DFY_LEGACY_HUBSWITCH = true;  _hubViews.__switches.mount(a);
    window.__DFY_LEGACY_HUBSWITCH = false; _hubViews.__switches.mount(b);
    const ha = a.innerHTML, hb = b.innerHTML;
    out.checks.mount_same = ha === hb;
    out.checks.mount_parts = ['已装插件','swList','读取中…','hubRefresh()','关掉的插件下次启动不再加载'].every(function(t){return hb.indexOf(t) > 0});
    out.detail.mount_len = [ha.length, hb.length];
    out.checks.mount_btn = b.querySelectorAll('#swList').length === 1 && b.querySelectorAll('button.opt').length === 1;

    // 2) 一行插件：老拼法 vs 模块 rowInner，各样本逐字比
    const oldRow = function(p){
      const n=(p.apis||[]).length;
      const it=document.createElement('div');it.className='pg-item';
      it.innerHTML='<input type="checkbox" '+(p.enabled?'checked':'')+(p.ok?'':' disabled')+'>'
        +'<span class="nm">'+pgEsc(p.name)+' <span class="sub">v'+pgEsc(p.version||'?')
        +(n?' · '+n+' 个接口':' · 没接口')+(p.ok?'':' · '+pgEsc(p.note||'加载失败'))+'</span></span>'
        +'<span class="sub">'+pgEsc(p.id)+'</span>';
      return it;
    };
    const newRow = function(p){
      const it=document.createElement('div');it.className='pg-item';
      it.innerHTML = SW.rowInner(p, pgEsc);
      return it;
    };
    const cases = [
      {name:'正常未启用', p:{id:'bili_pond', name:'B站鱼塘', version:'1.2.0', enabled:false, ok:true,  apis:[1,2,3]}},
      {name:'正常已启用无接口', p:{id:'x1', name:'某插件', version:'0.1', enabled:true,  ok:true,  apis:[]}},
      {name:'失败带 note', p:{id:'x2', name:'坏插件', version:'2.0', enabled:true,  ok:false, note:'缺依赖 numpy', apis:[1]}},
      {name:'失败无 note', p:{id:'x3', name:'灰色插件', version:'', enabled:false, ok:false, apis:null}},
      {name:'转义与空 version', p:{id:'a<b>&"c', name:'名字 <&> 引号"', version:undefined, enabled:true, ok:true, apis:[1]}},
      {name:'apis 未定义', p:{id:'y', name:'y', version:'9', enabled:false, ok:true}}
    ];
    out.detail.rows = {};
    let allSame = true, propsSame = true;
    cases.forEach(function(c){
      const o = oldRow(c.p), n = newRow(c.p);
      const so = o.innerHTML, sn = n.innerHTML;
      out.detail.rows[c.name] = {same: so === sn, len: [so.length, sn.length], out: so.slice(0, 60)};
      if(so !== sn) allSame = false;
      const co = o.querySelector('input'), cn = n.querySelector('input');
      if(co.checked !== cn.checked || co.disabled !== cn.disabled) propsSame = false;
    });
    out.checks.rows_same = allSame;
    out.checks.rows_props = propsSame;

    // 3) 双空格这类字节细节：必须看 rowInner 的**原始返回串**
    //    （赋给 innerHTML 再读回来会被浏览器规范化成 disabled="" / checked=""，量不到字节）
    const gray = SW.rowInner({id:'z', name:'z', enabled:false, ok:false}, pgEsc);
    out.checks.gray_two_spaces = gray.indexOf('<input type="checkbox"  disabled>') === 0;
    const on = SW.rowInner({id:'z', name:'z', enabled:true, ok:true}, pgEsc);
    out.checks.on_shape = on.indexOf('<input type="checkbox" checked>') === 0;

    const st = window.DFY && window.DFY.hubSwitchStats;
    out.detail.stats = st ? JSON.parse(JSON.stringify(st)) : null;
    out.checks.stats_wired = !!st && st.mounts >= 1 && st.rows >= 6;
    window.__DFY_LEGACY_HUBSWITCH = false;
    out.checks.legacy_switch = !!SW && !SW.legacyOn();
    out.ok = Object.keys(out.checks).every(function(k){return out.checks[k]});
  }catch(e){ out.err = String((e && e.stack) || e); }
  window.__hubswitch = JSON.stringify(out);
  return window.__hubswitch;
})()
"""


def _run_hubswitchtest():
    import traceback as _tb32
    out = os.path.join(cache_dir, "_hubswitchtest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_HUBSWITCHTEST_JS)
        except Exception:
            res["error"] = _tb32.format_exc()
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


# ===== hub 五个小页截图（DFY_HUBPAGESSHOT=1）=====
_HUBPAGESSHOT_JS = r"""
(function(pid){
  try{ hubShow(pid); }catch(e){}
  return 'ok';
})
"""


def _run_hubpagesshot():
    import traceback as _tb31
    out = os.path.join(cache_dir, "_hubpagesshot.json")
    pages = [("feiyu_mood", "_shot_pg_mood.png"),
             ("speak_up", "_shot_pg_speak.png"),
             ("soul_md", "_shot_pg_soul.png"),
             ("deep_think", "_shot_pg_think.png"),
             ("nekowhale_stickers", "_shot_pg_sticker.png")]

    def _run():
        time.sleep(0.8)
        res = {"pages": {}}
        try:
            window.evaluate_js("(function(){openPluginHub('feiyu_mood');hubShow('feiyu_mood');return 'ok'})()")
            time.sleep(4.0)
            for pid, fn in pages:
                try:
                    window.evaluate_js("_hubPid!=='" + pid + "'&&(function(){hubShow('" + pid + "')})()")
                    time.sleep(2.2)
                    res["pages"][pid] = json.loads(window.evaluate_js(_HUBPAGESSHOT_READ))
                except Exception:
                    res["pages"][pid] = {"err": _tb31.format_exc()}
                try:
                    h = _win_hwnd()
                    if h:
                        p = os.path.join(cache_dir, fn)
                        _grab_window(h).save(p, "PNG")
                        res["pages"][pid]["shot"] = p
                except Exception:
                    res["pages"][pid]["shot_error"] = _tb31.format_exc()
        except Exception:
            res["error"] = _tb31.format_exc()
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


# ===== hub 五个小页外壳验收（DFY_HUBPAGESTEST=1）=====
_HUBPAGESTEST_JS = r"""
(function(){
  const out = {ok:false, err:'', checks:{}, detail:{}};
  const diff = function(a,b){
    if(a===b) return '';
    let i = 0; while(i<a.length && i<b.length && a[i]===b[i]) i++;
    return JSON.stringify({at:i, old:a.slice(Math.max(0,i-40), i+40), now:b.slice(Math.max(0,i-40), i+40)});
  };
  try{
    const SPEC = {
      mood:    {pid:'feiyu_mood',          parts:['hFace','hMv','hReason','七维情绪','hDims','时间线','hTl','hOn','hubMoodOn','重置到基线','半衰期 12 小时'], min:600},
      speak:   {pid:'speak_up',            parts:['spBadge','spStat','spDry','试运行（掷中只记账，不真开口）','spGap','分钟掷一次骰子','hubSpRoll','清空记录','spRec','最近的掷骰'], min:600},
      soul:    {pid:'soul_md',             parts:['sBadge','sStat','sTopics','话题内容','sItems','点上面的话题','测试召回','sQ','hubSRecall','sRecall'], min:500},
      think:   {pid:'deep_think',          parts:['dtBadge','dtStat','dtSw','hubDToggle','dtPrompt','这一轮会注入的指令','两种模式的区别','💭 思考过程','正确的废话'], min:600},
      sticker: {pid:'nekowhale_stickers',  parts:['kBadge','kStat','找一张','kQ','hubKSearch','kOut','搜到就自动下到本地'], min:400}
    };
    const FN = {mood:'mountMood', speak:'mountSpeak', soul:'mountSoul', think:'mountThink', sticker:'mountSticker'};
    out.detail.lens = {}; out.detail.diffs = {}; out.detail.parts = {};

    Object.keys(SPEC).forEach(function(k){
      const s = SPEC[k];
      const a = document.createElement('div'), b = document.createElement('div');
      window.__DFY_LEGACY_HUBPAGES = true;  _hubViews[s.pid].mount(a);
      window.__DFY_LEGACY_HUBPAGES = false; _hubViews[s.pid].mount(b);
      const ha = a.innerHTML, hb = b.innerHTML;
      out.detail.lens[k] = [ha.length, hb.length];
      out.detail.diffs[k] = diff(ha, hb);
      out.checks[k+'_same'] = ha === hb;
      out.checks[k+'_len'] = ha.length === hb.length && hb.length > s.min;
      const miss = s.parts.filter(function(t){return hb.indexOf(t) < 0});
      out.detail.parts[k] = miss;
      out.checks[k+'_parts'] = miss.length === 0;
    });

    // 内联事件引号必须还是单引号形式（字符串里 JS）
    const bm = document.createElement('div');
    _hubViews.feiyu_mood.mount(bm);
    out.checks.mood_js_quote = bm.innerHTML.indexOf("hubMoodOn(this.checked)") > 0;

    const bp = document.createElement('div');
    _hubViews.speak_up.mount(bp);
    out.checks.speak_nums = bp.querySelectorAll('input.pg-num').length === 1
                         && bp.querySelectorAll('input[type=checkbox]').length === 1;

    const bs = document.createElement('div');
    _hubViews.nekowhale_stickers.mount(bs);
    out.checks.sticker_thumbs = bs.querySelectorAll('.pg-thumbs').length === 1;

    const st = window.DFY && window.DFY.hubPagesStats;
    out.detail.stats = st ? JSON.parse(JSON.stringify(st)) : null;
    out.checks.stats_wired = !!st && st.mood >= 1 && st.speak >= 1 && st.soul >= 1 && st.think >= 1 && st.sticker >= 1;

    const HP = window.__dfyHubPages;
    window.__DFY_LEGACY_HUBPAGES = false;
    out.checks.legacy_switch = !!HP && !HP.legacyOn();
    out.ok = Object.keys(out.checks).every(function(k){return out.checks[k]});
  }catch(e){ out.err = String((e && e.stack) || e); }
  window.__hubpages = JSON.stringify(out);
  return window.__hubpages;
})()
"""


def _run_hubpagestest():
    import traceback as _tb30
    out = os.path.join(cache_dir, "_hubpagestest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_HUBPAGESTEST_JS)
        except Exception:
            res["error"] = _tb30.format_exc()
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


# ===== hub B站两页截图（DFY_HUBBILISHOT=1）=====
_HUBBILISHOT_JS = r"""
(async () => {
  try{
    openPluginHub('bili_pond');
    await new Promise(r=>setTimeout(r,400));
    hubShow('bili_pond');
  }catch(e){}
  return 'started';
})()
"""


def _run_hubbilishot():
    import traceback as _tb29
    out = os.path.join(cache_dir, "_hubbilishot.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["eval"] = window.evaluate_js(_HUBBILISHOT_JS)
            time.sleep(5.0)
            try:
                res["pond"] = window.evaluate_js(_HUBBILISHOT_READ1)
            except Exception:
                res["pond_error"] = _tb29.format_exc()
            try:
                h = _win_hwnd()
                if h:
                    p = os.path.join(cache_dir, "_shot_bilipond.png")
                    _grab_window(h).save(p, "PNG")
                    res["shot1"] = p
            except Exception:
                res["shot1_error"] = _tb29.format_exc()

            res["eval2"] = window.evaluate_js(_HUBBILISHOT_JS2)
            time.sleep(3.0)
            try:
                res["whale"] = window.evaluate_js(_HUBBILISHOT_READ2)
            except Exception:
                res["whale_error"] = _tb29.format_exc()
            try:
                h = _win_hwnd()
                if h:
                    p = os.path.join(cache_dir, "_shot_biliwhale.png")
                    _grab_window(h).save(p, "PNG")
                    res["shot2"] = p
            except Exception:
                res["shot2_error"] = _tb29.format_exc()
        except Exception:
            res["error"] = _tb29.format_exc()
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


# ===== hub B站两页外壳验收（DFY_HUBBILITEST=1）=====
_HUBBILITEST_JS = r"""
(function(){
  const out = {ok:false, err:'', checks:{}, detail:{}};
  const diff = function(a,b){
    if(a===b) return '';
    let i = 0; while(i<a.length && i<b.length && a[i]===b[i]) i++;
    return JSON.stringify({at:i, old:a.slice(Math.max(0,i-40), i+40), now:b.slice(Math.max(0,i-40), i+40)});
  };
  try{
    const H = window.__dfyHubBili;

    const a1 = document.createElement('div'), b1 = document.createElement('div');
    window.__DFY_LEGACY_HUBBILI = true;  _hubViews.bili_pond.mount(a1);
    window.__DFY_LEGACY_HUBBILI = false; _hubViews.bili_pond.mount(b1);
    const h1a = a1.innerHTML, h1b = b1.innerHTML;

    const a2 = document.createElement('div'), b2 = document.createElement('div');
    window.__DFY_LEGACY_HUBBILI = true;  _hubViews.bili_whale.mount(a2);
    window.__DFY_LEGACY_HUBBILI = false; _hubViews.bili_whale.mount(b2);
    const h2a = a2.innerHTML, h2b = b2.innerHTML;

    out.checks.pond_same = h1a === h1b;
    out.checks.whale_same = h2a === h2b;
    out.checks.pond_len = h1a.length === h1b.length && h1a.length > 1200;
    out.checks.whale_len = h2a.length === h2b.length && h2a.length > 1100;

    out.checks.pond_parts = ['运行环境','bBadge','扫码登录','bRunBtn','试运行（只看不改）','bKw','bMax','bProgBar',
                             '今日日报','鱼日记','封面墙','跨天记忆','鱼说','判重表','bView']
      .every(function(t){return h1b.indexOf(t) > 0});
    out.checks.pond_tabs = (h1b.match(/class="pg-tab( on)?"/g) || []).length === 6;
    out.checks.pond_js_quote = h1b.indexOf("hubBView('report',this)") > 0 && h1b.indexOf("hubBView('seen',this)") > 0;

    out.checks.whale_parts = ['wBadge','wStat','听私信','守评论','允许回复','只在作息窗口动','wPoll','wPerDay',
                              '开始监听','停止','扫一遍评论','看私信','wOut']
      .every(function(t){return h2b.indexOf(t) > 0});
    out.checks.whale_handlers = h2b.indexOf("hubWSet('listenDm',this.checked)") > 0
                                && h2b.indexOf("hubWNum('replyPerDay',this.value)") > 0;
    out.checks.whale_rows = (h2b.match(/class="pg-card"/g) || []).length === 2;

    const st = window.DFY && window.DFY.hubBiliStats;
    out.detail.stats = st ? JSON.parse(JSON.stringify(st)) : null;
    out.checks.stats_wired = !!st && st.pond >= 1 && st.whale >= 1;

    window.__DFY_LEGACY_HUBBILI = false;
    out.checks.legacy_switch = !H.legacyOn();
    out.detail.diffs = {pond:diff(h1a,h1b), whale:diff(h2a,h2b)};
    out.detail.lens = {pond:[h1a.length,h1b.length], whale:[h2a.length,h2b.length]};
    out.ok = Object.keys(out.checks).every(function(k){return out.checks[k]});
  }catch(e){ out.err = String((e && e.stack) || e); }
  window.__hubbili = JSON.stringify(out);
  return window.__hubbili;
})()
"""


def _run_hubbilitest():
    import traceback as _tb28
    out = os.path.join(cache_dir, "_hubbilitest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_HUBBILITEST_JS)
        except Exception:
            res["error"] = _tb28.format_exc()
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


# ===== hub 直播页截图（DFY_HUBLIVESHOT=1）=====
_HUBLIVESHOT_JS = r"""
(async () => {
  const out = {ok:false, err:''};
  try{
    openPluginHub('live_cast');
    await new Promise(r=>setTimeout(r,400));
    hubShow('live_cast');
  }catch(e){ out.err = String((e && e.stack) || e); }
  window.__hubliveshot = JSON.stringify(out);
  return 'started';
})()
"""


def _run_hubliveshot():
    import traceback as _tb27
    out = os.path.join(cache_dir, "_hubliveshot.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["eval"] = window.evaluate_js(_HUBLIVESHOT_JS)
            time.sleep(3.5)
            try:
                res["panel"] = window.evaluate_js(_HUBLIVESHOT_READ)
            except Exception:
                res["panel_error"] = _tb27.format_exc()
            try:
                h = _win_hwnd()
                if h:
                    p = os.path.join(cache_dir, "_shot_hublive.png")
                    _grab_window(h).save(p, "PNG")
                    res["shot"] = p
            except Exception:
                res["shot_error"] = _tb27.format_exc()
        except Exception:
            res["error"] = _tb27.format_exc()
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


# ===== hub 直播页外壳与文案验收（DFY_HUBLIVETEST=1）=====
_HUBLIVETEST_JS = r"""
(function(){
  const out = {ok:false, err:'', checks:{}, detail:{}};
  const diff = function(a,b){
    if(a===b) return '';
    let i = 0; while(i<a.length && i<b.length && a[i]===b[i]) i++;
    return JSON.stringify({at:i, old:a.slice(Math.max(0,i-40), i+40), now:b.slice(Math.max(0,i-40), i+40)});
  };
  try{
    const HL = window.__dfyHubLive;
    const s0 = window.DFY && window.DFY.hubLiveStats ? JSON.parse(JSON.stringify(window.DFY.hubLiveStats)) : null;

    // 1) 外壳：老模板 vs 模块，逐字
    const origVoices = hubLiveVoices;
    hubLiveVoices = function(){};                 // 别真去拉音色，只比 HTML
    const a = document.createElement('div'), b = document.createElement('div');
    window.__DFY_LEGACY_HUBLIVE = true;  _hubViews.live_cast.mount(a);
    window.__DFY_LEGACY_HUBLIVE = false; _hubViews.live_cast.mount(b);
    hubLiveVoices = origVoices;
    const ha = a.innerHTML, hb = b.innerHTML;
    out.checks.html_same = ha === hb;
    out.checks.html_len = ha.length === hb.length && ha.length > 2000;
    out.checks.html_parts = ['直播状态','lcBadge','lcStat','lcLine','lcSay','lcVoice','lcGapMin','lcGapMax','lcTitle','怎么真的开播','VB-CABLE']
      .every(function(t){return hb.indexOf(t) > 0});

    // 2) 状态文案：老逻辑内联 vs 模块
    const oldStat = function(s){
      const mm=Math.floor((s.seconds||0)/60), ss=(s.seconds||0)%60;
      return (s.running?'已播 ':'')+mm+' 分 '+(ss<10?'0':'')+ss+' 秒 · 已说 '+(s.lines||0)+' 句 · 队列 '+(s.queued||0);
    };
    const oldLine = function(s){ return s.text?('「'+s.text+'」'):'—'; };
    const oldBadge = function(s){ return s.running?'直播中':'未开播'; };
    const samples = [
      {running:false, seconds:0, lines:0, queued:0, text:''},
      {running:true, seconds:65, lines:12, queued:3, text:'大家好'},
      {running:true, seconds:3599, lines:1, queued:0, text:''},
      {running:false, seconds:9, lines:0, queued:0},
      {running:true, seconds:600, lines:0, queued:999, text:'「引号」测试'}
    ];
    const rows = samples.map(function(s){
      return {stat:[oldStat(s), HL.statText(s)], line:[oldLine(s), HL.lineText(s)], badge:[oldBadge(s), HL.badgeText(s)]};
    });
    out.checks.stat_same = rows.every(function(r){return r.stat[0] === r.stat[1]});
    out.checks.line_same = rows.every(function(r){return r.line[0] === r.line[1]});
    out.checks.badge_same = rows.every(function(r){return r.badge[0] === r.badge[1]});
    out.detail.rows = rows;

    // 3) 音色下拉：老 map vs 模块（带转义样本）
    const vs = [{id:'zh-CN-XiaoxiaoNeural',name:'晓晓'},{id:'a<&b',name:'带<尖>号'}];
    const oldOpt = vs.map(function(v){return '<option value="'+pgEsc(v.id)+'">'+pgEsc(v.name)+'</option>'}).join('');
    const newOpt = HL.voiceOptions(vs, pgEsc);
    out.checks.voices_same = oldOpt === newOpt;
    out.detail.voice_diff = diff(oldOpt, newOpt);

    const st = window.DFY && window.DFY.hubLiveStats ? window.DFY.hubLiveStats : null;
    out.detail.stats = {before:s0, after: st ? JSON.parse(JSON.stringify(st)) : null};
    out.checks.stats_wired = !!st && st.mounts >= 1 && st.stats >= 5 && st.voices >= 1;

    window.__DFY_LEGACY_HUBLIVE = false;
    out.checks.legacy_switch = !HL.legacyOn();
    out.detail.html_diff = diff(ha, hb);
    out.detail.html_len_pair = [ha.length, hb.length];
    out.ok = Object.keys(out.checks).every(function(k){return out.checks[k]});
  }catch(e){ out.err = String((e && e.stack) || e); }
  window.__hublive = JSON.stringify(out);
  return window.__hublive;
})()
"""


def _run_hublivetest():
    import traceback as _tb26
    out = os.path.join(cache_dir, "_hublivetest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_HUBLIVETEST_JS)
        except Exception:
            res["error"] = _tb26.format_exc()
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


_HUBBILISHOT_JS2 = r"""
(async () => {
  try{
    openPluginHub('bili_whale');
    await new Promise(r=>setTimeout(r,400));
    hubShow('bili_whale');
  }catch(e){}
  return 'started';
})()
"""


_HUBPAGESSHOT_READ = r"""
(function(){
  const out = {ok:false, cards:0, len:0, tabs:0, name:'', badge:'', view:''};
  try{
    const body = document.getElementById('hubBody');
    out.len = body ? body.innerHTML.length : 0;
    out.cards = body ? body.querySelectorAll('.pg-card').length : 0;
    out.tabs = body ? body.querySelectorAll('.pg-tab').length : 0;
    out.name = (document.querySelector('#hubName')||{}).textContent || '';
    const b = body ? body.querySelector('.pg-badge') : null;
    out.badge = b ? (b.textContent || '') : '';
    const v = body ? body.querySelector('.pg-view') : null;
    out.view = v ? String(v.textContent || '').slice(0, 50) : '';
    out.ok = out.cards >= 3 && out.len > 400;
  }catch(e){ out.err = String((e && e.message) || e); }
  return JSON.stringify(out);
})()
"""


_HUBBILISHOT_READ1 = r"""
(function(){
  const out = {ok:false, err:'', tab:'', cards:0, len:0, title:'', tabs:0, badge:'', stat:''};
  try{
    const body = document.getElementById('hubBody');
    out.len = body ? body.innerHTML.length : 0;
    out.cards = body ? body.querySelectorAll('.pg-card').length : 0;
    out.tabs = body ? body.querySelectorAll('.pg-tab').length : 0;
    out.tab = String(_hubPid || '');
    out.title = (document.querySelector('#hubName')||{}).textContent || '';
    out.badge = (document.getElementById('bBadge')||{}).textContent || '';
    out.stat = ((document.getElementById('bStat')||{}).textContent || '').slice(0, 60);
    out.ok = out.cards >= 2 && out.tabs === 6 && out.tab === 'bili_pond';
  }catch(e){ out.err = String((e && e.message) || e); }
  return JSON.stringify(out);
})()
"""


_HUBBILISHOT_READ2 = r"""
(function(){
  const out = {ok:false, err:'', tab:'', cards:0, len:0, chks:0, num:0, btns:0, badge:''};
  try{
    const body = document.getElementById('hubBody');
    out.len = body ? body.innerHTML.length : 0;
    out.cards = body ? body.querySelectorAll('.pg-card').length : 0;
    out.chks = body ? body.querySelectorAll('.pg-chk input[type=checkbox]').length : 0;
    out.num = body ? body.querySelectorAll('input.pg-num').length : 0;
    out.btns = body ? body.querySelectorAll('.pg-row button.opt').length : 0;
    out.tab = String(_hubPid || '');
    out.badge = (document.getElementById('wBadge')||{}).textContent || '';
    out.ok = out.cards === 2 && out.chks === 4 && out.num === 2 && out.btns === 4 && out.tab === 'bili_whale';
  }catch(e){ out.err = String((e && e.message) || e); }
  return JSON.stringify(out);
})()
"""


_HUBLIVESHOT_READ = r"""
(function(){
  const out = {ok:false, err:'', tab:'', cards:0, len:0, title:'', badge:'', stat:'', line:'', voices:0};
  try{
    const body = document.getElementById('hubBody');
    out.len = body ? body.innerHTML.length : 0;
    out.cards = body ? body.querySelectorAll('.pg-card').length : 0;
    out.tab = String(_hubPid || '');
    out.title = (document.querySelector('#hubName')||{}).textContent || '';
    out.badge = (document.getElementById('lcBadge')||{}).textContent || '';
    out.stat = (document.getElementById('lcStat')||{}).textContent || '';
    out.line = (document.getElementById('lcLine')||{}).textContent || '';
    out.voices = document.querySelectorAll('#lcVoice option').length;
    out.ok = out.cards >= 4 && out.len > 2000 && out.tab === 'live_cast';
  }catch(e){ out.err = String((e && e.message) || e); }
  return JSON.stringify(out);
})()
"""

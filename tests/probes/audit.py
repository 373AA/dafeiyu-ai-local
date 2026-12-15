# -*- coding: utf-8 -*-
# 从 大肥鱼AI.py 迁出的验收探针（A 包，2026-12-15）。
# 本文件由 dfy_probes.load() exec 进主模块命名空间，因此可直接用主程序里的
# 业务函数、os、路径变量；改名或删函数前先确认没有探针在用。

_SELFTEST_JS = r"""
(() => {
  const q = id => document.getElementById(id);
  const info = id => { const e = q(id); if(!e) return null;
    const s = getComputedStyle(e), r = e.getBoundingClientRect();
    return {w: Math.round(r.width), h: Math.round(r.height),
            bg: s.backgroundColor, color: s.color, vis: s.display !== 'none'}; };
  const imgs = [...document.querySelectorAll('img')].map(i => ({src: (i.currentSrc||i.src||'').split('/').pop(), ok: i.naturalWidth > 0}));
  return JSON.stringify({
    ready: document.readyState,
    bodyLen: document.body ? document.body.innerHTML.length : -1,
    title: document.title,
    pywebview: typeof window.pywebview,
    apiCount: (window.pywebview && window.pywebview.api) ? Object.keys(window.pywebview.api).length : 0,
    theme: document.documentElement.getAttribute('data-theme'),
    bodyBg: getComputedStyle(document.body).backgroundColor,
    // 文本能否选中：body 应为 none（界面），.msgs/气泡应为 text（聊天内容）
    selBody: getComputedStyle(document.body).userSelect || getComputedStyle(document.body).webkitUserSelect,
    selMsgs: q('msgs') ? (getComputedStyle(q('msgs')).userSelect || getComputedStyle(q('msgs')).webkitUserSelect) : null,
    selBubble: document.querySelector('.abubble') ? (getComputedStyle(document.querySelector('.abubble')).userSelect || getComputedStyle(document.querySelector('.abubble')).webkitUserSelect) : null,
    selInput: q('input') ? (getComputedStyle(q('input')).userSelect || getComputedStyle(q('input')).webkitUserSelect) : null,
    sidebar: info('sidebar'), header: info('header') , msgs: info('msgs'),
    input: info('input'), sendBtn: info('sendBtn'), emptyState: info('emptyState'),
    chatCount: (typeof chats !== 'undefined' && chats) ? chats.length : null,
    msgCount: q('msgs') ? q('msgs').children.length : null,
    imgOk: imgs.filter(i => i.ok).length, imgTotal: imgs.length,
    imgs: imgs.slice(0, 6),
    hub: !!q('pluginHub'), hubNav: q('hubNav') ? q('hubNav').children.length : -1,
    dock: q('pluginDockRow') ? q('pluginDockRow').children.length : -1,
    hubViews: (typeof _hubViews !== 'undefined' && _hubViews) ? Object.keys(_hubViews).length : -1,
    text: (document.body ? document.body.innerText : '').replace(/\s+/g, ' ').slice(0, 200)
  });
})()
"""


_CHATTEST_JS = r"""
(() => {
  window.__chattest = {done:false, stage:'kick'};
  (async () => {
    const st = window.__chattest;
    try{
      try{ closePluginHub && closePluginHub(); }catch(_){}
      // 包一层 fetch，记录这一轮到底有没有发出请求、发了多大
      const _of = window.fetch;
      st.reqLen = -1;
      window.fetch = function(u, opt){
        try{
          const b = opt && opt.body ? String(opt.body) : '';
          st.reqUrl = String(u).slice(-30);
          st.reqLen = b.length;
          const j = b ? JSON.parse(b) : null;
          if (j){ st.reqModel = j.model; st.reqMsgs = (j.messages||[]).length; st.reqOpts = j.options; }
        }catch(_){}
        return _of.apply(this, arguments);
      };
      const inp = document.getElementById('input');
      inp.value = '今天加班到十点，好累啊';
      send();                                   // 不 await：要边等边看进度，模型慢时不能假死
      st.stage = 'sending';
      let last = {};
      for (let i = 0; i < 240; i++){            // 最多等 180 秒
        await new Promise(r => setTimeout(r, 750));
        last = msgs[msgs.length-1] || {};
        st.partial = (last.content || '').slice(-60);
        st.pending = !!last.pending;
        if (!busy && !last.pending && (last.content || '')){ st.stage = 'finished'; break; }
      }
      await new Promise(r => setTimeout(r, 4000));   // 等异步补图
      last = msgs[msgs.length-1] || {};
      st.content = (last.content || '').slice(0, 100);
      st.sticker = last.sticker || '';
      st.model = MODEL;
      st.saved = await window.pywebview.api.save_setting('model', MODEL);
      st.readback = await window.pywebview.api.load_setting('model');
      // 时间标记：验证新消息带 ts、送进模型的历史真的带了 [时间] 前缀
      st.ts = [msgs[msgs.length-2] && msgs[msgs.length-2].ts, last.ts];
      st.hist = buildHistMsgs().slice(-3);
      st.ui = [...document.querySelectorAll('.msg-time')].map(e => e.textContent).slice(-3);
      st.done = true;
    }catch(e){ st.err = String(e); st.done = true; }
    try{ window.pywebview.api.selftest_report(JSON.stringify(st)); }catch(_){}
  })();
})();
"""


_TIMETEST_JS = r"""
(() => {
  // 纯前端验证：塞一段带时间戳的假对话，不调用模型
  window.__timetest = {done:false};
  (async () => {
    const st = window.__timetest;
    try{
      try{ closePluginHub && closePluginHub(); }catch(_){}
      const now = Date.now(), M = 60000, H = 3600000;
      msgs = [
        {role:'user', content:'我睡不着，心里有点乱', ts: now - 13*H},
        {role:'assistant', content:'那我陪你一会儿，别一个人扛。', ts: now - 13*H + M},
        {role:'user', content:'谢谢你啊，跟我说说话就好多了', ts: now - 13*H + 5*M},
        {role:'assistant', content:'嗯，我一直都在。', ts: now - 13*H + 6*M},
        {role:'user', content:'那我去睡啦，晚安', ts: now - 12.7*H},
        {role:'assistant', content:'晚安，好好睡。', ts: now - 12.7*H + 40000},
        {role:'user', content:'昨晚没睡好，现在脑子有点糊', ts: now - 4*M},
        {role:'assistant', content:'那今天别硬撑，中午补个觉。', ts: now - 3*M}
      ];
      render();
      st.hist = buildHistMsgs().map(m => m.role + ': ' + m.content);
      st.ui = [...document.querySelectorAll('.msg-time')].map(e => e.textContent);
      st.histLen = buildHistMsgs().length;
      st.done = true;
    }catch(e){ st.err = String(e); st.done = true; }
  })();
})();
"""


def _run_selftest():
    """仅调试用：DFY_SELFTEST=1 时，加载完成后把页面真实状态写到 _selftest.json 并退出。"""
    import traceback as _tb
    out = os.path.join(cache_dir, "_selftest.json")
    def _worker():
        time.sleep(3.0)
        data = {}
        box = {}
        def _call():
            try:
                box["v"] = window.evaluate_js(_SELFTEST_JS)
            except Exception:
                box["e"] = _tb.format_exc()
        t = threading.Thread(target=_call, daemon=True)
        t.start()
        t.join(12)
        if "v" in box:
            data["eval"] = box["v"]
        elif "e" in box:
            data["eval_error"] = box["e"]
        else:
            data["eval_error"] = "evaluate_js 超时（12s 未返回）"

        # 真实发一句话，看表情包会不会挂上（仅 DFY_CHATTEST=1）
        if os.environ.get("DFY_CHATTEST") == "1":
            try:
                _SELFTEST_EVT.clear()
                _SELFTEST_BOX["data"] = None
                window.evaluate_js(_CHATTEST_JS)
                if not _SELFTEST_EVT.wait(280):
                    data["chattest"] = _SELFTEST_BOX["data"] or "超时"
                else:
                    data["chattest"] = _SELFTEST_BOX["data"]
            except Exception:
                data["chattest_error"] = _tb.format_exc()

        # 时间标记渲染验证（仅 DFY_TIMETEST=1）：塞假对话，不碰模型
        if os.environ.get("DFY_TIMETEST") == "1":
            try:
                window.evaluate_js(_TIMETEST_JS)
                time.sleep(2.5)
                data["timetest"] = window.evaluate_js("JSON.stringify(window.__timetest||{})")
            except Exception:
                data["timetest_error"] = _tb.format_exc()

        # 逐个插件页面真实渲染（仅 DFY_HUBTEST=1 时跑，用来验证插件中心）
        if os.environ.get("DFY_HUBTEST") == "1":
            try:
                window.evaluate_js(_HUBTEST_JS)
                for _i in range(90):
                    time.sleep(1)
                    got = None
                    try:
                        got = window.evaluate_js("JSON.stringify(window.__hubtest||{})")
                    except Exception:
                        pass
                    if got and '"done":true' in got:
                        data["hubtest"] = got
                        break
                else:
                    data["hubtest"] = got or "超时"
            except Exception as _e:
                data["hubtest_error"] = _tb.format_exc()

        # 安装版插件市场链路（仅 DFY_MARKETTEST=1）：验证 embedded 入口 + 内嵌市场可用
        if os.environ.get("DFY_MARKETTEST") == "1":
            try:
                window.evaluate_js(_MARKETTEST_JS)
                got = None
                for _i in range(60):
                    time.sleep(1)
                    try:
                        got = window.evaluate_js("JSON.stringify(window.__mkttest||{})")
                    except Exception:
                        pass
                    if got and '"done":true' in got:
                        data["markettest"] = got
                        break
                else:
                    data["markettest"] = got or "超时"
            except Exception as _e:
                data["markettest_error"] = _tb.format_exc()

        # 用户发表情包：打开面板截图；DFY_EMJCLICK=1 时再点一张发出去
        if os.environ.get("DFY_EMJTEST") == "1":
            try:
                window.evaluate_js("try{closePluginHub()}catch(e){}")
                window.evaluate_js("toggleEmojiPanel(true)")
                _st = {}
                for _i in range(30):                      # 最多等 12s，等首屏图下下来
                    time.sleep(0.4)
                    try:
                        _st = json.loads(window.evaluate_js(
                            "JSON.stringify({on:EMJ.on,emo:EMJ.emo,total:EMJ.total,off:EMJ.off,"
                            "cells:document.querySelectorAll('#emjGrid .emj-cell').length,"
                            "imgs:document.querySelectorAll('#emjGrid img').length,"
                            "tabs:document.querySelectorAll('.emj-tab').length,"
                            "info:(document.getElementById('emjInfo')||{}).textContent})") or "{}")
                    except Exception:
                        _st = {}
                    if _st.get("imgs", 0) >= 10:
                        break
                data["emj_panel"] = _st
                _img = _grab_window(_win_hwnd())
                _p1 = os.path.join(cache_dir, "_emj_panel.png")
                _img.save(_p1, "PNG")
                data["emj_panel_shot"] = _p1
                if os.environ.get("DFY_EMJCLICK") == "1":
                    window.evaluate_js("document.querySelector('#emjGrid .emj-cell').click()")
                    time.sleep(25.0)
                    data["emj_after"] = window.evaluate_js(
                        "JSON.stringify(msgs.slice(-3).map(function(m){return {r:m.role,c:(m.content||'').slice(0,60),"
                        "s:(m.sticker||'').slice(-24),n:m.stickerName||''}}))")
                    _img2 = _grab_window(_win_hwnd())
                    _p2 = os.path.join(cache_dir, "_emj_sent.png")
                    _img2.save(_p2, "PNG")
                    data["emj_sent_shot"] = _p2
            except Exception:
                data["emj_error"] = _tb.format_exc()

        # 截图（仅 DFY_SHOT=插件id 时跑，用来核对界面）
        _shot = os.environ.get("DFY_SHOT")
        if _shot:
            try:
                _pid = "" if _shot == "1" else _shot
                # 聊天测试时截的是对话界面，不能再把插件中心弹出来
                if os.environ.get("DFY_CHATTEST") != "1" and os.environ.get("DFY_TIMETEST") != "1":
                    window.evaluate_js("openPluginHub(%s)" % json.dumps(_pid, ensure_ascii=False))
                else:
                    window.evaluate_js("try{closePluginHub()}catch(e){}")
                try:
                    _h0 = int(window.hwnd)
                    ctypes.windll.user32.ShowWindow(_h0, 9)          # SW_RESTORE
                    ctypes.windll.user32.SetForegroundWindow(_h0)     # 抢到最前
                    ctypes.windll.user32.BringWindowToTop(_h0)
                except Exception:
                    pass
                time.sleep(3.2)
                _img = _grab_window(_win_hwnd())
                _p = os.path.join(cache_dir, "_hub_shot.png")
                _img.save(_p, "PNG")
                data["shot"] = _p
            except Exception:
                data["shot_error"] = _tb.format_exc()

        try:
            with open(out, "w", encoding="utf-8") as f:
                f.write(json.dumps(data, ensure_ascii=False, indent=2))
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)
    threading.Thread(target=_worker, daemon=True).start()


# ===== 两个老 bug 的修复验收（DFY_BUGFIXTEST=1）=====
_BUGFIXTEST_JS = r"""
(function(){
  const out = {ok:false, err:'', checks:{}, detail:{}};
  const cnt = function(s,sub){ return (String(s||'').split(sub).length - 1); };
  try{
    // ---- 1) _catZh 现在能收显式分类池 ----
    const POOL_A = [{id:'video',zh:'视频'},{id:'tool'}];
    const POOL_B = [{id:'zzz',zh:'中文分类'}];
    out.detail.catzh = {
      hit:      _catZh('video', POOL_A),
      noZh:     _catZh('tool', POOL_A),
      unknown:  _catZh('nope', POOL_A),
      arr:      _catZh(['video','tool'], POOL_A),
      empty:    _catZh('', POOL_A),
      emptyArr: _catZh([], POOL_A)
    };
    out.checks.catzh_hit     = _catZh('video', POOL_A) === '视频';
    out.checks.catzh_nozh    = _catZh('tool', POOL_A) === 'tool';
    out.checks.catzh_unknown = _catZh('nope', POOL_A) === 'nope';
    out.checks.catzh_arr     = _catZh(['video','tool'], POOL_A) === '视频 / tool';
    out.checks.catzh_empty   = _catZh('', POOL_A) === '未分类';
    out.checks.catzh_emptyArr= _catZh([], POOL_A) === '未分类';

    // ---- 2) 不传池子时仍回落到老 hub 市场那份 _mk.cats（不破坏老调用方）----
    const _mkSave = (_mk.cats||[]).slice();
    _mk.cats = [{id:'legacycat',zh:'老分类'}];
    out.checks.catzh_default_pool = _catZh('legacycat') === '老分类';
    _mk.cats = _mkSave;

    // ---- 3) 插件市场页（DSH）的 host.catZh 现在读 _dfMk.cats ----
    const _dfSave = (_dfMk.cats||[]).slice();
    _dfMk.cats = POOL_B.slice();
    out.checks.host_catzh = _plugHost().catZh('zzz') === '中文分类';
    // 两条渲染路径（模块 / 老）都要能显示中文
    window.__DFY_LEGACY_PLUGINS = true;
    const oldCard = _dfMkCard({name:'x', category:'zzz'});
    window.__DFY_LEGACY_PLUGINS = false;
    const newCard = _dfMkCard({name:'x', category:'zzz'});
    out.detail.cardTag = {old: (oldCard.innerHTML.match(/mk-tag">([^<]*)</)||[])[1] || '',
                          now: (newCard.innerHTML.match(/mk-tag">([^<]*)</)||[])[1] || ''};
    out.checks.card_old_zh = out.detail.cardTag.old === '中文分类';
    out.checks.card_new_zh = out.detail.cardTag.now === '中文分类';
    _dfMk.cats = _dfSave;

    // ---- 4) max_steps 提示不叠加（模块路径 / 老路径各测一遍）----
    const runDone = function(legacy, preContent){
      const ai = {role:'assistant', content:(preContent||''), pending:true, ts:Date.now()};
      window.__DFY_LEGACY_AGEV = legacy;
      _agCur = ai;
      window.__dfyOnAgent('done', {stopped:'max_steps'});
      window.__dfyOnAgent('done', {stopped:'max_steps'});
      _agCur = null;
      window.__DFY_LEGACY_AGEV = false;
      return ai.content;
    };
    const modTwice = runDone(false,'');
    const legTwice = runDone(true,'');
    out.detail.maxsteps = {mod:modTwice, leg:legTwice};
    out.checks.maxsteps_mod_once = cnt(modTwice,'步数上限') === 1;
    out.checks.maxsteps_leg_once = cnt(legTwice,'步数上限') === 1;

    // 前端 pump 的「4 步上限」文案已经在了，就不该再叠一条
    const pumpPre = '（工具调用到了 4 步上限，先停在这里。要接着做就跟我说一声。）';
    const modAfterPump = runDone(false, pumpPre);
    const legAfterPump = runDone(true, pumpPre);
    out.checks.maxsteps_no_double_mod = cnt(modAfterPump,'步数上限') === 0 && cnt(modAfterPump,'步上限') === 1;
    out.checks.maxsteps_no_double_leg = cnt(legAfterPump,'步数上限') === 0 && cnt(legAfterPump,'步上限') === 1;

    // 正常结束（没撞上限）不该加任何提示
    const aiOk = {role:'assistant', content:'好的', pending:true, ts:Date.now()};
    _agCur = aiOk; window.__dfyOnAgent('done', {}); _agCur = null;
    out.checks.normal_no_hint = aiOk.content === '好的';

    out.ok = Object.keys(out.checks).every(function(k){return out.checks[k]});
  }catch(e){ out.err = String((e && e.stack) || e); }
  window.__bugfix = JSON.stringify(out);
  return window.__bugfix;
})()
"""


def _run_bugfixtest():
    import traceback as _tb35
    out = os.path.join(cache_dir, "_bugfixtest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_BUGFIXTEST_JS)
        except Exception:
            res["error"] = _tb35.format_exc()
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


# ===== 审计面板 / 策略取数搬家验收（DFY_AUDITTEST=1）=====
# 对拍方式：同一个函数切两次开关（__DFY_LEGACY_AUDIT=true 走老代码 / false 走模块），
# 比 argsText 的返回值、比 renderAll 产出的 stat/list 两段 innerHTML 是否逐字相同。
_AUDITTEST_JS = r"""
(function(){
  const out={checks:{},detail:{}};
  const w=window;
  try{
    const M=w.__dfyAudit;
    out.checks.facade=!!(M&&M.version==='0.1.0');
    out.checks.facade_fns=!!(M&&typeof M.argsText==='function'&&typeof M.renderAll==='function'&&typeof M.readPolicy==='function');

    // 1) argsText 对拍（含空、非对象、超长、空白、null 值）
    const long='x'.repeat(90);
    const cases=[null,undefined,'str',{}, {a:1,b:null,c:undefined,d:true}, {p:'G:\\a.txt',q:long,r:'  空格  '}, {arr:[1,2]}, {'怪 key':'v'}];
    let argsAll=true; const argsD=[];
    cases.forEach(function(c,i){
      w.__DFY_LEGACY_AUDIT=true;  const a=_auditArgs(c);
      w.__DFY_LEGACY_AUDIT=false; const b=_auditArgs(c);
      if(a!==b) argsAll=false;
      argsD.push({i:i,same:a===b,len:[a.length,b.length]});
    });
    out.checks.args_same=argsAll; out.detail.args=argsD;
    out.checks.args_trunc=((function(){ w.__DFY_LEGACY_AUDIT=false; return _auditArgs({q:long}); })()).indexOf('…')>0;

    // 2) 渲染对拍：同一批行 × 三组筛选条件
    const rows=[
      {ts:'2026-12-12T10:00:01',tool:'read_file',src:'agent',ok:true,ms:12,chars:340,args:{path:'G:\\a.txt'}},
      {ts:'2026-12-12T10:00:05',tool:'run_python',src:'legacy-pump',ok:false,ms:2300,chars:0,args:{code:'print(1)'},error:'boom <x>'},
      {ts:'2026-12-12T10:00:09',tool:'read_file',src:'agent',ok:true,ms:5,chars:100,args:{}},
      {ts:'',tool:'',src:'',ok:false,ms:0,chars:0},
      {tool:'no_ts',args:{k:'v'}},
      {ts:'2026-12-12T10:00:20',tool:'read_file',src:'agent',ok:true,ms:1,chars:2,args:{q:long}}
    ];
    _auditRows=rows;
    const statEl=document.getElementById('auditStat'), listEl=document.getElementById('auditList');
    const srcEl=document.getElementById('auditSrc'), cntEl=document.getElementById('auditCount');
    out.checks.dom_ready=!!(statEl&&listEl&&srcEl&&cntEl);
    const combos=[['',50],['agent',20],['legacy-pump',200],['',20]];
    let statAll=true, listAll=true; const comboD=[];
    combos.forEach(function(c){
      srcEl.value=c[0]; cntEl.value=String(c[1]);
      w.__DFY_LEGACY_AUDIT=true;  _auditRender(); const s1=statEl.innerHTML, l1=listEl.innerHTML;
      w.__DFY_LEGACY_AUDIT=false; _auditRender(); const s2=statEl.innerHTML, l2=listEl.innerHTML;
      const ss=(s1===s2), ls=(l1===l2);
      if(!ss) statAll=false;
      if(!ls) listAll=false;
      comboD.push({src:c[0],count:c[1],stat_same:ss,list_same:ls,len:[l1.length,l2.length]});
    });
    out.checks.stat_same=statAll;
    out.checks.list_same=listAll;
    out.detail.combos=comboD;

    // 2b) 筛选真的生效（两个控件都是 select，只认存在的 option 值）
    srcEl.value=''; cntEl.value='50'; w.__DFY_LEGACY_AUDIT=false; _auditRender();
    const allHtml=listEl.innerHTML;
    srcEl.value='agent'; _auditRender();
    const agentHtml=listEl.innerHTML;
    out.checks.filter_narrows=(agentHtml.length<allHtml.length)&&(agentHtml.indexOf('run_python')<0)&&(allHtml.indexOf('run_python')>=0);

    // 2c) 条数上限真的截断（25 行取 20 条 → 20 个行容器）
    const many=[]; for(let i=0;i<25;i++) many.push({ts:'2026-12-12T11:00:00',tool:'t'+i,src:'agent',ok:true,ms:1,chars:1,args:{}});
    _auditRows=many; srcEl.value=''; cntEl.value='20';
    w.__DFY_LEGACY_AUDIT=false; _auditRender();
    const c20=(listEl.innerHTML.match(/border-bottom/g)||[]).length;
    w.__DFY_LEGACY_AUDIT=true; _auditRender();
    const c20b=(listEl.innerHTML.match(/border-bottom/g)||[]).length;
    out.checks.count_cut=(c20===20&&c20b===20);

    // 3) 空列表文案
    _auditRows=[];
    w.__DFY_LEGACY_AUDIT=true;  _auditRender(); const e1=listEl.innerHTML;
    w.__DFY_LEGACY_AUDIT=false; _auditRender(); const e2=listEl.innerHTML;
    out.checks.empty_same=(e1===e2);
    out.checks.empty_text=e2.indexOf('没有匹配的记录')>0;

    // 4) 转义：双引号必须变 &quot;（模块 esc 与 escHtml 一致）
    out.checks.esc_quote=(M.esc('a"b<c>d&e')==='a&quot;b&lt;c&gt;d&amp;e');

    // 5) 汇总按全量算，不被筛选带偏
    _auditRows=rows;
    srcEl.value='agent'; cntEl.value='2';
    w.__DFY_LEGACY_AUDIT=false; _auditRender();
    out.checks.summary_uses_all=(statEl.innerHTML.indexOf('6')>=0);

    // 收尾：恢复现场
    _auditRows=[];
    srcEl.value=''; cntEl.value='50';
    try{ delete w.__DFY_LEGACY_AUDIT; }catch(e){ w.__DFY_LEGACY_AUDIT=false; }
    const bad=Object.keys(out.checks).filter(function(k){return !out.checks[k]});
    out.fail=bad; out.pass=Object.keys(out.checks).length-bad.length;
  }catch(e){ out.err=String(e); }
  return JSON.stringify(out);
})()
"""


def _run_audittest():
    import traceback as _tb37
    out = os.path.join(cache_dir, "_audittest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_AUDITTEST_JS)
        except Exception:
            res["error"] = _tb37.format_exc()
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


# ===== 审计页外观截图（DFY_AUDITSHOT=1）=====
# 只是把「设置 → 工具」页打开截一张，确认模块渲染在真实页面里不炸。
_AUDITSHOT_JS = r"""
(function(){
  try{ openSettings(); }catch(e){}
  setTimeout(function(){ try{ switchTab('tools'); }catch(e){} }, 400);
  return 'ok';
})()
"""


def _run_auditshot():
    import traceback as _tb38
    shot = os.path.join(cache_dir, "_shot_audit_page.png")
    out = os.path.join(cache_dir, "_auditshot.json")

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
            res["eval"] = window.evaluate_js(_AUDITSHOT_JS)
        except Exception:
            res["eval_error"] = _tb38.format_exc()
        time.sleep(6.5)
        try:
            h = _win_hwnd()
            if h:
                _grab_window(h).save(shot, "PNG")
                res["shot"] = shot
            else:
                res["shot_error"] = "no hwnd"
        except Exception:
            res["shot_error"] = _tb38.format_exc()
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


# ===== 推送出口自检（DFY_PUSHAUDIT=1）=====
# 四个通道各推一次，看计数有没有涨、boot 那条 JS 有没有真的跑起来。
def _run_pushaudit():
    import traceback as _tb50
    out = os.path.join(cache_dir, "_pushaudit.json")

    def _run():
        time.sleep(1.5)
        res = {}
        try:
            snap = _dfy_ui_push.snapshot if _dfy_ui_push else (lambda: {})
            res["before"] = snap()
            _push_engine_event("audit", "probe")
            try:
                _push_event("audit", {"n": 1})
                res["plugin_called"] = True
            except Exception as _e:
                res["plugin_called"] = repr(_e)[:200]
            _agent_push("meta", {"probe": True})
            _ui_push("boot", "window.__pushprobe='boot-ok';")
            time.sleep(0.4)
            res["after"] = snap()
            res["summary"] = _dfy_ui_push.summary() if _dfy_ui_push else ""
            res["failing"] = _dfy_ui_push.failing() if _dfy_ui_push else []
            res["page"] = window.evaluate_js("String(window.__pushprobe||'')")
            res["agent_kinds"] = dict(_AGENT_PUSH_STATS.get("kinds") or {})
            res["log_exists"] = os.path.isfile(_push_log_path() or "")
        except Exception:
            res["error"] = _tb50.format_exc()[:1200]
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        if os.environ.get("DFY_EVALKEEP") == "1":
            return
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    try:
        window.events.loaded += lambda: threading.Thread(target=_run, daemon=True).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _run()), daemon=True).start()


def _run_toolpolicytest():
    import traceback as _tb36
    out = os.path.join(cache_dir, "_toolpolicytest.json")
    pol = os.path.join(DATA_DIR, "tools_policy.json")

    def _read_pol():
        try:
            with open(pol, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as _e:
            return {"_err": repr(_e)}

    def _jsj(s):
        try:
            return json.loads(s or "{}")
        except Exception:
            return {}

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["open"] = window.evaluate_js(_TP_JS_OPEN)
            time.sleep(1.8)
            res["read_mod"] = window.evaluate_js(_TP_JS_READ)
            res["file_before"] = _read_pol()

            res["legacy"] = window.evaluate_js(_TP_JS_LEGACY)
            time.sleep(1.8)
            res["read_legacy"] = window.evaluate_js(_TP_JS_READ)

            res["set_ask"] = window.evaluate_js(_TP_JS_SET.replace("__V__", "ask"))
            time.sleep(1.8)
            res["file_ask"] = _read_pol()
            res["read_after_ask"] = window.evaluate_js(_TP_JS_READ)

            res["set_auto"] = window.evaluate_js(_TP_JS_SET.replace("__V__", "auto"))
            time.sleep(1.8)
            res["file_auto"] = _read_pol()
            res["read_after_auto"] = window.evaluate_js(_TP_JS_READ)

            o = _jsj(res["open"])
            rm = _jsj(res["read_mod"])
            rl = _jsj(res["read_legacy"])
            ra = _jsj(res["read_after_ask"])
            rz = _jsj(res["read_after_auto"])
            c = {}
            c["sel_exists"] = bool(o.get("sel"))
            c["opts_three"] = o.get("opts") == ["auto", "ask", "deny"]
            c["page_visible"] = bool(o.get("page"))
            c["mod_value_auto"] = rm.get("value") == "auto"
            c["mod_not_legacy"] = rm.get("legacyFlag") is False
            c["legacy_switched"] = _jsj(res["legacy"]).get("legacyFlag") is True
            c["legacy_value_auto"] = rl.get("value") == "auto"
            c["file_before_auto"] = res["file_before"].get("policy") == "auto"
            c["file_after_ask"] = res["file_ask"].get("policy") == "ask"
            c["ui_after_ask"] = ra.get("value") == "ask"
            c["note_after_ask"] = "已保存" in (ra.get("note") or "")
            c["file_after_auto"] = res["file_auto"].get("policy") == "auto"
            c["ui_after_auto"] = rz.get("value") == "auto"
            res["checks"] = c
            res["pass"] = sum(1 for v in c.values() if v)
            res["fail"] = [k for k, v in c.items() if not v]
        except Exception:
            res["error"] = _tb36.format_exc()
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


# ===== 设置面板验收：打开「工具审计」页，抓 DOM + 截图（DFY_AUDITPANEL=1）=====
# 验三件事：tab 能切过去、列表真读到了记录、汇总行不是空的。
_AUDITPANEL_JS = r"""
(async () => {
  const out = {ok:false, err:'', tabOn:false, rows:0, stat:'', tools:[], text:'',
               hasStatsApi:false, summaryTotal:'', pagingTxt:'0'};
  try{
    if(typeof openSettings !== 'function') throw new Error('没有 openSettings');
    openSettings();
    await new Promise(r=>setTimeout(r,500));
    switchTab('tools');
    await new Promise(r=>setTimeout(r,1200));
    const page = document.getElementById('page-tools');
    out.tabOn = !!page && page.style.display !== 'none';
    out.rows = document.querySelectorAll('#auditList > div').length;
    out.stat = (document.getElementById('auditStat')||{}).innerText || '';
    out.tools = Array.from(document.querySelectorAll('#auditList b')).map(e=>e.innerText);
    out.text = (document.getElementById('auditList')||{}).innerText || '';
    // 读侧验收：标题的总数必须来自后端全量统计，不是手上这几百条
    out.hasStatsApi = !!(window.pywebview && window.pywebview.api &&
                         typeof window.pywebview.api.audit_stats === 'function');
    const m = out.stat.match(/今天共\s*(\d+)\s*次工具调用/);
    out.summaryTotal = m ? m[1] : '';
    out.pagingTxt = /列表仅列最近/.test(out.stat) ? '1' : '0';
    // 纯函数验收：全量 900 > 手上 1 条时，标题必须是 900 且带「列表仅列最近」
    try{
      const M=window.__dfyAudit;
      const h=M?M.summaryHtml([{tool:'x',ok:true,ms:1,args:{}}],{calls:900}):'';
      out.totalTag = /列表仅列最近/.test(h) ? '1' : '0';
      out.totalNum = (h.match(/今天共 <b>(\d+)<\/b>/)||[])[1] || '';
      const h2=M?M.listHtml([{tool:'y',ok:false,ms:0,args:{}}],{count:10}):'';
      out.notRunTag = /未执行/.test(h2) ? '1' : '0';
      // 审批依据：extra.rule 要真的渲染成「依据：untrusted（…）」
      const h3=M?M.listHtml([{tool:'z',ok:false,ms:0,args:{},error:'被拒',extra:{rule:'untrusted',why:'策略 ask 且不在 trusted 里'}}],{count:10}):'';
      out.whyTag = /依据：untrusted（策略 ask 且不在 trusted 里）/.test(h3) ? '1' : '0';
      // 没有 extra 的老记录不能凭空多出一行
      out.whyTagOld = /依据：/.test(h2) ? '0' : '1';
    }catch(e){ out.totalTag='0'; out.totalNum=''; out.notRunTag='0'; out.whyTag='0'; out.whyTagOld='0'; }
    out.ok = out.tabOn && out.rows > 0 && out.hasStatsApi && !!out.summaryTotal
             && out.totalTag==='1' && out.totalNum==='900' && out.notRunTag==='1'
             && out.whyTag==='1' && out.whyTagOld==='1';
  }catch(e){ out.err = String(e && e.message || e); }
  window.__auditpanel = out;
  return JSON.stringify({ok:out.ok, rows:out.rows, tabOn:out.tabOn,
                         hasStatsApi:out.hasStatsApi, summaryTotal:out.summaryTotal,
                         whyTag:out.whyTag, whyTagOld:out.whyTagOld, err:out.err});
})()
"""


def _run_auditpanel():
    import traceback as _tb2
    out = os.path.join(cache_dir, "_auditpanel.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["eval"] = window.evaluate_js(_AUDITPANEL_JS)
            time.sleep(2.0)
            try:
                res["panel"] = window.evaluate_js("JSON.stringify(window.__auditpanel||{})")
            except Exception:
                res["panel_error"] = "取不到 __auditpanel"
            try:
                h = _win_hwnd()
                if h:
                    p = os.path.join(cache_dir, "_shot_auditpanel.png")
                    _grab_window(h).save(p, "PNG")
                    res["shot"] = p
            except Exception:
                res["shot_error"] = _tb2.format_exc()
        except Exception:
            res["error"] = _tb2.format_exc()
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


_TP_JS_OPEN = r"""
(function(){
  const r={ok:true};
  try{
    try{ window.__DFY_LEGACY_SETTINGS=false; }catch(e){}
    openSettings();
    switchTab('tools');
    r.sel=!!document.getElementById('toolPolicySel');
    r.opts=Array.prototype.map.call(document.querySelectorAll('#toolPolicySel option'),function(o){return o.value});
    r.page=(document.getElementById('page-tools')||{style:{}}).style.display!=='none';
    r.legacyFlag=!!(window.__dfySettings&&window.__dfySettings.legacyOn());
  }catch(e){r.ok=false;r.err=String(e)}
  return JSON.stringify(r);
})()
"""


_TP_JS_READ = r"""
(function(){
  const sel=document.getElementById('toolPolicySel');
  const note=document.getElementById('toolPolicyNote');
  const tr=document.getElementById('toolPolicyTrusted');
  return JSON.stringify({value:sel?sel.value:null, note:note?note.textContent:'', trusted:tr?tr.textContent:'',
    legacyFlag:!!(window.__dfySettings&&window.__dfySettings.legacyOn())});
})()
"""


_TP_JS_LEGACY = r"""
(function(){
  try{ window.__DFY_LEGACY_SETTINGS=true; }catch(e){ return JSON.stringify({ok:false,err:String(e)}) }
  try{ switchTab('tools'); }catch(e){ return JSON.stringify({ok:false,err:String(e)}) }
  return JSON.stringify({ok:true, legacyFlag:!!(window.__dfySettings&&window.__dfySettings.legacyOn())});
})()
"""


_TP_JS_SET = r"""
(function(v){
  const sel=document.getElementById('toolPolicySel');
  if(!sel) return 'nosel';
  sel.value=v;
  saveToolPolicy();
  return 'fired:'+v;
})('__V__')
"""

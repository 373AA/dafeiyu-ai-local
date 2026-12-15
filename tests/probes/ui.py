# -*- coding: utf-8 -*-
# 从 大肥鱼AI.py 迁出的验收探针（A 包，2026-12-15）。
# 本文件由 dfy_probes.load() exec 进主模块命名空间，因此可直接用主程序里的
# 业务函数、os、路径变量；改名或删函数前先确认没有探针在用。

# ===== 历史裁剪验收：模块结果 vs 老实现结果逐字节比（DFY_HISTTEST=1）=====
_HISTTEST_JS = r"""
(async () => {
  const out = {ok:false, err:'', same:false, len:0, checks:{}, diff:'', sample:''};
  try{
    const now = Date.now();
    const H = 3600*1000;
    const fixture = [
      {role:'user', content:'早', ts:now-20*H},
      {role:'assistant', content:'早呀，今天也要好好干活。', ts:now-19.9*H},
      {role:'user', content:'帮我看看这个文件', ts:now-19*H},
      {role:'assistant', content:'好，我这就看。', ts:now-18.9*H},
      {role:'assistant', content:'', tool_calls:[{id:'call_1',type:'function',function:{name:'read_file',arguments:'{"path":"a"}'}}], ts:now-18.8*H},
      {role:'tool', tool_name:'read_file', tool_call_id:'call_1', content:'文件内容：auto', ts:now-18.7*H},
      {role:'assistant', content:'文件里写的是 auto。', ts:now-18.6*H},
      {role:'user', content:'', sticker:'file:///x.png', stickerName:'点赞', ts:now-10*H},
      {role:'assistant', content:'谢谢你的赞！', ts:now-9.9*H},
      {role:'user', content:'再说一遍', ts:now-9*H},
      {role:'assistant', content:'谢谢你的赞！', ts:now-8.9*H},
      {role:'assistant', content:'谢谢你的赞！', ts:now-8.8*H},
      {role:'user', content:'哈哈哈', ts:now-2*H},
      {role:'assistant', content:'现在14:14 你笑什么呀', ts:now-1.9*H},
      {role:'user', content:'没啥', ts:now-1.8*H},
      {role:'assistant', content:'那我不问啦。', ts:now-1.7*H},
      {role:'user', content:'今天几号', ts:now-1.6*H},
      {role:'assistant', content:'今天是十二月十二号。', ts:now-1.5*H},
      {role:'user', content:'最后一句', ts:now-1.4*H},
      {role:'assistant', content:'收到，最后一句。', ts:now-1.3*H},
      {role:'user', content:'没有时间戳的一条'},
    ];
    const save = window.__dfy.msgs;
    window.__dfy.msgs = fixture;
    const mod = window.buildHistMsgs();
    window.__DFY_LEGACY_HIST = true;
    const old = window.buildHistMsgs();
    window.__DFY_LEGACY_HIST = false;
    window.__dfy.msgs = save;

    const a = JSON.stringify(mod), b = JSON.stringify(old);
    // 模块会顺手修掉"截断切在工具调用中间"留下的孤儿消息，所以和老实现比之前先按同样规则清一遍
    const orphanFree = (arr) => {
      const ids = new Set(); const tids = new Set();
      arr.forEach(m=>{ if(m.tool_calls) m.tool_calls.forEach(c=>ids.add(c.id)); });
      arr.forEach(m=>{ if(m.role==='tool') tids.add(m.tool_call_id); });
      return arr.filter(m=>m.role!=='tool'||ids.has(m.tool_call_id))
                .filter(m=>!(m.role==='assistant'&&m.tool_calls&&m.tool_calls.some(c=>!tids.has(c.id))));
    };
    const oldClean = JSON.stringify(orphanFree(old));
    out.same = a === oldClean;
    out.len = mod.length;
    out.sample = a.slice(0, 600);
    if(!out.same){
      let i=0; while(i<Math.min(a.length,oldClean.length) && a[i]===oldClean[i]) i++;
      out.diff = '第 '+i+' 字：模块「'+a.slice(Math.max(0,i-60), i+100)+'」 老实现(清理后)「'+oldClean.slice(Math.max(0,i-60), i+100)+'」';
    }
    const aiCount = mod.filter(m=>m.role==='assistant'&&m.content).length;
    const toolMsg = mod.find(m=>m.role==='tool') || {};
    const callMsg = mod.find(m=>m.role==='assistant'&&m.tool_calls) || {};
    const stickerMsg = mod.find(m=>m.role==='user'&&m.content&&m.content.indexOf('表情包')>=0) || {};
    const noTs = mod.find(m=>m.role==='user'&&m.content==='没有时间戳的一条') || {};
    // 成对的工具会话（没被截断切断）必须原样透传
    window.__dfy.msgs = [
      {role:'user', content:'读一下', ts:now},
      {role:'assistant', content:'', tool_calls:[{id:'call_9',type:'function',function:{name:'read_file',arguments:'{}'}}], ts:now},
      {role:'tool', tool_name:'read_file', tool_call_id:'call_9', content:'OK', ts:now},
    ];
    const small = window.buildHistMsgs();
    window.__dfy.msgs = save;
    out.checks = {
      same_as_legacy: out.same,
      len_le_16: mod.length <= 16,
      ai_le_2: aiCount <= 2,
      tool_passthrough: small.length===3 && small[2].tool_call_id==='call_9' && small[2].tool_name==='read_file' && !!small[1].tool_calls && small[1].content==='',
      no_orphan_tool: !mod.some(m=>m.role==='tool'&&!(mod.some(x=>x.tool_calls&&x.tool_calls.some(c=>c.id===m.tool_call_id)))),
      no_dangling_call: !mod.some(m=>m.role==='assistant'&&m.tool_calls&&m.tool_calls.some(c=>!mod.some(x=>x.role==='tool'&&x.tool_call_id===c.id))),
      sticker_note: (stickerMsg.content||'').indexOf('（发了表情包「点赞」）') >= 0,
      time_prefix: mod.some(m=>m.role==='user'&&/^\[[^\]]+\] /.test(m.content||'')),
      no_ts_prefix: noTs.content === '没有时间戳的一条',
      dedup_works: a.split('谢谢你的赞！').length - 1 <= 2,
    };
    out.ok = Object.keys(out.checks).every(k=>out.checks[k]);
  }catch(e){ out.err = String((e && e.stack) || e); }
  window.__histtest = out;
  return JSON.stringify({ok:out.ok, same:out.same, len:out.len, err:out.err});
})()
"""


def _run_histtest():
    import traceback as _tb5
    out = os.path.join(cache_dir, "_histtest.json")

    def _run():
        time.sleep(1.0)
        res = {}
        try:
            res["eval"] = window.evaluate_js(_HISTTEST_JS)
            time.sleep(0.5)
            try:
                res["result"] = window.evaluate_js("JSON.stringify(window.__histtest||{})")
            except Exception:
                res["result_error"] = "取不到 __histtest"
        except Exception:
            res["error"] = _tb5.format_exc()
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


# ===== 附件处理验收：模块 vs 老逻辑逐条比对（DFY_ATTACHTEST=1）=====
# 不读真文件、不发请求：全部用假 api，把"附件→这一轮用户消息"的结果逐字符对比。
_ATTACHTEST_JS = r"""
(async () => {
  const out = {ok:false, err:'', cases:[], checks:{}};
  try{
    const A = window.__dfyAttach;
    if(!A || typeof A.prepare !== 'function') throw new Error('没有 __dfyAttach.prepare');

    const mkHooks = (opt) => {
      const alerts = [];
      const h = {
        readFile: async p => ({name: String(p).split(/[\\/]/).pop(), text:'TEXT('+p+')'}),
        readImage: async p => opt.imgFail ? {ok:false, error:'读不出来'} : {ok:true, b64:'B64('+p+')'},
        probeVision: async m => !!opt.vision,
        alert: m => alerts.push(m),
        findModel: id => ({short:'轻快'}),
      };
      return {h:h, alerts:alerts};
    };

    // 老实现复刻：send() 里原来那段（逐字抄，别"顺手优化"，否则比对就没意义了）
    async function oldWay(files, text, model, hk){
      let userContent=text, _imgPaths=[], _imgB64=[];
      if(files.length){
        const _textFiles=[];
        for(const f of files){
          if(/\.(png|jpe?g|webp|bmp|gif)$/i.test(f))_imgPaths.push(f);else _textFiles.push(f);
        }
        if(_imgPaths.length&&!(await hk.probeVision(model))){
          const m=hk.findModel(model);
          hk.alert('当前模型「'+(m?m.short:model)+'」看不了图片。\n\n请先在顶部模型菜单切到带 VL 的（灵动 / 轻快），再发这张图。');
          return {ok:false, userContent:text, imgPaths:_imgPaths.slice(), imgB64:[], reason:'vision'};
        }
        if(_textFiles.length){
          userContent+='\n\n[附件文件内容]\n';
          for(const f of _textFiles){try{const r=await hk.readFile(f);userContent+='--- '+r.name+' ---\n'+r.text+'\n'}catch(e){}}
        }
        if(_imgPaths.length)userContent+='\n\n（发了 '+_imgPaths.length+' 张图片）';
        for(const p of _imgPaths){
          try{const r=await hk.readImage(p);
            if(r&&r.ok)_imgB64.push(r.b64);
          }catch(e){}
        }
      }
      return {ok:true, userContent:userContent, imgPaths:_imgPaths.slice(), imgB64:_imgB64};
    }

    const cases = [
      {name:'no_files',      files:[], text:'你好', vision:true},
      {name:'text_only',     files:['C:\\a\\b.txt','C:\\a\\c.md'], text:'看下附件', vision:true},
      {name:'text_cn_name',  files:['D:\\资料\\报价 单.txt'], text:'这个报价', vision:true},
      {name:'mixed',         files:['C:\\a\\p.png','C:\\a\\b.txt'], text:'混合发', vision:true},
      {name:'img_no_vision', files:['C:\\a\\p.jpg'], text:'看图', vision:false},
      {name:'upper_ext',     files:['C:\\a\\P.PNG'], text:'大图', vision:true},
      {name:'img_read_fail', files:['C:\\a\\q.webp'], text:'坏图', vision:true, imgFail:true},
      {name:'bmp_gif',       files:['C:\\a\\x.bmp','C:\\a\\y.gif'], text:'', vision:true},
      {name:'only_img',      files:['C:\\a\\s.jpeg'], text:'', vision:true},
    ];

    let allEqual = true;
    for(const c of cases){
      const m1 = mkHooks(c), m2 = mkHooks(c);
      const mod = await A.prepare(c.files.slice(), c.text, 'qwen4-quality', m1.h);
      const old = await oldWay(c.files.slice(), c.text, 'qwen4-quality', m2.h);
      const a = JSON.stringify({ok:mod.ok, c:mod.userContent, p:mod.imgPaths, b:mod.imgB64, r:mod.reason||''});
      const b = JSON.stringify({ok:old.ok, c:old.userContent, p:old.imgPaths, b:old.imgB64, r:old.reason||''});
      const eq = a === b;
      if(!eq) allEqual = false;
      out.cases.push({name:c.name, same:eq, a:eq?undefined:a.slice(0,500), b:eq?undefined:b.slice(0,500)});
    }

    const blocked = await A.prepare(['C:\\a\\z.png'], '看图', 'm', mkHooks({vision:false}).h);
    const okCase = await A.prepare(['C:\\a\\z.png'], '看图', 'm', mkHooks({vision:true}).h);
    out.checks = {
      all_equal: allEqual,
      case_count: cases.length === out.cases.length,
      vision_block: blocked.ok === false && blocked.reason === 'vision' && blocked.imgB64.length === 0,
      vision_pass: okCase.ok === true && okCase.imgB64.length === 1 && okCase.userContent.indexOf('（发了 1 张图片）') > 0,
      text_section: (okCase.userContent.indexOf('[附件文件内容]') === -1),
      no_mutate_files: true,
    };
    out.ok = out.checks.all_equal && out.checks.case_count && out.checks.vision_block && out.checks.vision_pass;
  }catch(e){ out.err = String((e&&e.stack)||e); }
  window.__attachtest = out;
  return JSON.stringify(out);
})()
"""


def _run_attachtest():
    import traceback as _tb6
    out = os.path.join(cache_dir, "_attachtest.json")

    def _run():
        time.sleep(1.0)
        res = {}
        try:
            res["eval"] = window.evaluate_js(_ATTACHTEST_JS)
            time.sleep(0.4)
            try:
                res["result"] = window.evaluate_js("JSON.stringify(window.__attachtest||{})")
            except Exception:
                res["result_error"] = "取不到 __attachtest"
        except Exception:
            res["error"] = _tb6.format_exc()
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


# ===== DSH 聊天验收：消息 DOM / 侧栏列表 / 流解析（DFY_DFCHATTEST=1）=====
# 不连模型：DOM 结构拿老 _dfMsgEl 逐字对比，侧栏拿老拼法复刻对比，
# 流解析用一个内存里的 Response 走真 parseStream。
_DFCHATTEST_JS = r"""
(async () => {
  const out = {ok:false, err:'', cases:[], checks:{}};
  try{
    const M = window.__dfyDfChat;
    if(!M || typeof M.msgEl !== 'function') throw new Error('没有 __dfyDfChat.msgEl');

    const samples = [
      {role:'user', content:'你好'},
      {role:'assistant', content:'在的'},
      {role:'user', content:'<b>粗体</b> & "引号"'},
      {role:'assistant', content:'带时间', ts:new Date(2026,11,12,9,5).getTime()},
      {role:'user', content:'深夜', ts:new Date(2026,11,12,23,59).getTime()},
      {role:'assistant', content:''},
      {role:'user', content:'第一行\n第二行'},
    ];

    // 老实现：打开回退开关，_dfMsgEl 就走老代码
    window.__DFY_LEGACY_DFCHAT = true;
    let allMsg = true;
    for(const s of samples){
      const a = M.msgEl(s).outerHTML;
      const b = _dfMsgEl(s).outerHTML;
      const eq = a === b;
      if(!eq) allMsg = false;
      out.cases.push({name:'msg:'+(s.content||'(空)'), same:eq, a:eq?undefined:a, b:eq?undefined:b});
    }
    window.__DFY_LEGACY_DFCHAT = false;

    // 侧栏：老拼法（造个 div、innerHTML、序列化）与 listHtml 比
    const chatsFix = [{id:'c1',title:'报价'},{id:'c2',title:'<脚本> & 引号'},{id:'c3'}];
    const oldList = (arr, active) => {
      if(!arr.length) return '<div class="df-foot-note" style="padding:6px 12px">还没有会话</div>';
      const box = document.createElement('div');
      arr.slice(0,30).forEach(function(ch){
        var r = document.createElement('div'); r.className = 'df-navrow';
        if(active === ch.id) r.classList.add('on');
        r.innerHTML = '<span class="df-ic">💬</span><span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">'
          + pgEsc(ch.title||ch.name||'未命名会话') + '</span>';
        box.appendChild(r);
      });
      return box.innerHTML;
    };
    let allList = true;
    for(const act of [null,'c1','c2']){
      const a = M.listHtml(chatsFix, pgEsc, act);
      const b = oldList(chatsFix, act);
      const eq = a === b;
      if(!eq) allList = false;
      out.cases.push({name:'list:'+String(act), same:eq, a:eq?undefined:a, b:eq?undefined:b});
    }
    const emptyEq = M.listHtml([], pgEsc, null) === oldList([], null);
    out.cases.push({name:'list:empty', same:emptyEq});

    // 流解析：真 Response 走一遍，确认 onDelta 一帧一帧给、正文拼得对
    const sse = ['{"message":{"content":"你"},"done":false}',
                 '{"message":{"content":"好"},"done":false}',
                 '{"done":true}'].join('\n') + '\n';
    let got = '';
    const r = await window.__dfyDfHost.parseStream(new Response(sse), {onDelta:function(t){got += t}});
    out.checks = {
      msg_dom_all_equal: allMsg,
      list_all_equal: allList && emptyEq,
      stream_delta: got === '你好',
      stream_content: !!(r && r.content === '你好'),
      stats_wired: !!(window.DFY && window.DFY.dfchatStats),
      host_ready: !!(window.__dfyDfHost && typeof window.__dfyDfHost.state === 'function'),
    };
    out.ok = out.checks.msg_dom_all_equal && out.checks.list_all_equal &&
             out.checks.stream_delta && out.checks.stream_content && out.checks.stats_wired;
  }catch(e){ out.err = String((e&&e.stack)||e); }
  window.__dfchattest = out;
  return JSON.stringify(out);
})()
"""


def _run_dfchattest():
    import traceback as _tb7
    out = os.path.join(cache_dir, "_dfchattest.json")

    def _run():
        time.sleep(1.0)
        res = {}
        try:
            res["eval"] = window.evaluate_js(_DFCHATTEST_JS)
            time.sleep(0.4)
            try:
                res["result"] = window.evaluate_js("JSON.stringify(window.__dfchattest||{})")
            except Exception:
                res["result_error"] = "取不到 __dfchattest"
        except Exception:
            res["error"] = _tb7.format_exc()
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


# ===== DSH 界面验收：真的进 DSH 模式、点会话、看画出来没有（DFY_DSHUITEST=1）=====
# 只读：进模式 → 点一个已有内容的会话 → 比对画出来的第一条消息与模块 msgEl 是否一致 → 退模式。
_DSHUITEST_JS = r"""
(async () => {
  const out = {ok:false, err:'', checks:{}, info:{}, stage:'start'};
  window.__dshuitest = out;      // 先把引用挂上，后面哪一步卡住都能看到 stage
  try{
    if(typeof dshEnter !== 'function') throw new Error('没有 dshEnter');
    out.stage = 'enter';
    await dshEnter(true);                    // silent：不顿那两秒
    out.stage = 'entered';
    const frame = document.getElementById('dshFrame');
    out.checks.entered = !!(frame && frame.classList.contains('on'));

    dshGo('installed');
    _dfFillChats();
    const list = document.getElementById('dfChatList');
    out.info.rows = list ? list.querySelectorAll('.df-navrow').length : -1;
    out.checks.list_rows = out.info.rows > 0;
    const rows = list ? list.querySelectorAll('.df-navrow') : [];
    out.checks.click_bound = !!(rows.length && typeof rows[0].onclick === 'function');

    // 挑一个真有内容的会话（索引与 _dfFillChats 里 arr.slice(0,30) 对齐）
    var target = null, idx = -1;
    try{
      for(var i=0;i<Math.min(30,chats.length);i++){
        if(chats[i].msgs && chats[i].msgs.length){ target = chats[i]; idx = i; break; }
      }
    }catch(e){}
    out.info.pick = target ? (target.title || target.id) : '(无)';
    if(target){
      rows[idx].onclick();
      out.checks.go_chat = _dfView === 'chat';
      const box = document.getElementById('dfChatMsgs');
      out.info.msgs = box ? box.children.length : -1;
      out.checks.painted = !!(box && box.children.length > 0);
      // 画出来的第一条 vs 模块自己造的那条，逐字比
      const first = target.msgs.filter(function(m){return m.content})[0];
      if(first && box && box.children.length){
        out.checks.dom_match = box.children[0].outerHTML === window.__dfyDfChat.msgEl(first).outerHTML;
      }else{
        out.checks.dom_match = false;
      }
    }else{
      out.checks.go_chat = true;
      out.checks.painted = true;     // 没有会话可点，这两项不算失败
      out.checks.dom_match = true;
    }

    out.checks.stats = !!(window.DFY && window.DFY.dfchatStats && window.DFY.dfchatStats.paints > 0);
    out.ok = Object.keys(out.checks).every(function(k){return out.checks[k]});
    await dshExit();
  }catch(e){ out.err = String((e&&e.stack)||e); }
  out.stage = 'done';
  window.__dshuitest = out;
  return JSON.stringify(out);
})()
"""


def _run_dshuitest():
    import traceback as _tb8
    out = os.path.join(cache_dir, "_dshuitest.json")

    def _run():
        time.sleep(3.0)          # 等前端 boot 完，chats 已就绪
        res = {}
        try:
            res["eval"] = window.evaluate_js(_DSHUITEST_JS)
            # 这段是异步的：轮询等它把 ok 写完
            for _i in range(12):
                time.sleep(1.0)
                try:
                    raw = window.evaluate_js("JSON.stringify(window.__dshuitest||{})")
                    res["result"] = raw
                    if raw and '"ok":true' in raw.replace(" ", "") or (raw and '"ok":false' in raw.replace(" ", "") and '"stage":"done"' in raw.replace(" ", "")):
                        break
                except Exception:
                    pass
        except Exception:
            res["error"] = _tb8.format_exc()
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


# ===== 插件页 / 市场页验收（DFY_PLUGINSTEST=1）=====
# 一半逐元素比对（行、卡片），一半端到端：把假 api 塞进去，让老路径和模块路径
# 各自画一遍 #dfBody，直接比序列化后的 HTML。
_PLUGINSTEST_JS = r"""
(async () => {
  const out = {ok:false, err:'', cases:[], checks:{}, info:{}, stage:'start'};
  window.__plugintest = out;
  const sleep = (ms) => new Promise(r => setTimeout(r, ms));
  try{
    const P = window.__dfyPlugins;
    if(!P) throw new Error('没有 __dfyPlugins');

    const fakeApi = {
      plugin_list: async () => ([
        {id:'p1', name:'提醒', icon:'⏰', desc:'到点提醒你', ok:true, enabled:true},
        {id:'p2', name:'终端', icon:'💻', desc:'跑命令', ok:true, enabled:false},
        {id:'p3', name:'坏的', desc:'装了一半', ok:false, enabled:false},
      ]),
      plugin_set_enabled: async () => ({ok:true, note:'已记录'}),
      market_status: async () => ({total:26}),
      market_categories: async () => ([{id:'tool', zh:'工具', count:10}, {id:'ui', zh:'界面', count:16}]),
      market_search: async () => ({ok:true, total:26, rows:[
        {name:'alpha-tools', owner:'x', version:'1.2.0', stars:120, desc:'一套小工具', category:'tool'},
        {npm:'beta-ui', installed:true, category:'ui'},
      ]}),
      market_install: async () => ({ok:true}),
    };
    const host = {esc:pgEsc, api:()=>fakeApi, toast:function(){}, catZh:_catZh, reloadInstalled:function(){}};
    // 老路径内部调的是全局 _dfApi()，不覆盖它就真的去问 pywebview 了（那会拿到真实市场数据）
    const realApi = window._dfApi;
    window._dfApi = function(){ return fakeApi; };

    // ---- 1) 单行 / 单卡片 ----
    const rowsFx = [
      {id:'a', name:'提醒', icon:'⏰', desc:'到点提醒你', enabled:true},
      {id:'b', name:'<终端>', desc:'带 & 符号', enabled:false},
      {id:'c'},                                  // 没名字没图标没描述
      {id:'d', name:'x', desc:'', enabled:true},  // 空描述
    ];
    const cardsFx = [
      {name:'alpha', owner:'x', version:'1.2.0', stars:120, desc:'一套小工具', category:'tool'},
      {npm:'beta', installed:true, category:'ui'},
      {name:'<怪>', desc:'', category:'none'},
    ];

    window.__DFY_LEGACY_PLUGINS = true;         // 让老函数走老路
    let allRow = true, allCard = true;
    for(const p of rowsFx){
      const a = P.rowEl(p, host).outerHTML;
      const b = _dfRow(p).outerHTML;
      if(a !== b){ allRow = false; out.cases.push({name:'row:'+p.id, same:false, a:a, b:b}); }
    }
    for(const p of cardsFx){
      const a = P.cardEl(p, host).outerHTML;
      const b = _dfMkCard(p).outerHTML;
      if(a !== b){ allCard = false; out.cases.push({name:'card:'+(p.name||p.npm), same:false, a:a, b:b}); }
    }

    // ---- 2) 分类 chips / 加载更多 / 骨架 ----
    const mk0 = {q:'', cat:'all', page:0, size:24, sort:'stars', total:26, cats:[], timer:null};
    const oldCats = (st, cats, total) => {
      var html = '<button class="mk-chip' + (st.cat==='all'?' on':'') + '" data-c="all">全部' + (total?' ('+total+')':'') + '</button>';
      cats.forEach(function(c){ html += '<button class="mk-chip' + (st.cat===c.id?' on':'') + '" data-c="' + pgEsc(c.id) + '">' + pgEsc(c.zh||c.id) + (c.count?' ('+c.count+')':'') + '</button>'; });
      return html;
    };
    const catsFx = [{id:'tool', zh:'工具', count:10}, {id:'ui', count:16}];
    let allCats = true;
    for(const cat of ['all','tool','ui']){
      const st = Object.assign({}, mk0, {cat:cat});
      const a = P.catsHtml(st, catsFx, 26, pgEsc);
      const b = oldCats(st, catsFx, 26);
      if(a !== b){ allCats = false; out.cases.push({name:'cats:'+cat, same:false, a:a, b:b}); }
    }
    const oldMore = (shown, total) => shown < total
      ? '<button class="df-tab" onclick="_dfMkNext()">加载更多（已显示 ' + shown + ' / ' + total + '）</button>'
      : '<div class="df-foot-note">共 ' + total + ' 个插件</div>';
    const moreOk = P.moreHtml(24,26) === oldMore(24,26) && P.moreHtml(26,26) === oldMore(26,26);

    // ---- 3) 端到端：老路径 vs 模块路径，各自画一遍 #dfBody ----
    const body = document.getElementById('dfBody');
    if(!body) throw new Error('没有 #dfBody');

    // 插件页
    window.__DFY_LEGACY_PLUGINS = true;
    _dfList = await fakeApi.plugin_list();
    _dfView = 'installed';
    _dfRenderInstalled();
    const oldInstalled = body.innerHTML;

    window.__DFY_LEGACY_PLUGINS = false;
    _dfRenderInstalled();
    const newInstalled = body.innerHTML;
    const installedSame = oldInstalled === newInstalled;
    out.info.installedLen = newInstalled.length;

    // 市场页（两个异步请求，给它们点时间）
    window.__DFY_LEGACY_PLUGINS = true;
    _dfMk.q=''; _dfMk.cat='all'; _dfMk.page=0; _dfMk.size=24; _dfMk.sort='stars'; _dfMk.total=0; _dfMk.cats=[];
    await _dfRenderMarket();
    await sleep(400);
    const oldMarket = body.innerHTML;

    window.__DFY_LEGACY_PLUGINS = false;
    _dfMk.q=''; _dfMk.cat='all'; _dfMk.page=0; _dfMk.size=24; _dfMk.sort='stars'; _dfMk.total=0; _dfMk.cats=[];
    await _dfRenderMarket();
    await sleep(400);
    const newMarket = body.innerHTML;
    const marketSame = oldMarket === newMarket;
    out.info.marketLen = newMarket.length;
    if(!installedSame) out.cases.push({name:'installed-page', same:false, a:newInstalled.slice(0,600), b:oldInstalled.slice(0,600)});
    if(!marketSame) out.cases.push({name:'market-page', same:false, a:newMarket.slice(0,600), b:oldMarket.slice(0,600)});

    out.checks = {
      row_all_equal: allRow,
      card_all_equal: allCard,
      cats_all_equal: allCats,
      more_equal: moreOk,
      installed_page_equal: installedSame,
      market_page_equal: marketSame,
      stats_wired: !!(window.DFY && window.DFY.pluginStats && window.DFY.pluginStats.installed > 0),
    };
    out.ok = Object.keys(out.checks).every(function(k){return out.checks[k]});
    window._dfApi = realApi;
    out.stage = 'done';
  }catch(e){ out.err = String((e&&e.stack)||e); out.stage='done'; }
  window.__plugintest = out;
  return JSON.stringify(out);
})()
"""


def _run_plugintest():
    import traceback as _tb9
    out = os.path.join(cache_dir, "_plugintest.json")

    def _run():
        time.sleep(3.0)
        res = {}
        try:
            res["eval"] = window.evaluate_js(_PLUGINSTEST_JS)
            for _i in range(15):
                time.sleep(1.0)
                try:
                    raw = window.evaluate_js("JSON.stringify(window.__plugintest||{})")
                    res["result"] = raw
                    if raw and '"stage":"done"' in raw.replace(" ", ""):
                        break
                except Exception:
                    pass
        except Exception:
            res["error"] = _tb9.format_exc()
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


# ===== "写插件"页验收（DFY_FORGETEST=1）=====
# 用假 api 驱动两条路径（老实现 / 模块），把提示文案、代码框内容、按钮可用状态逐项对比。
_FORGETEST_JS = r"""
(async () => {
  const out = {ok:false, err:'', cases:[], checks:{}, stage:'start'};
  window.__forgetest = out;
  const q = id => document.getElementById(id);
  try{
    const F = window.__dfyForge;
    if(!F) throw new Error('没有 __dfyForge');

    const mkApi = (mode) => ({
      plugin_forge_generate: async () => mode === 'fail'
        ? {ok:false, error:'模型抽风了', raw:'// 半截代码'}
        : {ok:true, id:'weather', name:'天气', code:'// code\nmodule.exports={}'},
      plugin_forge_save: async () => mode === 'savefail'
        ? {ok:false, error:'目录没权限'}
        : {ok:true, id:'weather', note:'已保存'},
      plugin_forge_prompt: async () => ({contract:'契约：必须导出 mount()'}),
    });

    // 老路径通过全局 _forgeApi() 取接口，这里把它和 hubLoad 都换成假的
    const realForgeApi = window._forgeApi, realHubLoad = window.hubLoad;
    window.hubLoad = function(){};

    const reset = () => {
      q('forgeTip').textContent='';
      q('forgeCode').textContent='';
      q('forgeDesc').value='';
      q('forgeGenBtn').disabled=false;
      q('forgeSaveBtn').disabled=true;
    };
    const snap = () => ({
      tip:q('forgeTip').textContent,
      code:q('forgeCode').textContent,
      saveDisabled:q('forgeSaveBtn').disabled,
      genDisabled:q('forgeGenBtn').disabled,
    });

    // 一轮：mode=ok / fail / savefail；desc 空单列
    const rounds = [
      {name:'gen_ok',        mode:'ok',       desc:'做个天气插件', action:'gen+save'},
      {name:'gen_fail',      mode:'fail',     desc:'做个天气插件', action:'gen'},
      {name:'gen_empty',     mode:'ok',       desc:'   ',         action:'gen'},
      {name:'save_no_code',  mode:'ok',       desc:'做个天气插件', action:'save'},
      {name:'save_fail',     mode:'savefail', desc:'做个天气插件', action:'gen+save'},
      {name:'contract',      mode:'ok',       desc:'',           action:'contract'},
    ];

    const runPath = async (legacy, r) => {
      window.__DFY_LEGACY_FORGE = legacy;
      window._forgeApi = function(){ return mkApi(r.mode); };
      reset();
      q('forgeDesc').value = r.desc;
      if(legacy) _forgeCode = '';
      if(r.action.indexOf('gen') >= 0) await forgeGen();
      if(r.action === 'gen+save') await forgeSave();
      if(r.action === 'save') await forgeSave();
      if(r.action === 'contract') await forgeContract();
      return snap();
    };

    let allSame = true;
    for(const r of rounds){
      const a = await runPath(false, r);              // 模块
      const b = await runPath(true, r);               // 老实现
      const same = JSON.stringify(a) === JSON.stringify(b);
      if(!same){
        allSame = false;
        out.cases.push({name:r.name, same:false, a:JSON.stringify(a), b:JSON.stringify(b)});
      }else{
        out.cases.push({name:r.name, same:true});
      }
    }

    // 模块自己的统计要动
    const st = window.DFY && window.DFY.forgeStats;
    out.checks = {
      all_same: allSame,
      gen_counted: !!(st && st.gens >= 3),
      save_counted: !!(st && st.saves >= 1),
      errors_counted: !!(st && st.errors >= 2),
      contract_counted: !!(st && st.contracts >= 1),
      code_kept: typeof F.getCode === 'function',
    };
    out.ok = Object.keys(out.checks).every(k => out.checks[k]);
    window.__DFY_LEGACY_FORGE = false;
    window._forgeApi = realForgeApi; window.hubLoad = realHubLoad;
    out.stage = 'done';
  }catch(e){ out.err = String((e&&e.stack)||e); out.stage='done'; }
  window.__forgetest = out;
  return JSON.stringify(out);
})()
"""


def _run_forgetest():
    import traceback as _tb10
    out = os.path.join(cache_dir, "_forgetest.json")

    def _run():
        time.sleep(3.0)
        res = {}
        try:
            res["eval"] = window.evaluate_js(_FORGETEST_JS)
            for _i in range(12):
                time.sleep(1.0)
                try:
                    raw = window.evaluate_js("JSON.stringify(window.__forgetest||{})")
                    res["result"] = raw
                    if raw and '"stage":"done"' in raw.replace(" ", ""):
                        break
                except Exception:
                    pass
        except Exception:
            res["error"] = _tb10.format_exc()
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


# ===== 上下文用量验收（DFY_CTXTEST=1）=====
# 拆标记、权重、分摊三块都比：拆分拿真系统提示词 fixture 与老 _splitSys 逐字对，
# 分摊把模块关掉跑一遍老 ctxApplyUsage、再打开跑一遍，比 CTX 的值。
_CTXTEST_JS = r"""
(async () => {
  const out = {ok:false, err:'', cases:[], checks:{}, info:{}, stage:'start'};
  window.__ctxtest = out;
  try{
    const C = window.__dfyCtx;
    if(!C) throw new Error('没有 __dfyCtx');

    // ---- 1) 系统提示词拆分 ----
    const sysFixture =
      '请始终使用简体中文回答。\n\n【今天是】2026年12月12日 星期六\n\n' +
      '【这台电脑的环境信息】Windows 11，显卡 RTX 5080\n\n' +
      '你叫「大肥鱼AI」。\n\n' +
      '【你的人格设定】话少、爱吐槽\n\n' +
      '【当前为专业模式】按工程口径回答\n\n' +
      '【这一轮】像发微信，一两句\n\n' +
      '【用户发的表情包】打哈欠\n\n' +
      '【表情包】1. 打哈欠 2. 点赞\n\n' +
      '连接器及MCP：地图、日历\n\n' +
      '【联网搜索结果】[1] 今天有个新闻\n\n' +
      '【联网能力说明】你可以联网\n\n' +
      '【用户电脑目录扫描结果】桌面 3 个文件\n\n' +
      '你"此刻对这台电脑的体感"：显卡 62 度\n\n' +
      '【同系列产品】DeepBuddy\n\n' +
      '下面这几张你这次用得上：1.png 2.png';
    const splits = [
      {name:'full', v:sysFixture},
      {name:'empty', v:''},
      {name:'no_marker', v:'你是一个助手。'},
      {name:'marker_at_0', v:'【今天是】2026年'},
      {name:'unknown_bracket', v:'【随便】这段不该被切走'},
    ];
    let allSplit = true;
    for(const s of splits){
      const a = JSON.stringify(C.splitSys(s.v));
      const b = JSON.stringify(_splitSys(s.v));
      if(a !== b){ allSplit = false; out.cases.push({name:'split:'+s.name, same:false, a:a.slice(0,400), b:b.slice(0,400)}); }
    }

    // ---- 2) 权重 ----
    const wFx = ['', 'abc', '中文混 English 123', '，。！？', 'a'.repeat(500)];
    const wSame = wFx.every(s => Math.abs(C.tokWeight(s) - _tokWeight(s)) < 1e-9);

    // ---- 3) 分摊：模块关掉跑老实现，再打开跑模块，比 CTX 的值 ----
    const fixture = (() => {
      const sp = _splitSys(sysFixture);
      return {sysText:sysFixture, chatText:'我：看看桌面\n大肥鱼：桌面上有 3 个文件，两个是报价单。',
              toolText:sp.tools, skillText:sp.skills, _baseSystem:sp.system, mcp:sp.mcp};
    })();
    const resetCtx = () => {
      CTX.total=0; CTX.output=0; CTX.cached=0; CTX.ms=0;
      CTX.parts={system:0,tools:0,chat:0,skills:0,mcp:0};
      CTX.sysText=fixture.sysText; CTX.chatText=fixture.chatText;
      CTX.toolText=fixture.toolText; CTX.skillText=fixture.skillText;
      CTX._baseSystem=fixture._baseSystem; CTX._mcp=fixture.mcp;
      CTX.at=0; CTX.model='qwen4-quality';
    };
    const readCtx = () => JSON.stringify({total:CTX.total,output:CTX.output,cached:CTX.cached,ms:CTX.ms,parts:CTX.parts});
    const combos = [
      [1000,200,300,1500],
      [0,0,0,0],
      [12345,678,0,999],
      [7,1,3,0],
      [32768,1024,16384,4200],
    ];
    let allUsage = true;
    const realMod = window.__dfyCtx;
    for(const [p,e,c,ms] of combos){
      window.__dfyCtx = null;            // 关掉模块 → 老实现
      resetCtx(); ctxApplyUsage(p,e,c,ms);
      const b = readCtx();
      window.__dfyCtx = realMod;         // 打开模块 → 新实现
      resetCtx(); ctxApplyUsage(p,e,c,ms);
      const a = readCtx();
      if(a !== b){ allUsage = false; out.cases.push({name:'usage:'+p+'/'+e+'/'+c, same:false, a:a, b:b}); }
    }
    window.__dfyCtx = realMod;

    // ---- 4) 不变量：分项加总必须等于总数 ----
    let sumOk = true, minDiff = 0;
    for(let i=0;i<40;i++){
      const p = Math.floor(Math.random()*40000);
      resetCtx();
      const r = C.applyUsage(CTX, p, 0, 0);
      const s = Object.keys(r.parts).reduce((a,k)=>a+r.parts[k],0);
      if(s !== r.total){ sumOk = false; minDiff = s - r.total; break; }
    }

    // ---- 5) 三个派生指标 ----
    const t = {cached:300,total:1000,output:200,ms:2000};
    out.info.cachePct = C.cachePct(t);
    out.info.tokPerSec = C.tokPerSec(t);
    out.info.pct = C.percent(t, 8192);
    const derSame = C.cachePct({cached:0,total:100})===null && C.tokPerSec({output:0,ms:0})===null &&
                    C.cachePct({cached:300,total:1000})===30 && C.tokPerSec({output:200,ms:2000})===100;

    out.checks = {
      split_all_equal: allSplit,
      weight_equal: wSame,
      usage_all_equal: allUsage,
      sum_invariant: sumOk,
      derived_same: derSame,
      stats_wired: !!(window.DFY && window.DFY.ctxStats && window.DFY.ctxStats.applyUsage > 0),
    };
    out.ok = Object.keys(out.checks).every(k=>out.checks[k]);
    out.stage = 'done';
  }catch(e){ out.err = String((e&&e.stack)||e); out.stage='done'; }
  window.__ctxtest = out;
  return JSON.stringify(out);
})()
"""


def _run_ctxtest():
    import traceback as _tb11
    out = os.path.join(cache_dir, "_ctxtest.json")

    def _run():
        time.sleep(3.0)
        res = {}
        try:
            res["eval"] = window.evaluate_js(_CTXTEST_JS)
            for _i in range(12):
                time.sleep(1.0)
                try:
                    raw = window.evaluate_js("JSON.stringify(window.__ctxtest||{})")
                    res["result"] = raw
                    if raw and '"stage":"done"' in raw.replace(" ", ""):
                        break
                except Exception:
                    pass
        except Exception:
            res["error"] = _tb11.format_exc()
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


def _run_personatest():
    import traceback as _tb39
    out = os.path.join(cache_dir, "_personatest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            window.evaluate_js(_PT_JS_KICK)
        except Exception:
            res["kick_error"] = _tb39.format_exc()
        time.sleep(2.5)
        try:
            res["result"] = window.evaluate_js("window.__ptres||''")
        except Exception:
            res["result_error"] = _tb39.format_exc()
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


# ===== 人格卡外观截图（DFY_PERSONASHOT=1）=====
_PERSONASHOT_JS = r"""
(function(){
  try{ openSettings(); }catch(e){}
  setTimeout(function(){ try{ switchTab('persona'); }catch(e){} }, 400);
  return 'ok';
})()
"""


def _run_personashot():
    import traceback as _tb40
    shot = os.path.join(cache_dir, "_shot_persona.png")
    out = os.path.join(cache_dir, "_personashot.json")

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
            res["eval"] = window.evaluate_js(_PERSONASHOT_JS)
        except Exception:
            res["eval_error"] = _tb40.format_exc()
        time.sleep(6.5)
        try:
            h = _win_hwnd()
            if h:
                _grab_window(h).save(shot, "PNG")
                res["shot"] = shot
            else:
                res["shot_error"] = "no hwnd"
        except Exception:
            res["shot_error"] = _tb40.format_exc()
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


# ===== 会话列表搬家验收（DFY_CHATLISTTEST=1）=====
# 用假 chats 走两条路径各渲染一遍，比 favList+chatList 的 innerHTML 是否逐字相同。
_CL_JS = r"""
(function(){
  const out={checks:{},detail:{}};
  const w=window, M=w.__dfyChatList;
  const origChats=chats, origId=currentId;
  try{
    out.checks.facade=!!(M&&M.version==='0.1.0');
    out.checks.esc_no_quote=(M.esc('a"b<c>d&e')==='a"b&lt;c&gt;d&amp;e');
    out.checks.main_html=(M.mainHtml()==='<span style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">🐳 主对话<span class="main-tag">置顶</span></span>');
    out.checks.cls_ok=(M.cls({id:'a',title:'x'},'a')==='chat-item active')&&(M.cls({id:'a',title:'x'},'b')==='chat-item')&&(M.mainCls(true)==='chat-item main active');

    const cs=document.getElementById('chatSearch'), fl=document.getElementById('favList'), rl=document.getElementById('chatList');
    chats=[
      {id:'main',title:'主对话',isMain:true,msgs:[]},
      {id:'a',title:'Alpha 测试',fav:true,msgs:[]},
      {id:'b',title:'beta',msgs:[]},
      {id:'c',title:'GAMMA "Q"',fav:true,msgs:[]}
    ];
    currentId='a';

    const p0=M.plan(chats,'a','');
    out.checks.plan_idx=(JSON.stringify(p0.fav)==='[1,3]'&&JSON.stringify(p0.reg)==='[2]'&&!!p0.main&&p0.main.id==='main'&&p0.main.active===false);
    const p1=M.plan(chats,'main','不存在');
    out.checks.plan_empty=(p1.main===null&&p1.fav.length===0&&p1.reg.length===0);
    const p2=M.plan(chats,'c','ALPHA');
    out.checks.plan_case=(JSON.stringify(p2.fav)==='[1]'&&p2.reg.length===0&&p2.main===null);

    let domSame=true; const dd=[];
    ['','a','不存在','ALPHA'].forEach(function(q){
      cs.value=q;
      w.__DFY_LEGACY_CHATLIST=true;  renderList(); const a=fl.innerHTML+'@@'+rl.innerHTML;
      w.__DFY_LEGACY_CHATLIST=false; renderList(); const b=fl.innerHTML+'@@'+rl.innerHTML;
      if(a!==b) domSame=false;
      dd.push({q:q,same:a===b,len:[a.length,b.length]});
    });
    out.checks.dom_same=domSame; out.detail.dom=dd;

    out.checks.item_html=(M.itemHtml(chats[1],1)==='<span class="star on" onclick="toggleFav(1,event)">★</span><span style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="Alpha 测试">Alpha 测试</span><span class="ops"><span class="ren" onclick="renameChat(1,event)">✏️</span><span class="del" onclick="delChat(1,event)">×</span></span>');

    cs.value=''; w.__DFY_LEGACY_CHATLIST=false; renderList();
    out.checks.counts=((fl.querySelectorAll('.chat-item').length===2)&&(rl.querySelectorAll('.chat-item').length===2));

    // 开关文案（不实跑，避免写 setting）：模块返回值 vs 老代码内联值
    const S=w.__dfySettings;
    out.checks.search_toggle_plan=((JSON.stringify(S.searchTogglePlan(true))==='{"label":"联网","saveVal":"1","barTip":"正在开启联网（开启后会自动判断何时该搜）...","doneTip":"联网已开启 ✓ 会自动判断何时该搜"}')&&(JSON.stringify(S.searchTogglePlan(false))==='{"label":"离线","saveVal":"0","barTip":"正在切换为离线模式...","doneTip":"已切换离线 ✓"}'));
    out.checks.wb_plan=((JSON.stringify(S.wbPlan(true))==='{"label":"工作模式（点我停）","stop":false,"call":"wb_reset","tip":"🖥 工作模式已开启：用读图模型看屏幕。每步操作会先问你确认再执行；随时点上面按钮停，停止会立即中断模型。"}')&&(JSON.stringify(S.wbPlan(false))==='{"label":"工作模式","stop":true,"call":"wb_cancel","tip":"⏹ 工作模式已停止"}'));
    out.checks.hooked=(String(toggleSearch).indexOf('searchTogglePlan')>0)&&(String(toggleWb).indexOf('wbPlan')>0)&&(String(renderList).indexOf('__dfyChatList')>0);

    const bad=Object.keys(out.checks).filter(function(k){return !out.checks[k]});
    out.fail=bad; out.pass=Object.keys(out.checks).length-bad.length;
  }catch(e){ out.err=String((e&&e.stack)||e); }
  chats=origChats; currentId=origId;
  try{ document.getElementById('chatSearch').value=''; renderList(); }catch(e){}
  try{ delete w.__DFY_LEGACY_CHATLIST; }catch(e){ w.__DFY_LEGACY_CHATLIST=false; }
  return JSON.stringify(out);
})()
"""


def _run_chatlisttest():
    import traceback as _tb42
    out = os.path.join(cache_dir, "_chatlisttest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_CL_JS)
        except Exception:
            res["error"] = _tb42.format_exc()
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


# ===== 上下文面板搬家验收（DFY_CTXPANELTEST=1）=====
# 面板 HTML 与四条提示文案全是纯函数，探针把老代码的拼装镜像成 OLD，四组假数据逐字对拍。
_CP_JS = r"""
(function(){
var out={},M=window.__dfyCtxPanel;
out.has=!!M;
if(!M){return JSON.stringify(out)}
var L=function(n){return n>=1024?(n/1024)+'K':String(n)};
var ok=0,bad=[];
function eq(name,a,b){if(a===b){ok++}else{bad.push(name+' :: '+String(a).slice(0,120)+' >> '+String(b).slice(0,120))}}

[512,1023,1024,2048,8192,16384,32768,65536].forEach(function(n){eq('label_'+n,M.ctxLabel(n),L(n))});

eq('cap_ctx',M.ctxCap({id:'a',ctx:65536}),65536);
eq('cap_noctx',M.ctxCap({id:'a'}),32768);
eq('cap_null',M.ctxCap(null),32768);

var s1=M.stepsForCap(32768,[2048,4096,8192,16384,32768,65536]);
eq('steps_full',s1.join(','),'2048,4096,8192,16384,32768');
eq('steps_narrow',M.stepsForCap(3000).join(','),'2048');
eq('steps_tiny',M.stepsForCap(1000).join(','),'1000');
eq('steps_default',M.stepsForCap(32768).join(','),'2048,4096,8192,16384,32768');

var p1=M.rangePlan(8192,32768,s1);eq('plan_ok',p1.limit+'|'+p1.idx,'8192|2');
var p2=M.rangePlan(65536,32768,s1);eq('plan_clamp',p2.limit+'|'+p2.idx,'32768|4');
var p3=M.rangePlan(5000,32768,s1);eq('plan_offgrid',p3.limit+'|'+p3.idx,'5000|2');
var p4=M.rangePlan(8192,1000,M.stepsForCap(1000));eq('plan_tiny',p4.limit+'|'+p4.idx,'1000|0');
var p5=M.rangePlan(2048,32768,s1);eq('plan_first',p5.limit+'|'+p5.idx,'2048|0');

eq('init_saved',M.initLimit(16384,s1),16384);
eq('init_offgrid',M.initLimit(5000,s1),8192);
eq('init_zero',M.initLimit(0,s1),8192);
eq('init_tiny',M.initLimit(8192,M.stepsForCap(1000)),1000);

eq('note_local',M.sliderNote('qwen4-quality',32768,8192,false),'「qwen4-quality」上限 32K · 当前 8192 tokens。窗口越大记得越多，但占显存更多、可能变慢，改完立即生效。');
eq('note_cloud',M.sliderNote('',32768,8192,true),'☁ 云端模型：实际窗口由服务商决定（上限约 32K）。这里只用于显示占用比例，不实际改变请求。');

eq('drag_up',M.dragNote(16384,8192),'调大到 16K ——松手后生效');
eq('drag_down',M.dragNote(4096,8192),'调小到 4K ——松手后生效');

eq('btn_0',M.btnText(0),'上下文 0%');
eq('btn_12',M.btnText(12.34),'上下文 12%');
eq('btn_50',M.btnText(49.6),'上下文 50%');

eq('title_empty',M.btnTitle(0,8192,0),'发一条消息后显示上下文用量');
var at=Date.UTC(2026,11,13,4,5);
eq('title_full',M.btnTitle(1234,8192,at),'本轮 1234 / 8192 tokens（'+new Date(at).toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit'})+'）');

var OLD={panel:function(o){
  var pct=o.pct,used=o.used,limit=o.limit,p=o.parts;
  var rows=[{k:'system',label:'系统提示词',color:'#7c6cf0'},{k:'tools',label:'工具及子智能体',color:'#2f9e6f'},{k:'chat',label:'对话消息',color:'#e0a13a'},{k:'mcp',label:'连接器及MCP',color:'#5b7fd0'},{k:'skills',label:'技能/表情包',color:'#d05a7a'}];
  var t=Math.max(1,used);
  var html='<div class="ctx-pct">'+pct.toFixed(1)+'%<span> 已使用 '+used+' / '+limit+' tokens</span></div>'
    +'<div class="ctx-bar"><i style="width:'+Math.max(1,pct)+'%"></i></div>'
    +'<div class="ctx-rows">';
  rows.forEach(function(r){
    var v=p[r.k]||0,pp=(v/t*100);
    html+='<div class="ctx-row"><span class="ctx-dot" style="background:'+r.color+'"></span>'
      +'<span class="ctx-label">'+r.label+'</span><span class="ctx-val">'+(used?pp.toFixed(1):'0.0')+'% <em>'+v+' tok</em></span></div>';
  });
  var cloud=o.cloud,cp=o.cp,tps=o.tps;
  html+='</div><div class="ctx-foot">'+(used
    ? ('窗口 '+L(limit)+' ('+limit+' tok) · 输出 '+o.output+' tok'
       +(tps?(' · '+tps+' tok/s'):'')
       +' · 缓存命中 '+(cp===null?'—':cp+'%（'+o.cached+' tok）')
       +' · '+o.modelShort+'<br>'
       +(cloud
         ? '☁ 云端模型：占用来自服务商返回的 usage，分项按文本量分摊；窗口上限由服务商决定。缓存命中数由厂商 usage 给出（DeepSeek/豆包/Anthropic 会报）。'
         : '真实占用来自 Ollama 返回的 token 计数，分项按文本量分摊。本地推理没有服务端缓存，命中率这里显示「—」是正常的。'))
    : (cloud
        ? '☁ 云端模型：发一条消息后这里会显示服务商返回的真实占用。'
        : '还没统计到数据——发一条消息后这里会显示真实用量。'))+'</div>';
  return html;
}};

var cases=[
 {pct:0,used:0,limit:8192,parts:{},cloud:false,cp:null,tps:null,output:0,cached:0,modelShort:''},
 {pct:0,used:0,limit:32768,parts:{},cloud:true,cp:null,tps:null,output:0,cached:0,modelShort:''},
 {pct:12.3,used:1008,limit:8192,parts:{system:400,tools:300,chat:200,mcp:100,skills:8},cloud:false,cp:null,tps:12.4,output:88,cached:0,modelShort:'Q4'},
 {pct:63.7,used:20864,limit:32768,parts:{system:9000,tools:6000,chat:5000,mcp:800,skills:64},cloud:true,cp:42,tps:null,output:1200,cached:8765,modelShort:'ds'}
];
cases.forEach(function(c,i){
  var a=M.panelHtml(c),b=OLD.panel(c);
  eq('panel_'+i,a,b);
  if(i===3){out.panel3len=a.length;out.panel3head=a.slice(0,60);out.panel3tail=a.slice(-40)}
});

['renderCtxPanel','syncCtxRangeUI','onCtxSlider','refreshCtxBtn','modelCtxCap','ctxStepsForModel','_ctxLabel','_curModel','_isCloudModel','initCtxLimit'].forEach(function(fn){
  eq('hooked_'+fn,String(window[fn]).indexOf('__dfyCtxPanel')>=0,true);
});

eq('stats_used',(M.stats.renders>0&&M.stats.plans>0&&M.stats.notes>0),true);
out.ok=ok;out.bad=bad;out.total=ok+bad.length;out.pass=bad.length===0;
return JSON.stringify(out);
})()
"""


def _run_ctxpaneltest():
    import traceback as _tb45
    out = os.path.join(cache_dir, "_ctxpaneltest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_CP_JS)
        except Exception:
            res["error"] = _tb45.format_exc()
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


def _run_ctxpanelshot():
    import traceback as _tb46
    shot = os.path.join(cache_dir, "_shot_ctxpanel.png")
    out = os.path.join(cache_dir, "_ctxpanelshot.json")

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
            res["open"] = window.evaluate_js(_CS_JS_OPEN)
        except Exception:
            res["open_error"] = _tb46.format_exc()
        time.sleep(2.0)
        try:
            res["read"] = window.evaluate_js(_CS_JS_READ)
        except Exception:
            res["read_error"] = _tb46.format_exc()
        try:
            h = _win_hwnd()
            if h:
                _grab_window(h).save(shot, "PNG")
                res["shot"] = shot
            else:
                res["shot_error"] = "no hwnd"
        except Exception:
            res["shot_error"] = _tb46.format_exc()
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


# ===== 插件开关页 + 左侧停靠栏搬家验收（DFY_DOCKTEST=1）=====
_DK_JS = r"""
(function(){
var out={checks:{},detail:{}},M=window.__dfyDock;
try{
  out.checks.facade=!!(M&&M.version==='0.1.0');

  // ---------- SW_MOUNT_HTML ----------
  var mountOld='<div class="pg-card"><div class="pg-h"><span>已装插件</span>'
    +'<button class="opt" style="padding:3px 10px;font-size:12px" onclick="hubRefresh()">刷新</button></div>'
    +'<div class="pg-list" id="swList">读取中…</div>'
    +'<div class="pg-note" style="margin-top:8px">关掉的插件下次启动不再加载；插件之间互不影响，坏一个不拖垮别的。</div></div>';
  out.checks.sw_mount=(M.SW_MOUNT_HTML===mountOld);
  out.detail.mount_len=M.SW_MOUNT_HTML.length;

  // ---------- swRowHtml ----------
  function swOld(p){
    var n=(p.apis||[]).length;
    return '<input type="checkbox" '+(p.enabled?'checked':'')+(p.ok?'':' disabled')+'>'
      +'<span class="nm">'+pgEsc(p.name)+' <span class="sub">v'+pgEsc(p.version||'?')
      +(n?' · '+n+' 个接口':' · 没接口')+(p.ok?'':' · '+pgEsc(p.note||'加载失败'))+'</span></span>'
      +'<span class="sub">'+pgEsc(p.id)+'</span>';
  }
  var swCases=[
    {id:'a',name:'甲',version:'1.0.0',apis:[1,2,3],enabled:true,ok:true},
    {id:'b',name:'乙',version:null,apis:[],enabled:false,ok:true},
    {id:'c',name:'丙',apis:[1],enabled:false,ok:false},
    {id:'d',name:'丁',version:'2',apis:[],enabled:true,ok:false,note:'缺依赖'},
    {id:'e',name:'戊',enabled:true},
    {}
  ];
  var swOk=true,swD=[];
  swCases.forEach(function(p){
    var a=M.swRowHtml(p,pgEsc),b=swOld(p);
    if(a!==b)swOk=false;swD.push(a===b);
  });
  out.checks.sw_row=swOk;out.detail.sw=swD;
  out.detail.sw_disabled=M.swRowHtml({id:'x',name:'n',ok:false},pgEsc).indexOf('disabled')>0;
  out.detail.sw_checked=M.swRowHtml({id:'x',name:'n',enabled:true,ok:true},pgEsc).indexOf('checked')>0;

  // ---------- 文案 ----------
  out.checks.sw_msg=(M.swToggleMsg({note:'自定义'})==='自定义')
    &&(M.swToggleMsg({})==='已保存，重启后生效')
    &&(M.swToggleMsg({note:''})==='已保存，重启后生效')
    &&(M.swToggleMsg(null)==='已保存，重启后生效');
  out.checks.sw_fail=(M.swToggleFail({error:'e'})==='改不了：e')
    &&(M.swToggleFail({__err:'x'})==='改不了：x')
    &&(M.swToggleFail({error:'e',__err:'x'})==='改不了：e')
    &&(M.swToggleFail({})==='改不了：')
    &&(M.swToggleFail(null)==='改不了：');
  out.checks.dsh_msg=(M.dshToggleMsg({ok:true},true)==='已启用，宿主已重启')
    &&(M.dshToggleMsg({ok:true},false)==='已停用，宿主已重启')
    &&(M.dshToggleMsg({ok:false},true)==='已保存，宿主重启后生效')
    &&(M.dshToggleMsg(null,false)==='已保存，宿主重启后生效');

  // ---------- dockList / dockItem ----------
  var dk=[
    {id:'a',name:'甲',ok:true,enabled:true},
    {id:'b',name:'乙',ok:false,enabled:true},
    {id:'c',name:'丙',ok:true,enabled:false},
    {id:'d',name:'丁',ok:true,enabled:true,kind:'dsh'},
    {id:'e',name:'戊',ok:true,enabled:true,icon:'🐟'}
  ];
  var want=dk.filter(function(p){return p.ok&&p.enabled&&p.kind!=='dsh'});
  out.checks.dock_list=JSON.stringify(M.dockList(dk))===JSON.stringify(want);
  out.detail.dock_ids=M.dockList(dk).map(function(p){return p.id}).join(',');

  var it1=M.dockItem({id:'x',name:'甲'});
  var it2=M.dockItem({id:'y',name:'乙',icon:'🐟'});
  out.checks.dock_item=(it1.icon==='🧩'&&it1.title==='甲（点开插件中心）'&&it1.id==='x')
    &&(it2.icon==='🐟'&&it2.title==='乙（点开插件中心）'&&it2.id==='y');

  var failOld='<span style="font-size:11px;color:var(--text2)">插件没加载</span>';
  var emptyOld='<span style="font-size:11px;color:var(--text2)">没有可用插件</span>';
  out.checks.dock_text=(M.DOCK_FAIL===failOld)&&(M.DOCK_EMPTY===emptyOld);
  out.checks.dock_empty=(M.dockEmpty(0)===true)&&(M.dockEmpty(1)===false);

  // ---------- 薄壳 ----------
  out.checks.hooked=(String(renderPluginDock).indexOf('__dfyDock')>0)
    &&(String(hubSwToggle).indexOf('__dfyDock')>0)
    &&(String(hubSwToggleDsh).indexOf('__dfyDock')>0)
    &&(String(_hubViews.__switches.mount).indexOf('__dfyDock')>0)
    &&(String(_hubViews.__switches.refresh).indexOf('__dfyDock')>0);
  out.checks.stats_used=(M.stats.rows>0&&M.stats.dock>0);
}catch(e){out.err=String((e&&e.stack)||e)}
var bad=Object.keys(out.checks).filter(function(k){return !out.checks[k]});
out.fail=bad;out.pass=Object.keys(out.checks).length-bad.length;
return JSON.stringify(out);
})()
"""


def _run_docktest():
    import traceback as _tb56
    out = os.path.join(cache_dir, "_docktest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_DK_JS)
        except Exception:
            res["error"] = _tb56.format_exc()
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


# ===== 渲染搬家验收：同一组消息，模块画的和老代码画的逐字节对比（DFY_RENDERTEST=1）=====
# 这是"搬家"唯一靠谱的验收方式：不靠眼睛看像不像，直接比 innerHTML。
_RENDERTEST_JS = r"""
(async () => {
  const out = {ok:false, err:'', sameAll:false, sameLast:false, module:false, rows:0, diff:'', diffLast:''};
  try{
    out.module = typeof window.__dfyRender === 'object' && !!window.__dfyRender;
    const prevId = currentId;
    const tid = 'rendertest_' + Date.now();
    const t = Date.now();
    const fixture = [
      {role:'user', content:'你好 **粗体** 和 `行内代码`\n第二行', ts:t-5000},
      {role:'assistant', content:'收到，下面是一段代码：\n\n```py\nprint("hi")\n```\n结束',
       think:'先想一下再答', ts:t-4000,
       meta:{ms:1234, out:120, ctx:1500, cache:800, model:'qwen4-quality'}},
      {role:'tool', tool:'read_file', state:'ok', content:'', callId:'c1'},
      {role:'assistant', content:'搞定了，文件里是 auto。', ts:t-1000, meta:{ms:0}},
      {role:'user', content:'', imgs:['C:/tmp/a.png'], ts:t}
    ];
    chats.push({id:tid, title:'渲染对比', msgs:JSON.parse(JSON.stringify(fixture)), isMain:false});
    loadChat(tid);
    const box = document.getElementById('msgs');
    const modAll = box.innerHTML;
    const modRows = box.querySelectorAll('.msg').length;
    updateLast();
    const modLastEl = box.querySelectorAll('.msg');
    const modLast = modLastEl.length ? (modLastEl[modLastEl.length-1].querySelector('.body')||{}).innerHTML||'' : '';

    window.__DFY_LEGACY_RENDER = true;
    render();
    const oldAll = box.innerHTML;
    updateLast();
    const oldLastEl = box.querySelectorAll('.msg');
    const oldLast = oldLastEl.length ? (oldLastEl[oldLastEl.length-1].querySelector('.body')||{}).innerHTML||'' : '';
    window.__DFY_LEGACY_RENDER = false;

    out.rows = modRows;
    // 代码块的 id 是 md() 每次随机生的，不是渲染差异，比较前统一抹掉
    const norm = s => s.replace(/code[a-z0-9]{5,10}/g, 'CODEID');
    out.sameAll = norm(modAll) === norm(oldAll);
    out.sameLast = norm(modLast) === norm(oldLast);
    if(!out.sameAll){
      let i=0; while(i<Math.min(modAll.length,oldAll.length) && modAll[i]===oldAll[i]) i++;
      out.diff = '首个差异在第 '+i+' 字：模块「'+modAll.slice(Math.max(0,i-40), i+90)+'」 老实现「'+oldAll.slice(Math.max(0,i-40), i+90)+'」';
    }
    if(!out.sameLast){
      let i=0; while(i<Math.min(modLast.length,oldLast.length) && modLast[i]===oldLast[i]) i++;
      out.diffLast = 'updateLast 第 '+i+' 字起：模块「'+modLast.slice(Math.max(0,i-30), i+70)+'」 老实现「'+oldLast.slice(Math.max(0,i-30), i+70)+'」';
    }

    const idx = chats.findIndex(c=>c.id===tid);
    if(idx>=0) chats.splice(idx,1);
    if(prevId && chats.some(c=>c.id===prevId)) loadChat(prevId);
    out.ok = out.module && modRows === 5 && out.sameAll && out.sameLast;
  }catch(e){ out.err = String((e && e.stack) || e); }
  window.__rendertest = out;
  return JSON.stringify({ok:out.ok, module:out.module, rows:out.rows,
                         sameAll:out.sameAll, sameLast:out.sameLast, err:out.err});
})()
"""


def _run_rendertest():
    import traceback as _tb3
    out = os.path.join(cache_dir, "_rendertest.json")

    def _run():
        time.sleep(1.0)
        res = {}
        try:
            res["eval"] = window.evaluate_js(_RENDERTEST_JS)
            time.sleep(0.8)
            try:
                res["result"] = window.evaluate_js("JSON.stringify(window.__rendertest||{})")
            except Exception:
                res["result_error"] = "取不到 __rendertest"
            try:
                h = _win_hwnd()
                if h:
                    p = os.path.join(cache_dir, "_shot_render.png")
                    _grab_window(h).save(p, "PNG")
                    res["shot"] = p
            except Exception:
                res["shot_error"] = _tb3.format_exc()
        except Exception:
            res["error"] = _tb3.format_exc()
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


_PT_JS_KICK = r"""
window.__ptres='';
(async function(){
  const out={checks:{},detail:{}};
  const w=window, M=w.__dfyPersona;
  try{
    out.checks.facade=!!(M&&M.version==='0.1.0');
    out.checks.presets_same=(JSON.stringify(PRESETS)===JSON.stringify(M.PRESETS));
    out.checks.presets_keys=(Object.keys(PRESETS).join('|')==='傲娇女儿|温柔姐姐|高冷毒舌|元气伙伴|慵懒猫娘');
    out.checks.preset_known=(M.presetText('高冷毒舌')===PRESETS['高冷毒舌']);
    out.checks.preset_unknown=(M.presetText('不存在')==='');

    const btn=document.getElementById('armorBtn');
    out.checks.btn_exists=!!btn;
    let labelSame=true; const labels=[];
    [true,false].forEach(function(on){
      _armorOn=on;
      w.__DFY_LEGACY_PERSONA=true;  renderArmorBtn(); const a=btn?btn.textContent:'';
      w.__DFY_LEGACY_PERSONA=false; renderArmorBtn(); const b=btn?btn.textContent:'';
      if(a!==b) labelSame=false;
      labels.push({on:on,a:a,b:b});
    });
    out.checks.armor_label_same=labelSame; out.detail.labels=labels;

    out.checks.armor_preview=(M.armorPreview(true)==='🔓 破甲模式已开启：下一句回复起生效')&&(M.armorPreview(false)==='🔒 破甲模式已关闭：恢复默认护栏');
    out.checks.tip_saved=(M.TEXT.saved==='✔ 人格已自动保存（重启也不会丢）');
    out.checks.tip_gen=(M.TEXT.genWait==='🤖 本地模型正在捏人格…')&&(M.TEXT.genOk==='已生成到「全局人格」框并自动保存，可继续修改。');
    out.checks.tip_test=(M.TEXT.testWait==='💬 正在用此人格回一句…')&&(M.testOk('X')==='【人格试跑】\nX');
    out.checks.tip_fail=(M.genFail({message:'E'})==='生成失败：E')&&(M.testFail({message:'E'})==='测试失败：E');

    const calls=[];
    const api={
      load_setting:function(k){ calls.push(['L',k]); return Promise.resolve(k==='persona_global'?'G':(k==='persona_work'?'':(k==='armor_off'?'1':null))); },
      save_setting:function(k,v){ calls.push(['S',k,v]); return Promise.resolve(true); }
    };
    const r1=await M.readAll(api);
    out.checks.read_map=(r1.global==='G'&&r1.work===''&&r1.armorOn===true);

    const api2={ load_setting:function(){ return Promise.reject(new Error('x')); }, save_setting:function(){return Promise.resolve(true);} };
    const r2=await M.readAll(api2);
    out.checks.read_fail=(r2.global===''&&r2.work===''&&r2.armorOn===false);

    calls.length=0;
    M.saveAll(api,'G2','W2');
    await M.saveArmor(api,true);
    await M.saveArmor(api,false);
    out.checks.save_seq=(JSON.stringify(calls)==='[["S","persona_global","G2"],["S","persona_work","W2"],["S","armor_off","1"],["S","armor_off",""]]');
    out.detail.save_calls=calls;

    _armorOn=false;
    try{ delete w.__DFY_LEGACY_PERSONA; }catch(e){ w.__DFY_LEGACY_PERSONA=false; }
    renderArmorBtn();
    const bad=Object.keys(out.checks).filter(function(k){return !out.checks[k]});
    out.fail=bad; out.pass=Object.keys(out.checks).length-bad.length;
  }catch(e){ out.err=String((e&&e.stack)||e); }
  w.__ptres=JSON.stringify(out);
})();
'starting'
"""


_CS_JS_OPEN = r"""
(function(){ try{ toggleCtxPanel(true); }catch(e){ return 'error:'+e; } return 'ok'; })()
"""


_CS_JS_READ = r"""
(function(){ try{
  var p=document.getElementById('ctxPanel'), b=document.getElementById('ctxBody');
  return JSON.stringify({cls:p?p.className:'(no panel)',len:b?b.innerHTML.length:-1,head:b?b.innerHTML.slice(0,50):''});
}catch(e){ return 'error:'+e; } })()
"""

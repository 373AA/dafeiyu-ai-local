# -*- coding: utf-8 -*-
# 从 大肥鱼AI.py 迁出的验收探针（A 包，2026-12-15）。
# 本文件由 dfy_probes.load() exec 进主模块命名空间，因此可直接用主程序里的
# 业务函数、os、路径变量；改名或删函数前先确认没有探针在用。

# ===== 传输层验收（DFY_TRANSPORTTEST=1）=====
# 一、rawOnce（__DFY_LEGACY_CHAT 那条路）与 parseStream 喂同一份 NDJSON，看累计结果是否一致；
#     HTTP 500 / abort 两个错误分支。
# 二、工具策略：模块默认是 'ask'，启动时从后端 tools_policy.json 同步；这里验它真的变成了文件里的值。
_TRANSPORTTEST_JS = r"""
(() => {
  const out = {ok:false, err:'', checks:{}, detail:{}, stage:'start'};
  window.__transporttest = out;

  const CHUNKS = [
    '{"message":{"content":"你"}}\n',
    '{"message":{"thinking":"想一想"}}\n{"message":{"content":"好"}}\n',
    '{"message":{"tool_calls":[{"id":"a","type":"function","function":{"name":"read_file","arguments":"{}"}}]}}\n',
    '{"message":{"tool_calls":[{"id":"b","type":"function","function":{"name":"list_dir","arguments":"{}"}}]}}\n',
    '{"done":true,"prompt_eval_count":100,"eval_count":10,"prompt_cache_count":3}\n'
  ];
  const mkRes = () => {
    const enc = new TextEncoder();
    const stream = new ReadableStream({
      start(c) { for (const s of CHUNKS) c.enqueue(enc.encode(s)); c.close() }
    });
    return new Response(stream, {status: 200, headers: {'Content-Type': 'application/x-ndjson'}});
  };

  (async () => {
    const oldFetch = window.fetch;
    try {
      const C = window.__dfyChat;
      if (!C || typeof C.rawOnce !== 'function') throw new Error('没有 __dfyChat.rawOnce');

      // ---- 1) 同一份流：rawOnce vs parseStream
      let usageCall = null;
      const ai = {content:'', think:'', _t0: 1000};
      window.fetch = () => Promise.resolve(mkRes());
      const r1 = await C.rawOnce({
        url:'http://x/api/chat', body:{}, wantThink:true, ai:ai, model:'m1',
        onTick: function(){}, applyUsage: function(p,e,c,ms){ usageCall=[p,e,c,ms] },
        now: function(){ return 1900 }
      });
      const r2 = await C.parseStream(mkRes(), {});
      window.fetch = oldFetch;

      out.detail.raw = {content:ai.content, think:ai.think, calls:(r1.tool_calls||[]).map(c=>c.id).join(','), meta:ai.meta};
      out.detail.parsed = {content:r2.content, think:r2.thinking, calls:(r2.tool_calls||[]).map(c=>c.id).join(','), usage:r2.usage};
      out.checks.content_same = ai.content === r2.content && ai.content === '你好';
      out.checks.think_same = ai.think === r2.thinking && ai.think === '想一想';
      out.checks.toolcalls_replace = (r1.tool_calls||[]).length === 1 && r1.tool_calls[0].id === 'b'
        && (r2.tool_calls||[]).length === 1 && r2.tool_calls[0].id === 'b';
      out.checks.usage_same = !!r2.usage && r2.usage.prompt === 100 && r2.usage.eval === 10 && r2.usage.cache === 3;
      out.checks.raw_meta = !!ai.meta && ai.meta.ctx === 100 && ai.meta.out === 10 && ai.meta.cache === 3 && ai.meta.ms === 900;
      out.checks.raw_apply_usage = JSON.stringify(usageCall) === JSON.stringify([100,10,3,900]);

      // ---- 2) HTTP 500
      window.fetch = () => Promise.resolve(new Response('boom', {status: 500}));
      const ai500 = {content:'', think:''};
      const r500 = await C.rawOnce({url:'http://x', body:{}, wantThink:false, ai:ai500, model:'m',
        onTick:function(){}, applyUsage:function(){}});
      out.checks.http500 = r500.stopped === true && r500.error === 'HTTP 500' && ai500.content === '';

      // ---- 3) abort：正文追加「已停止」，不算错误
      const ac = new AbortController();
      window.fetch = function (u, o) {
        if (o && o.signal && o.signal.aborted) return Promise.reject(new DOMException('aborted', 'AbortError'));
        return Promise.resolve(mkRes());
      };
      ac.abort();
      const aiAb = {content:'前半句', think:''};
      const rab = await C.rawOnce({url:'http://x', body:{}, signal:ac.signal, wantThink:false, ai:aiAb, model:'m',
        onTick:function(){}, applyUsage:function(){}});
      out.checks.abort = rab.error === null && rab.stopped === true && aiAb.content === '前半句\n\n*[已停止]*';

      // ---- 4) 工具策略：默认 ask 已被后端文件覆盖（手动同步一次，再验自动同步的结果）
      let syncRes = null;
      if (window.DFY && window.DFY.tools && window.DFY.tools.syncPolicy) {
        syncRes = await window.DFY.tools.syncPolicy();
      }
      const pol = (window.DFY && window.DFY.tools && window.DFY.tools.getPolicy) ? window.DFY.tools.getPolicy() : null;
      out.detail.policy = pol;
      out.detail.syncRes = syncRes;
      out.checks.policy_synced = !!pol && pol.policy !== 'ask' && Array.isArray(pol.trusted);
      out.checks.legacy_switch = typeof C.legacyOn === 'function' && C.legacyOn() === false;

      out.stage = 'done';
    } catch (e) {
      out.err = String((e && e.stack) || e);
    } finally {
      try { window.fetch = oldFetch } catch (e) {}
      out.ok = Object.keys(out.checks).every(k => out.checks[k]) && !out.err;
      out.stage = 'done';
    }
  })();
})()
"""


def _run_transporttest():
    import traceback as _tb17
    out = os.path.join(cache_dir, "_transporttest.json")

    def _run():
        time.sleep(4.0)
        res = {}
        try:
            window.evaluate_js(_TRANSPORTTEST_JS)
            for _i in range(12):
                time.sleep(1.0)
                try:
                    raw = window.evaluate_js("JSON.stringify(window.__transporttest||{})")
                    res["result"] = raw
                    if raw and '"stage":"done"' in raw.replace(" ", ""):
                        break
                except Exception:
                    pass
        except Exception:
            res["error"] = _tb17.format_exc()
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
        threading.Thread(target=lambda: (time.sleep(15.0), _run()), daemon=True).start()


# ===== 模型层验收（DFY_MODELTEST=1）=====
# 一、纯函数逐条比：短名 / 重模型 / 保活时长 / 能力判定 / 窗口解析 / 体积格式
# 二、/api/tags + /api/show + /api/ps 三个假响应喂两边，比 rows 与 _MODEL_SCAN
# 三、下拉 option 文本、头部徽标、目录芯片：老函数写 DOM vs 模块产文本，逐字相等
# 四、切换模型的调用顺序（重模型先卸、云端不预热改探能力、save 在预热之后）
# 五、目录里点「设为当前」的调用顺序
_MODELTEST_JS = r"""
(() => {
  const out = {ok:false, err:'', checks:{}, detail:{}, stage:'start'};
  window.__modeltest = out;

  const j = (x) => JSON.stringify(x);
  const setL = (v) => { window.__DFY_LEGACY_MODEL = v };
  const sel = () => document.getElementById('modelSel');
  const metaEl = () => document.getElementById('modelMeta');

  (async () => {
    const oldFetch = window.fetch;
    const bakSel = sel() ? sel().innerHTML : '';
    const bakMetaText = metaEl() ? metaEl().textContent : '';
    const bakMetaTitle = metaEl() ? metaEl().title : '';
    const bakMetaClick = metaEl() ? metaEl().onclick : null;
    const bakModels = MODELS.slice();
    const bakModel = MODEL;
    try {
      const M = window.__dfyModel;
      if (!M) throw new Error('没有 __dfyModel');

      // ---- 1) 纯函数：legacy 开 → 老结果；legacy 关 → 模块结果
      const cmp1 = (fn) => { setL(true); const a = fn(); setL(false); const b = fn(); return [a, b] };

      const NAMES = ['qwen35:9b-vision','qwen35:9b-text','qwen35:9b','qwen3.6:35b','llama3:8b',
                     'verylongmodelname-xx:latest','qwen4:35b','glm-4-flash'];
      const sn = cmp1(() => NAMES.map(n => _shortOf(n)));
      out.detail.short = sn[1];
      out.checks.short_names = j(sn[0]) === j(sn[1]) && sn[1][0] === '蒸馏9B视' && sn[1][2] === '蒸馏9B'
        && sn[1][3] === '深度ProMax' && sn[1][6] === 'qwen4' && sn[1][5] === 'verylongmode…';

      const hv = cmp1(() => NAMES.map(n => _heavyModel(n)));
      out.checks.heavy_same = j(hv[0]) === j(hv[1]) && hv[1][3] === true && hv[1][4] === false;

      const ka = cmp1(() => NAMES.map(n => _keepAliveFor(n)));
      out.checks.keepalive_same = j(ka[0]) === j(ka[1]) && ka[1][3] === '15m' && ka[1][4] === '60m';

      const SHOWS = [
        {capabilities:['vision','thinking','tools'], model_info:{'llama.context_length':131072}},
        {capabilities:[], model_info:{'clip.has_vision_encoder':true}, context:8192},
        {capabilities:[], model_info:{}, details:{}},
        {model_info:{'qwen2.context_length':4096}}
      ];
      const IDS = ['m0','m1','qwen3:8b','m3'];
      const capsOld = SHOWS.map((s,i) => M.capsFromShow(s, IDS[i]));
      setL(true);
      const capsL = SHOWS.map((s,i) => _capsFromShow(s, IDS[i]));
      setL(false);
      out.detail.caps = capsL;
      out.checks.caps_same = j(capsL) === j(capsOld);

      const ctxOld = SHOWS.map(s => M.ctxFromShow(s));
      setL(true);
      const ctxL = SHOWS.map(s => _ctxFromShow(s));
      setL(false);
      out.checks.ctx_same = j(ctxL) === j(ctxOld) && ctxL[0] === 131072 && ctxL[3] === 4096;

      setL(true);
      const gbL = [0, 1234567, 1073741824*2.5].map(n => _fmtGB(n));
      setL(false);
      const gbN = [0, 1234567, 1073741824*2.5].map(n => M.fmtGB(n));
      out.checks.fmtgb_same = j(gbL) === j(gbN) && gbN[1] === '1M' && gbN[2] === '2.5G';

      // ---- 2) detect：假 api/tags + api/show + api/ps
      const TAGS = {models:[
        {name:'qwen3.6:35b', size: 21474836480},
        {name:'llama3:8b', size: 4831838208},
        {name:'', size: 1}
      ]};
      const SHOW = {
        'qwen3.6:35b': {capabilities:['thinking','tools'], model_info:{'q.context_length':262144}, details:{quantization_level:'Q4_K_M', family:'qwen3', parameter_size:'35B'}},
        'llama3:8b': {capabilities:['tools'], model_info:{'llama.context_length':8192}, details:{quantization_level:'Q4_0', family:'llama', parameter_size:'8B'}}
      };
      const PS = {models:[{name:'llama3:8b', size_vram: 5368709120}]};
      window.fetch = function (u, o) {
        const s = String(u);
        if (s.indexOf('/api/tags') >= 0) return Promise.resolve(new Response(j(TAGS), {status:200}));
        if (s.indexOf('/api/ps') >= 0) return Promise.resolve(new Response(j(PS), {status:200}));
        let id = '';
        try { id = JSON.parse((o && o.body) || '{}').model || '' } catch (e) {}
        return Promise.resolve(new Response(j(SHOW[id] || {}), {status:200}));
      };
      setL(false);
      const rowsNew = await M.detect({api:'http://x', cloud: cloudEnabled, fetch:window.fetch.bind(window)});
      setL(true);
      const rowsOld = await detectModels();
      setL(false);
      window.fetch = oldFetch;
      out.detail.rows = rowsNew;
      out.detail.rowsOld = rowsOld;
      out.checks.detect_rows = j(rowsNew) === j(rowsOld) && rowsNew.length === 2
        && rowsNew[0].ctx === 262144 && rowsNew[0].thinking === true && rowsNew[0].loaded === false
        && rowsNew[1].loaded === true && rowsNew[1].vram === 5368709120 && rowsNew[1].quant === 'Q4_0'
        && rowsNew[1].ctx === 8192 && rowsNew[1].param === '8B';
      out.checks.detect_scan = M.scan.rows.length === 2 && M.scan.err === '' && (new Date(M.scan.at)).getTime() > 0;

      // ---- 3) 下拉：老 refreshModelSel 写 DOM vs 模块产文本
      const TEST_MODELS = [
        {id:'a', short:'甲', full:'甲（10G）', ctx:32768, vision:true, thinking:true, tools:true, cloud:false},
        {id:'b', short:'乙', full:'乙（已装）', ctx:65536, vision:false, thinking:true, tools:false, cloud:true},
        {id:'c', short:'丙', full:'丙（5G）', ctx:8192, vision:false, thinking:false, tools:false, cloud:false}
      ];
      const dump = () => Array.from(sel().options).map(o => o.textContent + '|' + o.value + '|' + o.selected);
      const modes = ['normal','pro'];
      const domRes = {}, modRes = {};
      for (const md of modes) {
        MODELS.splice(0, MODELS.length, ...TEST_MODELS);
        MODEL = 'b'; displayMode = md;
        setL(true); refreshModelSel(); domRes[md] = dump();
        setL(false); refreshModelSel(); modRes[md] = dump();
      }
      out.detail.options = modRes;
      out.checks.options_same = j(domRes) === j(modRes);
      out.checks.options_text = modRes['normal'][0] === '甲  👁💭|a|false'
        && modRes['normal'][1] === '☁ 乙  💭|b|true'
        && modRes['pro'][0] === '甲（10G）  👁💭|a|false';

      // ---- 4) 头部徽标
      const metaDump = () => metaEl() ? (metaEl().textContent + '||' + metaEl().title) : 'n/a';
      MODELS.splice(0, MODELS.length, ...TEST_MODELS);
      MODEL = 'b';
      setL(true); syncModelMeta(); const mdOld = metaDump();
      setL(false); syncModelMeta(); const mdNew = metaDump();
      MODEL = 'zzz';   // 不在清单里：老代码清空文字、不动 title
      setL(true); syncModelMeta(); const missOld = metaDump();
      setL(false); syncModelMeta(); const missNew = metaDump();
      out.detail.meta = [mdOld, mdNew, missOld, missNew];
      out.checks.meta_same = mdOld === mdNew && missOld === missNew
        && mdNew.indexOf('64K') === 0 && mdNew.indexOf('☁ 云端模型') > 0;

      // ---- 5) 目录芯片
      const chipModels = [
        {id:'x', ctx:32768, vision:true, thinking:false, tools:true, quant:'Q4_K_M', param:'35B', size:21474836480, loaded:true, vram:5368709120},
        {id:'y', ctx:8192, vision:false, thinking:false, tools:false, quant:'', param:'', size:0, loaded:false, vram:0}
      ];
      setL(true);
      const chL = chipModels.map(m => _mdlChips(m));
      setL(false);
      const chN = chipModels.map(m => M.chips(m, {ctxLabel:_ctxLabel, esc:pgEsc}));
      out.detail.chips = chN;
      out.checks.chips_same = j(chL) === j(chN) && chN[1].indexOf('未加载') > 0 && chN[0].indexOf('在场 · 显存 5.0G') > 0;

      // ---- 6) change 的顺序
      const seqRunner = () => {
        const seq = [];
        return {
          seq,
          host: (prev, next, cloud) => ({
            prev, next, cloud,
            setModel: (v) => seq.push('set:' + v),
            unload: async (id) => { seq.push('unload:' + id) },
            preload: async () => { seq.push('preload') },
            probe: async (id) => { seq.push('probe:' + id) },
            paint: () => { seq.push('paint') },
            save: async (v) => { seq.push('save:' + v) },
            initCtx: async () => { seq.push('initCtx') }
          })
        };
      };
      const s1 = seqRunner(); await M.change(s1.host('qwen4:35b', 'qwen3:8b', false));
      const s2 = seqRunner(); await M.change(s2.host('qwen3:8b', 'llama3:8b', false));
      const s3 = seqRunner(); await M.change(s3.host('llama3:8b', 'llama3:8b', false));
      const s4 = seqRunner(); await M.change(s4.host('glm-4-flash', 'glm-4.7-flash', true));
      out.detail.change = [s1.seq, s2.seq, s3.seq, s4.seq];
      out.checks.change_heavy = j(s1.seq) === j(['set:qwen3:8b','unload:qwen4:35b','preload','save:qwen3:8b','initCtx']);
      out.checks.change_light = j(s2.seq) === j(['set:llama3:8b','preload','save:llama3:8b','initCtx'])
        && j(s3.seq) === j(['set:llama3:8b','preload','save:llama3:8b','initCtx']);
      out.checks.change_cloud = j(s4.seq) === j(['set:glm-4.7-flash','probe:glm-4.7-flash','paint','save:glm-4.7-flash','initCtx']);

      // ---- 7) pick 的顺序
      const pk = [];
      await M.pick('qwen3.6:35b', {
        setModel: (v) => pk.push('set:' + v),
        refresh: () => pk.push('refresh'),
        changeModel: () => pk.push('change'),
        reload: () => pk.push('reload'),
        toast: (s) => pk.push('toast:' + s)
      });
      out.detail.pick = pk;
      out.checks.pick_order = j(pk) === j(['set:qwen3.6:35b','refresh','change','reload','toast:已切到 qwen3.6:35b']);

      // ---- 8) syncInstalled：云端直接刷徽标、本地清单为空时不覆盖
      const sy = {refresh:0, ctx:0, meta:0, fetch:0};
      const host0 = {api:'http://x', cloud:false, models:[{id:'keep'}], preset:[], getModel:() => 'keep',
        setModel: () => {}, refresh: () => { sy.refresh++ }, syncCtx: () => { sy.ctx++ },
        syncMeta: () => { sy.meta++ },
        fetch: () => Promise.resolve(new Response(j({models:[]}), {status:200}))};
      await M.syncInstalled(host0);
      out.checks.sync_empty_keep = host0.models.length === 1 && host0.models[0].id === 'keep' && sy.refresh === 0;

      // 云端模式：只刷徽标，绝不去拉本地 Ollama 清单（否则下拉会被代理清单顶掉）
      const syc = {refresh:0, ctx:0, meta:0, fetch:0};
      const hostC = {api:'http://x', cloud:true, models:[{id:'keep2', short:'云甲'}], preset:[], getModel:() => 'keep2',
        setModel: () => {}, refresh: () => { syc.refresh++ }, syncCtx: () => { syc.ctx++ },
        syncMeta: () => { syc.meta++ },
        fetch: () => { syc.fetch++; return Promise.resolve(new Response(j({models:[]}), {status:200})) }};
      await M.syncInstalled(hostC);
      out.detail.syncCloud = syc;
      out.checks.sync_cloud = j(hostC.models.map(m => m.id)) === j(['keep2']) && syc.meta === 1
        && syc.refresh === 0 && syc.ctx === 0 && syc.fetch === 0;

      const host1 = {api:'http://x', cloud:false, models:[{id:'old'}], preset:[{id:'llama3:8b', short:'短名', full:'短名（8B）'}],
        getModel: () => 'old', setModel: (v) => { host1.picked = v },
        refresh: () => { sy.refresh++ }, syncCtx: () => { sy.ctx++ }, syncMeta: () => { sy.meta++ },
        fetch: function (u) {
          if (String(u).indexOf('/api/tags') >= 0) return Promise.resolve(new Response(j(TAGS), {status:200}));
          if (String(u).indexOf('/api/ps') >= 0) return Promise.resolve(new Response(j({models:[]}), {status:200}));
          return Promise.resolve(new Response(j({capabilities:['tools']}), {status:200}));
        }};
      await M.syncInstalled(host1);
      out.detail.sync = {ids: host1.models.map(m => m.id), picked: host1.picked, refresh: sy.refresh, ctx: sy.ctx};
      out.checks.sync_apply = host1.models.length === 2 && host1.models[0].id === 'qwen3.6:35b'
        && host1.models[1].short === '短名' && host1.picked === 'qwen3.6:35b'
        && sy.refresh === 1 && sy.ctx === 1;

      out.checks.stats_wired = M.stats.detects >= 2 && M.stats.syncs >= 1 && M.stats.changes === 4 && M.stats.picks === 1;
      out.checks.legacy_switch = typeof M.legacyOn === 'function' && M.legacyOn() === false;

      out.stage = 'done';
    } catch (e) {
      out.err = String((e && e.stack) || e);
    } finally {
      try { window.fetch = oldFetch } catch (e) {}
      try { setL(false) } catch (e) {}
      try { MODELS.splice(0, MODELS.length, ...bakModels) } catch (e) {}
      try { MODEL = bakModel } catch (e) {}
      try { if (sel()) sel().innerHTML = bakSel } catch (e) {}
      try { if (metaEl()) { metaEl().textContent = bakMetaText; metaEl().title = bakMetaTitle; metaEl().onclick = bakMetaClick } } catch (e) {}
      out.ok = Object.keys(out.checks).every(k => out.checks[k]) && !out.err;
      out.stage = 'done';
    }
  })();
})()
"""


def _run_modeltest():
    import traceback as _tb18
    out = os.path.join(cache_dir, "_modeltest.json")

    def _run():
        time.sleep(4.0)
        res = {}
        try:
            window.evaluate_js(_MODELTEST_JS)
            for _i in range(15):
                time.sleep(1.0)
                try:
                    raw = window.evaluate_js("JSON.stringify(window.__modeltest||{})")
                    res["result"] = raw
                    if raw and '"stage":"done"' in raw.replace(" ", ""):
                        break
                except Exception:
                    pass
        except Exception:
            res["error"] = _tb18.format_exc()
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
        threading.Thread(target=lambda: (time.sleep(15.0), _run()), daemon=True).start()


# ===== 设置页外壳验收（DFY_SETTINGSTEST=1）=====
# 一、四个页签：老 switchTab 写 DOM vs 模块 tabPlan 计划执行，逐项相等（含要拉什么数据）
# 二、打开设置页读三个开关：老 openSettings 的勾选结果 vs 模块 readState 的 apply 序列；
#     中途抛错时两边都停在原地
# 三、头像边框、主题解析、切主题的调用顺序
_SETTINGSTEST_JS = r"""
(() => {
  const out = {ok:false, err:'', checks:{}, detail:{}, stage:'start'};
  window.__settingstest = out;

  const j = (x) => JSON.stringify(x);
  const setL = (v) => { window.__DFY_LEGACY_SETTINGS = v };
  const $ = (id) => document.getElementById(id);

  const dumpTabs = () => ({
    stabs: ['stab-general','stab-persona','stab-cloud','stab-tools'].map(id => { const e = $(id); return e ? e.classList.contains('on') : null }),
    pages: ['page-general','page-persona','page-cloud','page-tools'].map(id => { const e = $(id); return e ? e.style.display : null }),
    upd: $('setUpdateRow') ? $('setUpdateRow').style.display : null
  });

  (async () => {
    const bakTheme = (typeof themeMode !== 'undefined') ? themeMode : 'auto';
    const bakAuto = $('autoCheck') ? $('autoCheck').checked : null;
    const bakAuto2 = $('autoUpdate') ? $('autoUpdate').checked : null;
    const bakDump = dumpTabs();
    const bakPy = window.pywebview;
    const bakMark = window.markVoiceEngine;
    try {
      const S = window.__dfySettings;
      if (!S) throw new Error('没有 __dfySettings');

      // ---- 1) 四个页签的 DOM 等价 + run 一致
      const runs = [];
      const stubRun = (name) => function () { runs.push(name) };
      const bakLoadPersona = window.loadPersona, bakLoadCloud = window.loadCloudCfg, bakLoadAudit = window.loadAudit;
      window.loadPersona = stubRun('persona');
      window.loadCloudCfg = stubRun('cloud');
      window.loadAudit = stubRun('tools');

      const TABS = ['general','persona','cloud','tools'];
      const domRes = {}, planRes = {}, runOld = {}, runNew = {};
      for (const t of TABS) {
        runs.length = 0;
        // 先回到一个确定状态，避免上一步残留影响
        setL(true); switchTab('general'); runs.length = 0;
        switchTab(t); domRes[t] = dumpTabs(); runOld[t] = runs.slice();

        setL(true); switchTab('general'); runs.length = 0;
        setL(false); switchTab(t); planRes[t] = dumpTabs(); runNew[t] = runs.slice();
      }
      out.detail.tabs = domRes;
      out.checks.tabs_dom = j(domRes) === j(planRes);
      out.checks.tabs_run = j(runOld) === j(runNew)
        && j(runNew.general) === j([]) && j(runNew.persona) === j(['persona'])
        && j(runNew.cloud) === j(['cloud']) && j(runNew.tools) === j(['tools']);
      out.checks.tabs_pages = domRes.tools.pages[0] === 'none' && domRes.tools.pages[3] === ''
        && domRes.tools.upd === 'none' && domRes.general.upd === ''

      window.loadPersona = bakLoadPersona;
      window.loadCloudCfg = bakLoadCloud;
      window.loadAudit = bakLoadAudit;

      // ---- 2) openSettings：读三个开关
      const mkApi = (vals) => ({
        load_setting: function (k) {
          const v = vals[k];
          if (v instanceof Error) return Promise.reject(v);
          return Promise.resolve(v);
        },
        save_setting: function () { return Promise.resolve('ok') }
      });

      const snapshot = () => ({ a: $('autoCheck').checked, b: $('autoUpdate').checked, v: markSeq.slice() });

      // (a) 正常：1 / 0 / kurena
      let markSeq = [];
      window.markVoiceEngine = function (v) { markSeq.push(v) };
      window.pywebview = {api: mkApi({autoCheck:'1', autoUpdate:'0', voice_engine:'kurena'})};
      $('autoCheck').checked = false; $('autoUpdate').checked = true;
      setL(true); await openSettings(); const aOld = snapshot();
      $('autoCheck').checked = false; $('autoUpdate').checked = true; markSeq = [];
      setL(false); await openSettings(); const aNew = snapshot();

      // (b) 正常：0 / 1 / edge
      markSeq = [];
      window.pywebview = {api: mkApi({autoCheck:'0', autoUpdate:'1', voice_engine:'edge'})};
      setL(true); await openSettings(); const bOld = snapshot();
      markSeq = [];
      setL(false); await openSettings(); const bNew = snapshot();

      // (c) 第二次读抛错：只落第一项，后面都不动
      markSeq = [];
      window.pywebview = {api: mkApi({autoCheck:'1', autoUpdate:new Error('boom'), voice_engine:'kurena'})};
      $('autoCheck').checked = false; $('autoUpdate').checked = false;
      setL(true); await openSettings(); const cOld = snapshot();
      $('autoCheck').checked = false; $('autoUpdate').checked = false; markSeq = [];
      setL(false); await openSettings(); const cNew = snapshot();

      out.detail.read = {aOld, aNew, bOld, bNew, cOld, cNew};
      out.checks.read_normal = j(aOld) === j(aNew) && j(bOld) === j(bNew)
        && aNew.a === true && aNew.b === false && j(aNew.v) === j(['kurena'])
        && bNew.a === false && bNew.b === true && j(bNew.v) === j(['edge']);
      out.checks.read_fail_stop = j(cOld) === j(cNew) && cNew.a === false && cNew.b === false
        && j(cNew.v) === j([]);

      // 顺便验一下：模块说 ok=false，且两次读都失败时没有任何一项被落下
      const st = await S.readState(mkApi({autoCheck:'1', autoUpdate:new Error('x'), voice_engine:'kurena'}), function () {});
      out.checks.read_ok_flag = st.ok === false && st.autoCheck === null && st.autoUpdate === null && st.voiceEngine === null;

      window.pywebview = bakPy;
      window.markVoiceEngine = bakMark;
      if (typeof closeSettings === 'function') closeSettings();

      // ---- 3) 头像边框
      const CURS = ['avatar.jpg','avatar2.jpg','avatar3.jpg'];
      setL(true);
      const bd = CURS.map(function (c) { return [c === 'avatar.jpg' ? 'var(--accent)' : 'transparent', c === 'avatar2.jpg' ? 'var(--accent)' : 'transparent'] });
      setL(false);
      const bdNew = CURS.map(function (c) { return S.avatarBorders(c) });
      out.detail.borders = bdNew;
      out.checks.borders_same = j(bd) === j(bdNew) && bdNew[0][0] === 'var(--accent)'
        && bdNew[1][1] === 'var(--accent)' && bdNew[2][0] === 'transparent';

      // ---- 4) 主题解析：老 applyTheme 真涂 body vs 模块解析
      const modes = ['auto','light','dark'];
      const themeOld = {}, themeNew = {};
      for (const m of modes) {
        themeMode = m;
        setL(true); applyTheme(); themeOld[m] = document.body.dataset.theme;
        setL(false); applyTheme(); themeNew[m] = document.body.dataset.theme;
      }
      const prefers = window.matchMedia('(prefers-color-scheme: dark)').matches;
      out.detail.theme = {themeOld, themeNew, prefers};
      out.checks.theme_same = j(themeOld) === j(themeNew)
        && themeNew.light === 'light' && themeNew.dark === 'dark'
        && themeNew.auto === (prefers ? 'dark' : 'light');
      out.checks.theme_resolve = S.themeResolve('auto', true) === 'dark'
        && S.themeResolve('auto', false) === 'light'
        && S.themeResolve('dark', false) === 'dark';

      // ---- 5) 切主题的顺序
      const tk = [];
      S.setTheme('dark', {
        prefersDark: () => false,
        paint: (t) => tk.push('paint:' + t),
        mark: (m) => tk.push('mark:' + m),
        save: (m) => tk.push('save:' + m)
      });
      out.detail.setTheme = tk;
      out.checks.settheme_order = j(tk) === j(['paint:dark','mark:dark','save:dark']);

      out.detail.stats = {tabs: S.stats.tabs, reads: S.stats.reads, themes: S.stats.themes, opens: S.stats.opens};
      out.checks.stats_wired = S.stats.tabs >= 4 && S.stats.reads >= 4 && S.stats.themes >= 1;
      out.checks.legacy_switch = typeof S.legacyOn === 'function' && S.legacyOn() === false;

      out.stage = 'done';
    } catch (e) {
      out.err = String((e && e.stack) || e);
    } finally {
      try { setL(false) } catch (e) {}
      try { themeMode = bakTheme; applyTheme() } catch (e) {}
      try { if ($('autoCheck') && bakAuto !== null) $('autoCheck').checked = bakAuto } catch (e) {}
      try { if ($('autoUpdate') && bakAuto2 !== null) $('autoUpdate').checked = bakAuto2 } catch (e) {}
      try { window.pywebview = bakPy } catch (e) {}
      try { window.markVoiceEngine = bakMark } catch (e) {}
      try { if (typeof closeSettings === 'function') closeSettings() } catch (e) {}
      out.ok = Object.keys(out.checks).every(k => out.checks[k]) && !out.err;
      out.stage = 'done';
    }
  })();
})()
"""


def _run_settingstest():
    import traceback as _tb19
    out = os.path.join(cache_dir, "_settingstest.json")

    def _run():
        time.sleep(4.0)
        res = {}
        try:
            window.evaluate_js(_SETTINGSTEST_JS)
            for _i in range(15):
                time.sleep(1.0)
                try:
                    raw = window.evaluate_js("JSON.stringify(window.__settingstest||{})")
                    res["result"] = raw
                    if raw and '"stage":"done"' in raw.replace(" ", ""):
                        break
                except Exception:
                    pass
        except Exception:
            res["error"] = _tb19.format_exc()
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
        threading.Thread(target=lambda: (time.sleep(15.0), _run()), daemon=True).start()


# ===== 云端渠道验收（DFY_CLOUDTEST=1）=====
# 一、纯函数：归一化 / 地址补全 / Key 格式提示 / 渠道名
# 二、表单组装、预设填充（真改 DOM 后比）、拉取清单合并（stub 代理与厂商两路）
# 三、保存/切换/回本地/测试：发出的 JSON 与提示文案，含各条校验分支
# 四、配置生效计划：API 指向、下拉清单、当前模型、底栏文案（云端 / 本地两个方向）
_CLOUDTEST_JS = r"""
(() => {
  const out = {ok:false, err:'', checks:{}, detail:{}, stage:'start'};
  window.__cloudtest = out;

  const j = (x) => JSON.stringify(x);
  const setL = (v) => { window.__DFY_LEGACY_CLOUD = v };
  const $ = (id) => document.getElementById(id);
  const val = (id) => ($(id) ? $(id).value : '');

  (async () => {
    const bak = {
      themesSel: $('cloudPreset') ? $('cloudPreset').value : '',
      base: val('cloudBase'), key: val('cloudKey'), model: val('cloudModel'), proxy: val('cloudProxy'),
      vision: $('cloudVision') ? $('cloudVision').checked : false,
      think: $('cloudThink') ? $('cloudThink').checked : false,
      fallback: $('cloudFallback') ? $('cloudFallback').checked : false,
      keyPh: $('cloudKey') ? $('cloudKey').placeholder : '',
      rows: CLOUD_MODEL_ROWS.slice(), enabled: cloudEnabled, api: API,
      models: MODELS.slice(), model: MODEL,
      py: window.pywebview, cf: window.confirm,
      sync: window.syncInstalledModels, init: window.initCtxLimit
    };
    const oldFetch = window.fetch;
    try {
      const C = window.__dfyCloud;
      if (!C) throw new Error('没有 __dfyCloud');

      // ---- 1) 纯函数逐条比
      const NORMS = [
        {id:'glm-4.7-flash', name:'', vision:1, thinking:0, tools:'x', context:'200000', max_tokens:'', note:'免费', probe:{ok:true}},
        {model:'deepseek-chat'},
        {},
        {id:'x', context:0, max_tokens:0, probe:'bad'}
      ];
      setL(true); const nrOld = NORMS.map(m => normCloudRow(m)); setL(false);
      const nrNew = NORMS.map(m => C.normRow(m));
      out.detail.norms = nrNew;
      out.checks.norm_same = j(nrOld) === j(nrNew)
        && nrNew[1].id === 'deepseek-chat' && nrNew[1].probe === null
        && nrNew[2].id === '' && nrNew[3].probe === null && nrNew[0].context === 200000;

      const URLS = ['https://api.deepseek.com/v1', 'https://api.deepseek.com/v1/', '',
        'https://api.deepseek.com/v1/chat/completions', 'https://api.deepseek.com', ' http://127.0.0.1:11435 '];
      setL(true); const fuOld = URLS.map(u => finalUrl(u)); setL(false);
      const fuNew = URLS.map(u => C.finalUrl(u));
      out.detail.urls = fuNew;
      out.checks.finalurl_same = j(fuOld) === j(fuNew)
        && fuNew[0] === 'https://api.deepseek.com/v1/chat/completions'
        && fuNew[2] === '' && fuNew[3] === 'https://api.deepseek.com/v1/chat/completions'
        && fuNew[4] === 'https://api.deepseek.com/v1/chat/completions';

      const BASES = ['https://open.bigmodel.cn/api/paas/v4', 'https://api.deepseek.com/v1',
        'https://api.siliconflow.cn/v1', 'https://dashscope.aliyuncs.com/compatible-mode/v1',
        'https://openrouter.ai/api/v1', 'https://api.groq.com/openai/v1',
        'https://generativelanguage.googleapis.com/v1beta/openai/', 'https://example.com/v1'];
      setL(true); const pkOld = BASES.map(b => providerKeyFormat(b)); setL(false);
      const pkNew = BASES.map(b => C.providerKeyFormat(b));
      out.checks.provider_same = j(pkOld) === j(pkNew) && pkNew[0].indexOf('智谱') === 0 && pkNew[7] === 'sk- 开头';

      const KW = [
        ['https://open.bigmodel.cn/api/paas/v4', '0123456789abcdef0123456789abcdef.abcdEFGH12345678'],
        ['https://open.bigmodel.cn/api/paas/v4', 'sk-abc'],
        ['https://api.deepseek.com/v1', 'sk-abc'],
        ['https://api.deepseek.com/v1', '0123.abc'],
        ['https://api.siliconflow.cn/v1', 'abc'],
        ['https://dashscope.aliyuncs.com/v1', 'abc'],
        ['https://openrouter.ai/api/v1', 'sk-abc'],
        ['https://api.groq.com/openai/v1', 'sk-abc'],
        ['https://generativelanguage.googleapis.com/v1beta', 'sk-abc'],
        ['https://api.groq.com/openai/v1', 'gsk_abc'],
        ['https://api.deepseek.com/v1', ''],
        ['https://api.deepseek.com/v1', '********'],
        ['https://example.com/v1', 'whatever']
      ];
      setL(true); const kwOld = KW.map(a => keyHostWarn(a[0], a[1])); setL(false);
      const kwNew = KW.map(a => C.keyHostWarn(a[0], a[1]));
      out.detail.keywarn = kwNew;
      out.detail.keywarnOld = kwOld;
      const firstDiff = (a, b) => {
        for (let i = 0; i < Math.max(a.length, b.length); i++) {
          if (a[i] !== b[i]) return {i: i, a: a.slice(Math.max(0, i - 40), i + 40), b: b.slice(Math.max(0, i - 40), i + 40)};
        }
        return null;
      };
      out.detail.kwDiff = firstDiff(j(kwOld), j(kwNew));
      out.detail.kwCond = {same: j(kwOld) === j(kwNew), c0: kwNew[0] === '', c1: kwNew[1].indexOf('智谱') > 0,
        c2: kwNew[2] === '', c8: kwNew[8].indexOf('Google') === 0, c10: kwNew[10] === '',
        c11: kwNew[11] === '', c12: kwNew[12] === ''};
      out.checks.keywarn_same = j(kwOld) === j(kwNew)
        && kwNew[0] === '' && kwNew[1].indexOf('智谱') > 0 && kwNew[2] === ''
        && kwNew[8].indexOf('Google') === 0 && kwNew[10] === '' && kwNew[11] === '' && kwNew[12] === '';

      // ---- 2) 表单组装
      $('cloudBase').value = '  https://api.deepseek.com/v1  ';
      $('cloudKey').value = ' sk-abc ';
      $('cloudModel').value = '   ';
      $('cloudProxy').value = '  http://127.0.0.1:7897  ';
      $('cloudVision').checked = true;
      $('cloudThink').checked = false;
      $('cloudFallback').checked = true;
      CLOUD_MODEL_ROWS = [{id:'a', vision:true}, {id:''}, {id:'b'}];
      cloudEnabled = true;
      setL(true); const fOld = cloudForm(); setL(false);
      const fNew = cloudForm();
      out.detail.form = fNew;
      out.checks.form_same = j(fOld) === j(fNew)
        && fNew.base_url === 'https://api.deepseek.com/v1' && fNew.api_key === ' sk-abc '
        && fNew.model === 'deepseek-chat' && fNew.models.length === 2
        && fNew.proxy === 'http://127.0.0.1:7897' && fNew.enabled === true;

      // ---- 3) 预设填充：换平台清 Key / 同平台保留 Key
      const P = CLOUD_PRESETS ? null : null;
      const presetKeys = Object.keys(CLOUD_PRESETS);
      const dumpPreset = () => ({base: val('cloudBase'), model: val('cloudModel'), proxy: val('cloudProxy'),
        vision: $('cloudVision').checked, think: $('cloudThink').checked,
        ph: $('cloudKey').placeholder, key: val('cloudKey'),
        msg: ($('cloudMsg') || {}).textContent || '', rows: CLOUD_MODEL_ROWS.map(m => m.id)});

      // (a) 换平台：deepseek → zhipu_free（带 5 个模型的预设）
      $('cloudPreset').value = 'zhipu_free';
      $('cloudBase').value = 'https://api.deepseek.com/v1';
      $('cloudKey').value = 'sk-abc';
      setL(true); cloudPresetPick(); const pOld = dumpPreset();
      $('cloudBase').value = 'https://api.deepseek.com/v1';
      $('cloudKey').value = 'sk-abc';
      setL(false); cloudPresetPick(); const pNew = dumpPreset();
      out.detail.preset = {pOld, pNew};
      out.checks.preset_switch = j(pOld) === j(pNew) && pNew.base === CLOUD_PRESETS.zhipu_free.b
        && pNew.key === '' && pNew.rows.length === 5 && pNew.vision === false && pNew.think === true
        && pNew.msg.indexOf('已清空上一个平台的 Key') > 0;

      // (b) 同平台：bigmodel → 同 bigmodel，Key 要留着
      $('cloudPreset').value = 'zhipu';
      $('cloudBase').value = 'https://open.bigmodel.cn/api/paas/v4';
      $('cloudKey').value = 'keepme';
      setL(true); cloudPresetPick(); const qOld = dumpPreset();
      $('cloudBase').value = 'https://open.bigmodel.cn/api/paas/v4';
      $('cloudKey').value = 'keepme';
      setL(false); cloudPresetPick(); const qNew = dumpPreset();
      out.checks.preset_keep = j(qOld) === j(qNew) && qNew.key === 'keepme'
        && qNew.msg.indexOf('请填 API Key') > 0;

      // ---- 4) 拉取清单合并：代理先回、代理不回走厂商
      const TAGS = {
        ok: true,
        models: ['glm-4.7-flash', 'glm-4.6v-flash', 'my-custom-1'],
        free: [{id:'glm-4.7-flash', vision:false, thinking:true, note:'官方免费 · 文本'},
               {id:'glm-4.6v-flash', vision:true, thinking:true, note:'官方免费 · 支持看图'}],
        hints: {'my-custom-1':{context:65536, max_tokens:4096}, 'glm-4.7-flash':{context:204800}}
      };
      const runFetch = async (viaProxy) => {
        CLOUD_MODEL_ROWS = [{id:'glm-4.6v-flash', vision:true, thinking:true}];
        $('cloudBase').value = 'https://open.bigmodel.cn/api/paas/v4';
        $('cloudKey').value = 'k';
        window.fetch = function () {
          if (!viaProxy) return Promise.reject(new Error('proxy down'));
          return Promise.resolve(new Response(j(TAGS), {status:200}));
        };
        window.pywebview = {api: {cloud_fetch_models: function () { return Promise.resolve(TAGS) }}};
        await cloudFetchModels();
        return {rows: CLOUD_MODEL_ROWS.map(m => ({id:m.id, vision:m.vision, thinking:m.thinking, context:m.context, max_tokens:m.max_tokens, note:m.note})),
                msg: ($('cloudMsg') || {}).textContent || ''};
      };
      setL(true); const fmOld1 = await runFetch(true); setL(false); const fmNew1 = await runFetch(true);
      setL(true); const fmOld2 = await runFetch(false); setL(false); const fmNew2 = await runFetch(false);
      window.fetch = oldFetch;
      out.detail.fetch = {fmNew1, fmNew2, fmOld1, fmOld2};
      out.detail.fetchDiff = firstDiff(j(fmOld1), j(fmNew1));
      out.detail.fetchCond = {same: j(fmOld1) === j(fmNew1), n: fmNew1.rows.length,
        r0: fmNew1.rows[0].id, r1: fmNew1.rows[1].id, c1: fmNew1.rows[1].context,
        msg: fmNew1.msg.indexOf('拉到 3 个模型') === 0};
      out.checks.fetch_proxy = j(fmOld1) === j(fmNew1) && fmNew1.rows.length === 6
        && fmNew1.rows[0].id === 'glm-4.6v-flash' && fmNew1.rows[1].id === 'glm-4.7-flash'
        && fmNew1.rows[1].context === 204800 && fmNew1.msg.indexOf('拉到 3 个模型') === 0;
      out.checks.fetch_direct = j(fmOld2) === j(fmNew2) && fmNew2.rows.length === 6;

      // ---- 5) 保存：发出的 JSON + 提示文案（三条分支）
      const mkSave = async (legacy, patch) => {
        const calls = [];
        const texts = [];
        $('cloudBase').value = patch.base !== undefined ? patch.base : 'https://api.deepseek.com/v1';
        $('cloudKey').value = patch.key !== undefined ? patch.key : 'sk-abc';
        $('cloudModel').value = 'deepseek-chat';
        $('cloudProxy').value = '';
        $('cloudVision').checked = false; $('cloudThink').checked = false; $('cloudFallback').checked = true;
        CLOUD_MODEL_ROWS = [{id:'deepseek-chat'}];
        cloudEnabled = !!patch.enabled;
        window.confirm = function () { return !!patch.confirm; };
        window.pywebview = {api: {
          cloud_config_save: function (s) { calls.push(s); return Promise.resolve({ok:true, msg:'已保存'}) },
          cloud_config_get: function () {
            return Promise.resolve({enabled:true, base_url:'https://api.deepseek.com/v1',
              model:'deepseek-chat', models:[{id:'deepseek-chat'}], local_backend:'', proxy_alive:true})
          }
        }};
        window.syncInstalledModels = async function () {};
        window.initCtxLimit = async function () {};
        cloudMsg('', true);
        setL(legacy);
        await cloudSave();
        texts.push(($('cloudMsg') || {}).textContent || '');
        return {calls, texts};
      };
      const sv = {};
      for (const [name, patch] of [
        ['ok', {enabled:true, confirm:true}],
        ['badbase', {enabled:true, base:'ftp://x', confirm:true}],
        ['nokey', {enabled:true, key:'   ', confirm:true}],
        ['warn_cancel', {enabled:true, base:'https://open.bigmodel.cn/api/paas/v4', key:'sk-wrong', confirm:false}],
        ['off', {enabled:false, base:'', key:'', confirm:true}]
      ]) {
        const a = await mkSave(true, patch);
        const b = await mkSave(false, patch);
        sv[name] = {a, b};
      }
      window.confirm = bak.cf;
      out.detail.save = sv;
      out.checks.save_json = j(sv.ok.a.calls) === j(sv.ok.b.calls) && sv.ok.b.calls.length === 1
        && JSON.parse(sv.ok.b.calls[0]).model === 'deepseek-chat'
        && j(sv.ok.a.texts) === j(sv.ok.b.texts);
      out.checks.save_guard = j(sv.badbase.a) === j(sv.badbase.b) && sv.badbase.b.calls.length === 0
        && sv.badbase.b.texts[0].indexOf('http:// 或 https://') > 0
        && j(sv.nokey.a) === j(sv.nokey.b) && sv.nokey.b.calls.length === 0
        && sv.nokey.b.texts[0].indexOf('API Key 是空的') > 0
        && j(sv.warn_cancel.a) === j(sv.warn_cancel.b) && sv.warn_cancel.b.calls.length === 0;
      out.checks.save_off = j(sv.off.a) === j(sv.off.b) && sv.off.b.calls.length === 1
        && JSON.parse(sv.off.b.calls[0]).enabled === false
        && sv.off.b.texts[0].indexOf('127.0.0.1:11434') > 0;

      // ---- 6) 切换 / 回本地 / 测试
      const mkToggle = async (legacy, enabled, patch) => {
        const calls = [];
        cloudEnabled = enabled;
        $('cloudBase').value = patch.base || '';
        $('cloudKey').value = patch.key || '';
        $('cloudModel').value = 'm';
        $('cloudProxy').value = ''; $('cloudVision').checked = false;
        $('cloudThink').checked = false; $('cloudFallback').checked = true;
        CLOUD_MODEL_ROWS = [{id:'m'}];
        window.confirm = function () { return true };
        window.pywebview = {api: {
          cloud_config_save: function (s) { calls.push(s); return Promise.resolve({ok:true}) },
          cloud_config_get: function () { return Promise.resolve({enabled:true, base_url:'https://api.deepseek.com/v1', model:'m', models:[{id:'m'}]}) },
          cloud_test: function () { return Promise.resolve({ok:true, model:'deepseek-chat', reply:'你好'}) }
        }};
        window.syncInstalledModels = async function () {};
        window.initCtxLimit = async function () {};
        cloudMsg('', true);
        setL(legacy);
        await cloudToggle();
        return {calls, text: ($('cloudMsg') || {}).textContent || ''};
      };
      const tg1a = await mkToggle(true, false, {base:'https://api.deepseek.com/v1', key:'sk-x'});
      const tg1b = await mkToggle(false, false, {base:'https://api.deepseek.com/v1', key:'sk-x'});
      const tg2a = await mkToggle(true, false, {base:'ftp://x', key:'k'});
      const tg2b = await mkToggle(false, false, {base:'ftp://x', key:'k'});
      const tg3a = await mkToggle(true, false, {base:'https://x.com/v1', key:'  '});
      const tg3b = await mkToggle(false, false, {base:'https://x.com/v1', key:'  '});
      out.detail.toggle = {tg1a, tg1b, tg2a, tg2b, tg3a, tg3b};
      out.checks.toggle_same = j(tg1a) === j(tg1b) && j(tg2a) === j(tg2b) && j(tg3a) === j(tg3b);
      out.checks.toggle_json = tg1b.calls.length === 1 && JSON.parse(tg1b.calls[0]).enabled === true
        && tg2b.calls.length === 0 && tg2b.text.indexOf('接口地址填对') > 0
        && tg3b.calls.length === 0 && tg3b.text.indexOf('先填 API Key') > 0;

      // 回本地
      const mkLocal = async (legacy) => {
        const calls = [];
        window.pywebview = {api: {
          cloud_config_save: function (s) { calls.push(s); return Promise.resolve({ok:true}) },
          cloud_config_get: function () { return Promise.resolve({enabled:false, models:[], local_backend:''}) }
        }};
        window.syncInstalledModels = async function () {};
        window.initCtxLimit = async function () {};
        cloudMsg('', true);
        setL(legacy); await cloudGoLocal();
        return {calls, text: ($('cloudMsg') || {}).textContent || ''};
      };
      const glA = await mkLocal(true); const glB = await mkLocal(false);
      out.checks.golocal_same = j(glA) === j(glB) && glB.calls.length === 1
        && j(JSON.parse(glB.calls[0])) === j({enabled:false}) && glB.text.indexOf('已回到纯本地') === 0;

      const mkTest = async (legacy) => {
        window.pywebview = {api: {cloud_test: function () { return Promise.resolve({ok:true, model:'deepseek-chat', reply:'你好'}) }}};
        cloudMsg('', true);
        setL(legacy); await cloudTest();
        const t1 = ($('cloudMsg') || {}).textContent || '';
        window.pywebview = {api: {cloud_test: function () { return Promise.resolve({ok:false, msg:'401'}) }}};
        cloudMsg('', true);
        setL(legacy); await cloudTest();
        const t2 = ($('cloudMsg') || {}).textContent || '';
        return {t1, t2, color1: ($('cloudMsg') || {}).style.color};
      };
      const ctA = await mkTest(true); const ctB = await mkTest(false);
      out.detail.test = {ctA, ctB};
      out.checks.test_same = j(ctA) === j(ctB) && ctB.t1.indexOf('✅ 通了') === 0 && ctB.t2.indexOf('❌ 401') === 0;

      // ---- 7) 配置生效计划：云端与本地两个方向
      const mkApply = async (legacy, cfg) => {
        window.pywebview = {api: {cloud_config_get: function () { return Promise.resolve(cfg) }}};
        window.syncInstalledModels = async function () {};
        window.initCtxLimit = async function () {};
        setL(legacy);
        await applyCloudConfig();
        return {api: API, models: MODELS.map(m => ({id:m.id, short:m.short, full:m.full, cloud:!!m.cloud, ctx:m.ctx})),
                model: MODEL, foot: ($('sideFoot') || {}).textContent || ''};
      };
      const CFG1 = {enabled:true, base:'https://api.deepseek.com/v1', model:'deepseek-chat',
        models:[{id:'deepseek-chat'}, {id:'glm-4.7-flash', vision:false, thinking:true, context:204800}],
        local_backend:'', proxy_alive:true};
      const CFG2 = {enabled:false, base:'', model:'qwen4-quality', models:[], local_backend:'', proxy_alive:false};
      const CFG3 = {enabled:false, base:'', model:'qwen4-quality', models:[], local_backend:'llamacpp', proxy_alive:false};
      for (const [name, cfg] of [['cloud', CFG1], ['local', CFG2], ['llama', CFG3]]) {
        const a = await mkApply(true, cfg);
        const b = await mkApply(false, cfg);
        out.detail['apply_' + name] = b;
        out.checks['apply_' + name] = j(a) === j(b) && a.models.length === b.models.length;
      }
      out.checks.apply_cloud_detail = out.detail.apply_cloud.api.indexOf('11435') >= 0
        && out.detail.apply_cloud.models[0].short === '☁ deepseek-chat'
        && out.detail.apply_cloud.models[1].ctx === 204800
        && out.detail.apply_cloud.foot.indexOf('云端模型已开启') > 0;
      out.checks.apply_local_detail = out.detail.apply_local.api.indexOf('11434') >= 0
        && out.detail.apply_local.models.length >= 1
        && out.detail.apply_local.foot === '本地部署 - 数据不出本机';
      out.checks.apply_llama_detail = out.detail.apply_llama.models[0].short.indexOf('⚡') === 0;

      out.checks.stats_wired = C.stats.applies >= 3 && C.stats.fetches >= 2 && C.stats.saves >= 1;
      out.checks.legacy_switch = typeof C.legacyOn === 'function' && C.legacyOn() === false;

      out.stage = 'done';
    } catch (e) {
      out.err = String((e && e.stack) || e);
    } finally {
      try { setL(false) } catch (e) {}
      try { window.fetch = oldFetch } catch (e) {}
      try { window.pywebview = bak.py } catch (e) {}
      try { window.confirm = bak.cf } catch (e) {}
      try { window.syncInstalledModels = bak.sync } catch (e) {}
      try { window.initCtxLimit = bak.init } catch (e) {}
      try {
        if ($('cloudPreset')) $('cloudPreset').value = bak.themesSel;
        $('cloudBase').value = bak.base; $('cloudKey').value = bak.key;
        $('cloudModel').value = bak.model; $('cloudProxy').value = bak.proxy;
        $('cloudVision').checked = bak.vision; $('cloudThink').checked = bak.think;
        $('cloudFallback').checked = bak.fallback;
        $('cloudKey').placeholder = bak.keyPh;
      } catch (e) {}
      try { CLOUD_MODEL_ROWS = bak.rows } catch (e) {}
      try { cloudEnabled = bak.enabled; API = bak.api; MODEL = bak.model } catch (e) {}
      try { MODELS.splice(0, MODELS.length, ...bak.models); refreshModelSel() } catch (e) {}
      try { if (typeof renderCloudModelRows === 'function') renderCloudModelRows() } catch (e) {}
      out.ok = Object.keys(out.checks).every(k => out.checks[k]) && !out.err;
      out.stage = 'done';
    }
  })();
})()
"""


def _run_cloudtest():
    import traceback as _tb20
    out = os.path.join(cache_dir, "_cloudtest.json")

    def _run():
        time.sleep(4.0)
        res = {}
        try:
            window.evaluate_js(_CLOUDTEST_JS)
            for _i in range(18):
                time.sleep(1.0)
                try:
                    raw = window.evaluate_js("JSON.stringify(window.__cloudtest||{})")
                    res["result"] = raw
                    if raw and '"stage":"done"' in raw.replace(" ", ""):
                        break
                except Exception:
                    pass
        except Exception:
            res["error"] = _tb20.format_exc()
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
        threading.Thread(target=lambda: (time.sleep(15.0), _run()), daemon=True).start()


# ===== 设置小项 + 联网状态文案搬家验收（DFY_SETTINGTEST=1）=====
# 2026-12-13 01:1x：正文在打 sendtrace 补丁时被同名正则误覆盖，01:1x 已按 _settingtest.json
# 的 11 项 checks 与 detail 重建（search 5 组 + search_dom 5 组逐字对齐）。
_SETJS_JS = r"""
(function(){
var out={checks:{},detail:{},fail:[],pass:0};
function chk(k,v){out.checks[k]=!!v;if(!v)out.fail.push(k);else out.pass++}
var M=window.__dfySettings;
if(!M){out.checks.facade=false;out.fail.push('facade');return JSON.stringify(out)}

chk('facade',
  M.version==='0.1.0'
  && typeof M.searchPlan==='function'
  && typeof M.searchTogglePlan==='function'
  && typeof M.memoryText==='function'
  && typeof M.saveField==='function'
  && typeof M.mutterMin==='function'
  && typeof M.aiName==='function'
  && typeof M.copyHandle==='function'
  && typeof M.copyTip==='function'
  && typeof M.MSG==='object');

chk('mod_active', M.legacyOn()===false && !!M.stats2 && M.stats2.fields===0);

chk('mutter',
  M.mutterMin('')==='20'
  && M.mutterMin('0')==='0'
  && M.mutterMin('45')==='45'
  && M.mutterMin('  ')==='  ');

chk('aiName',
  M.aiName('  abc  ')==='abc'
  && M.aiName('')===''
  && M.aiName('\t x \n')==='x');

chk('copy',
  M.copyHandle('abc')==='@abc'
  && M.copyTip(true,'@abc')==='已复制 @abc'
  && M.copyTip(false,'@abc')===M.MSG.copyFailTip);

var mt='📒 大肥鱼记住的事：\n\n';
chk('memory', M.memoryText({facts:['a','b']})===mt+'a\nb');

var me=mt+M.MSG.emptyMemory;
chk('memory_empty',
  M.memoryText({facts:[]})===me
  && M.memoryText(null)===me
  && M.memoryText({})===me);

var sp=[
 {k:'',n:'',on:false,e:{cls:[],text:'离线',title:'联网已关闭（点一下开启，开启后会自动判断什么时候该搜）'}},
 {k:'ok',n:'',on:true,e:{cls:['on','ok'],text:'联网 ✓',title:'已联网搜索'}},
 {k:'warn',n:'X',on:true,e:{cls:['on','warn'],text:'联网 ⚠',title:'X'}},
 {k:'',n:'',on:true,e:{cls:['on'],text:'联网',title:'联网已开启：会自动判断是否需要搜索'}},
 {k:'',n:'n',on:true,e:{cls:['on'],text:'联网',title:'联网已开启：会自动判断是否需要搜索｜n'}}
];
var spOk=true;out.detail.search=[];
sp.forEach(function(c,i){
  var p=M.searchPlan(c.k,c.n,c.on);
  var ok=p.text===c.e.text&&p.title===c.e.title&&p.cls.join(',')===c.e.cls.join(',');
  if(!ok)spOk=false;
  out.detail.search.push({i:i,ok:ok,p:{cls:p.cls,text:p.text,title:p.title}});
});
chk('search_plan',spOk);

var p1=M.searchTogglePlan(true),p0=M.searchTogglePlan(false);
chk('btn',
  p1.label==='联网'&&p1.saveVal==='1'&&p0.label==='离线'&&p0.saveVal==='0'
  && p1.barTip==='正在开启联网（开启后会自动判断何时该搜）...'
  && p0.barTip==='正在切换为离线模式...'
  && p1.doneTip==='联网已开启 ✓ 会自动判断何时该搜'
  && p0.doneTip==='已切换离线 ✓');

var b=document.getElementById('searchBtn');
if(!b){
  chk('search_dom_same',false);
}else{
  var c0=b.className,t0=b.textContent,ti0=b.title,wb0=webSearchOn;
  var run=function(leg,on,k,n){
    window.__DFY_LEGACY_SETTINGS=leg;
    webSearchOn=on;
    b.className='hbtn';b.textContent='';b.title='';
    try{ setSearchState(k,n); }catch(e){ return 'ERR:'+String(e); }
    return b.className+'|'+b.textContent+'|'+b.title;
  };
  var cases=[
    {on:false,k:'',n:''},
    {on:true,k:'ok',n:'hi'},
    {on:true,k:'warn',n:''},
    {on:true,k:'',n:'n'},
    {on:true,k:'',n:''}
  ];
  var same=true;out.detail.search_dom=[];
  cases.forEach(function(c){
    var a=run(false,c.on,c.k,c.n);
    var bb=run(true,c.on,c.k,c.n);
    if(a!==bb)same=false;
    out.detail.search_dom.push({c:[c.k,c.n,c.on],a:a,b:bb});
  });
  window.__DFY_LEGACY_SETTINGS=undefined;
  webSearchOn=wb0;b.className=c0;b.textContent=t0;b.title=ti0;
  chk('search_dom_same',same);
}

var calls=[];
var fake={save_setting:function(k,v){calls.push(k+'='+v)}};
M.saveField(fake,'autoCheck','1');
M.saveField(fake,'voice_engine','kurena');
chk('save_field',
  calls.length===2
  && calls[0]==='autoCheck=1'
  && calls[1]==='voice_engine=kurena'
  && M.stats2.fields===2);

return JSON.stringify(out);
})()
"""


def _run_settingtest():
    import traceback as _tb41
    out = os.path.join(cache_dir, "_settingtest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_SETJS_JS)
        except Exception:
            res["error"] = _tb41.format_exc()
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


# ===== 模型层收尾搬家验收（DFY_MODELPROBETEST=1）=====
# 卸模型/预热只搬「请求体长什么样」，能力探测搬判据+缓存；fetch、进度条、pywebview 调用仍在 legacy。
_MPT_JS = r"""
(function(){
var out={checks:{},detail:{}},M=window.__dfyModel;
try{
  out.checks.facade=!!(M&&M.version==='0.1.0');

  var OLD_UNLOAD=function(id){return {model:id,messages:[{role:'user',content:'.'}],stream:false,keep_alive:'0s',options:{num_predict:1}}};
  var OLD_PRELOAD=function(m,l,k){return {model:m,messages:[{role:'user',content:'.'}],stream:false,keep_alive:k,options:{num_predict:1,num_ctx:l}}};
  out.checks.unload_body=JSON.stringify(M.unloadBody('qwen4-quality'))===JSON.stringify(OLD_UNLOAD('qwen4-quality'));
  out.checks.preload_body=JSON.stringify(M.preloadBody('qwen4-quality',16384,'60m'))===JSON.stringify(OLD_PRELOAD('qwen4-quality',16384,'60m'));
  out.checks.preload_body_keep=JSON.stringify(M.preloadBody('x',8192,'15m'))===JSON.stringify(OLD_PRELOAD('x',8192,'15m'));

  out.checks.preload_label=M.preloadLabel('⚡ qwen4-quality · 看图')==='正在加载 ⚡ qwen4-quality · 看图...';

  var oldNext=function(w){return w<80?w+2:null};
  var wOk=true,wd=[];
  [15,50,78,79,80,81,0].forEach(function(w){var a=M.nextWidth(w),b=oldNext(w);if(a!==b)wOk=false;wd.push(w+':'+a)});
  out.checks.next_width=wOk;out.detail.widths=wd;

  out.checks.loaded_yes=M.loadedIn({models:[{name:'a'},{name:'b'}]},'b')===true;
  out.checks.loaded_no=M.loadedIn({models:[{name:'a'}]},'b')===false;
  out.checks.loaded_empty=M.loadedIn({},'b')===false;
  out.checks.loaded_nil=M.loadedIn(null,'b')===false;

  var ids=['qwen3:8b','Qwen3:8b','qwen3-vl:8b','deepseek-r1:14b','qwq:32b','magistral:24b','phi4-reasoning:14b','llama3:8b','qwen2.5:7b',''];
  var cOk=true,vOk=true;
  ids.forEach(function(id){
    var co=/^(qwen3|deepseek-r1|qwq|magistral|phi4-reasoning)/i.test(String(id));
    if(M.capsFallback(id)!==co)cOk=false;
    var vo=/vl|vision/i.test(String(id));
    if(M.visionFallback(id)!==vo)vOk=false;
  });
  out.checks.caps_fallback=cOk;
  out.checks.vision_fallback=vOk;

  out.checks.hooked=(String(unloadModel).indexOf('__dfyModel')>0)
    &&(String(preloadModel).indexOf('__dfyModel')>0)
    &&(String(probeModelCaps).indexOf('__dfyModel')>0)
    &&(String(probeModelVision).indexOf('__dfyModel')>0);
}catch(e){out.err=String((e&&e.stack)||e)}
var bad=Object.keys(out.checks).filter(function(k){return !out.checks[k]});
out.fail=bad;out.pass=Object.keys(out.checks).length-bad.length;
return JSON.stringify(out);
})()
"""


def _run_modelprobetest():
    import traceback as _tb48
    out = os.path.join(cache_dir, "_modelprobetest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["sync"] = window.evaluate_js(_MPT_JS)
        except Exception:
            res["sync_error"] = _tb48.format_exc()
        try:
            res["kick"] = window.evaluate_js(_MPT_KICK)
        except Exception:
            res["kick_error"] = _tb48.format_exc()
        time.sleep(3.0)
        try:
            res["async"] = window.evaluate_js(_MPT_READ)
        except Exception:
            res["async_error"] = _tb48.format_exc()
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


# ===== 引擎准备条搬家验收（DFY_ENGINETEST=1）=====
_EG_JS = r"""
(function(){
var out={checks:{},detail:{}},M=window.__dfyEngine;
try{
  out.checks.facade=!!(M&&M.version==='0.1.0');

  // ---------- fmt ----------
  function fOld(n){
    if(!n||n<1024)return (n||0)+' B';
    var u=['KB','MB','GB'];var i=-1;
    do{n/=1024;i++}while(n>=1024&&i<2);
    return n.toFixed(1)+' '+u[i];
  }
  var fVals=[0,1,1023,1024,1536,1048575,1048576,1073741824,3*1073741824,undefined,null,''];
  var fOk=true,fD=[];
  fVals.forEach(function(v){
    var a=M.fmt(v),b=fOld(v);
    if(a!==b)fOk=false;fD.push(a);
  });
  out.checks.fmt=fOk;out.detail.fmt=fD;

  // ---------- clamp / pct ----------
  var cOk=true,cD=[];
  [-10,0,0.4,50,99.9,100,150,NaN].forEach(function(v){
    var a=M.clampPct(v),b=Math.max(0,Math.min(100,v));
    if(!(a===b||(isNaN(a)&&isNaN(b))))cOk=false;cD.push(String(a));
  });
  out.checks.clamp_pct=cOk;out.detail.clamp=cD;
  var pOk=true;
  [0,0.4,0.5,1.5,49.6,100,-3].forEach(function(v){if(M.pctText(v)!==(Math.round(v)+'%'))pOk=false});
  out.checks.pct_text=pOk;
  out.detail.pct=M.pctText(33.34);

  // ---------- barPlan ----------
  function bpOld(mode){
    return {retry:mode==='err'?'inline-block':'none',hide:mode==='done'?'inline-block':'none',
      trackHidden:mode==='done'||mode==='err',pctHidden:mode==='done'||mode==='err',
      dot:mode==='done'?'ok':(mode==='err'?'err':'')};
  }
  var bpOk=true,bpD=[];
  ['run','done','err','','weird'].forEach(function(m){
    var a=M.barPlan(m),b=bpOld(m);
    if(JSON.stringify(a)!==JSON.stringify(b))bpOk=false;bpD.push(JSON.stringify(a));
  });
  out.checks.bar_plan=bpOk;out.detail.bar=bpD;

  // ---------- 文案 ----------
  out.checks.ready=(M.readyText('0.7.3')==='插件引擎已就绪 · 0.7.3')
    &&(M.readyText('')==='插件引擎已就绪')&&(M.readyText(null)==='插件引擎已就绪')&&(M.readyText(0)==='插件引擎已就绪');

  function ptOld(st){
    var txt='正在准备插件引擎';
    if(st.phase==='downloading')txt='正在下载插件引擎 · '+fOld(st.bytes_done)+' / '+fOld(st.bytes_total);
    else if(st.phase==='extracting')txt='正在解压插件引擎';
    else if(st.phase==='hashing')txt='正在校验插件引擎';
    else if(st.phase==='verifying')txt='正在检查插件引擎';
    return txt;
  }
  var ptOk=true,ptD=[];
  [{},{phase:'downloading',bytes_done:1048576,bytes_total:10485760},{phase:'extracting'},
   {phase:'hashing'},{phase:'verifying'},{phase:'downloading'},{phase:'unknown'}].forEach(function(s){
    var a=M.phaseText(s),b=ptOld(s);
    if(a!==b)ptOk=false;ptD.push(a);
  });
  out.checks.phase_text=ptOk;out.detail.phase=ptD;

  out.checks.err_text=(M.errText('boom')==='插件引擎准备失败：boom')&&(M.errText('')==='插件引擎准备失败：未知原因')&&(M.errText(null)==='插件引擎准备失败：未知原因');
  out.checks.consts=(M.NO_SOURCE_TEXT==='未配置插件引擎下载源，插件市场暂不可用')
    &&(M.RETRY_TEXT==='正在重新准备插件引擎…')&&(M.START_TEXT==='正在准备插件引擎…');
  out.checks.retry_fail=(M.retryFail({error:'e'})==='启动失败：e')&&(M.retryFail({})==='启动失败：未知')&&(M.retryFail(null)==='启动失败：未知');
  out.checks.retry_err=(M.retryErr('boom')==='启动失败：boom');

  // ---------- statusPlan ----------
  var spCases=[
    [null,'skip'],[{},'skip'],[{ok:false},'skip'],
    [{ok:true,installed:true,version:'0.7.3'},'installed'],
    [{ok:true,installed:true},'installed'],
    [{ok:true,state:'running',phase:'downloading',percent:42.7,bytes_done:2048,bytes_total:4096},'running'],
    [{ok:true,state:'running'},'running'],
    [{ok:true,state:'error',error:'磁盘满'},'error'],
    [{ok:true,state:'error'},'error'],
    [{ok:true,manifest_url:'http://x'},'idle'],
    [{ok:true},'idle']
  ];
  var spOk=true,spD=[];
  spCases.forEach(function(c){
    var a=M.statusPlan(c[0]);
    if(a.kind!==c[1])spOk=false;
    spD.push(a.kind+'|'+a.pct+'|'+(a.noSource?'NS':'-'));
  });
  out.checks.status_plan=spOk;out.detail.status=spD;
  out.detail.status_ready=M.statusPlan({ok:true,installed:true,version:'0.7.3'}).text;
  out.detail.status_run=M.statusPlan({ok:true,state:'running',phase:'downloading',percent:42.7,bytes_done:2048,bytes_total:4096}).text;
  out.detail.status_nosource=M.statusPlan({ok:true}).noSource;

  // ---------- eventPlan ----------
  function epOld(payload){
    var p=typeof payload==='string'?JSON.parse(payload):payload;
    if(!p)return {kind:'none',text:'',pct:0,mode:'run'};
    if(p.kind==='start')return {kind:'start',text:'正在准备插件引擎…',pct:0,mode:'run'};
    if(p.kind==='done')return {kind:'done',text:'插件引擎已就绪'+(p.detail?' · '+p.detail:''),pct:100,mode:'done'};
    if(p.kind==='error')return {kind:'error',text:'插件引擎准备失败：'+(p.detail||'未知原因'),pct:0,mode:'err'};
    if(p.kind==='no_source')return {kind:'no_source',text:'',pct:0,mode:'run'};
    return {kind:'none',text:'',pct:0,mode:'run'};
  }
  var epCases=[
    {kind:'start'},{kind:'done',detail:'0.7.3'},{kind:'done'},{kind:'error',detail:'x'},{kind:'error'},
    {kind:'no_source'},{kind:'weird'},null,'{"kind":"done","detail":"v1"}','{"kind":"start"}'
  ];
  var epOk=true,epD=[];
  epCases.forEach(function(c){
    var a=M.eventPlan(c),b=epOld(c);
    if(JSON.stringify(a)!==JSON.stringify(b))epOk=false;epD.push(a.kind);
  });
  out.checks.event_plan=epOk;out.detail.event=epD;
  out.detail.event_done=M.eventPlan({kind:'done',detail:'0.7.3'}).text;

  // 非法 JSON 两边都抛（薄壳的 try/catch 兜住）
  var badA=false,badB=false;
  try{M.eventPlan('{oops')}catch(e){badA=true}
  try{epOld('{oops')}catch(e){badB=true}
  out.checks.event_bad_json=(badA===badB&&badA===true);

  // ---------- 薄壳 ----------
  out.checks.hooked=(String(_engFmt).indexOf('__dfyEngine')>0)
    &&(String(engineShowBar).indexOf('__dfyEngine')>0)
    &&(String(_engApplyStatus).indexOf('__dfyEngine')>0)
    &&(String(engineRetry).indexOf('__dfyEngine')>0)
    &&(String(window.__dfyEngineEvent).indexOf('__dfyEngine')>0);
  out.checks.stats_used=(M.stats.bars>0&&M.stats.fmt>0);
}catch(e){out.err=String((e&&e.stack)||e)}
var bad=Object.keys(out.checks).filter(function(k){return !out.checks[k]});
out.fail=bad;out.pass=Object.keys(out.checks).length-bad.length;
return JSON.stringify(out);
})()
"""


def _run_enginetest():
    import traceback as _tb57
    out = os.path.join(cache_dir, "_enginetest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_EG_JS)
        except Exception:
            res["error"] = _tb57.format_exc()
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


# ===== 朗读 / 音色验收（DFY_VOICETEST=1）=====
# speak/setEngine/preview/unload 都是 async，evaluate_js 不等 Promise，
# 所以 JS 侧跑完把结果写进 window.__vores，Python 侧轮询读回。
_VO_JS = r"""
(function () {
  var V = window.__dfyVoice;
  if (!V) { window.__vores = JSON.stringify({ fatal: 'no voice' }); return 'kick'; }

  function host(log, opt) {
    opt = opt || {};
    return {
      load: function (k) { log.push('load:' + k); return Promise.resolve(opt.eng === undefined ? 'edge' : opt.eng); },
      save: function (k, v) { log.push('save:' + k + '=' + v); return Promise.resolve(1); },
      status: function () { log.push('status'); return Promise.resolve(opt.st); },
      tts: function (t) {
        log.push('tts:' + t);
        if (opt.ttsThrow) return Promise.reject(new Error('boom'));
        return Promise.resolve(opt.path);
      },
      stop: function () {
        log.push('stop');
        if (opt.stopThrow) return Promise.reject(new Error('x'));
        return Promise.resolve(1);
      },
      play: function (u) { log.push('play:' + u); },
      toast: function (m) { log.push('toast:' + m); },
      alert: function (m) { log.push('alert:' + m); },
      note: function (t) { log.push('note:' + t); }
    };
  }

  var bad = [], tot = 0;
  function eq(n, ok) { tot++; if (!ok) bad.push(n); }
  function only(log, pre) { return log.filter(function (x) { return x.indexOf(pre) === 0; }); }

  (async function () {
    eq('msg_edge', V.MSG.edgeNote === '晓伊：微软在线音色，免费、不占显卡，秒出。');
    eq('msg_kurena_head', V.MSG.kurenaNote.indexOf('Kurena 走本机 RVC') === 0);
    eq('msg_kurena_unavail', V.MSG.kurenaUnavailable === '没找到 Applio 环境或 Kurena 模型，会退回晓伊。');
    eq('msg_preview_line', V.MSG.previewLine.indexOf('听听喜不喜欢') > 0);
    eq('msg_preview_toast', V.MSG.previewToast === '正在合成试听…');
    eq('msg_unload_ok', V.MSG.unloadOk === '已释放显存');
    eq('msg_speak_fail', V.MSG.speakFail === '朗读失败');
    eq('msg_preview_fail', V.MSG.previewFail === '试听失败');

    eq('play_url', V.playUrl('C:\\a\\b.wav') === 'file:///C:/a/b.wav');
    eq('is_ok_true', V.isOkPath('C:\\x.wav') === true);
    eq('is_ok_err', V.isOkPath('[error] x') === false);
    eq('is_ok_empty', V.isOkPath('') === false);
    eq('is_ok_null', V.isOkPath(null) === false);

    var mk = V.markPlan('kurena', [{ voice: 'edge' }, { voice: 'kurena' }, {}]);
    eq('mark_plan', mk.length === 3 && mk[0] === false && mk[1] === true && mk[2] === false);

    // ---- speak ----
    var l1 = [];
    await V.speak(btoa('hi'), host(l1, { eng: 'edge', path: 'C:\\t.wav' }));
    eq('speak_tts_text', l1.indexOf('tts:hi') >= 0);
    eq('speak_play', l1.indexOf('play:file:///C:/t.wav') >= 0);
    eq('speak_no_toast', only(l1, 'toast:').length === 0);
    eq('speak_no_alert', only(l1, 'alert:').length === 0);

    var l2 = [];
    await V.speak(btoa('hi'), host(l2, { eng: 'kurena', path: 'C:\\t.wav' }));
    eq('speak_kurena_toast', l2.indexOf('toast:' + V.MSG.kurenaSpeaking) >= 0);

    var l3 = [];
    await V.speak(btoa('hi'), host(l3, { path: '[error] boom' }));
    eq('speak_err_alert', l3.indexOf('alert:[error] boom') >= 0);

    var l4 = [];
    await V.speak(btoa('hi'), host(l4, { path: '' }));
    eq('speak_empty_alert', l4.indexOf('alert:' + V.MSG.speakFail) >= 0);

    var l5 = [];
    await V.speak(btoa('hi'), host(l5, { ttsThrow: true }));
    var a5 = only(l5, 'alert:')[0] || '';
    eq('speak_throw_alert', a5.indexOf('alert:' + V.MSG.speakFail + ': ') === 0);

    // utf-8 文本经 base64 进 speak 后要原样交给 tts
    var l6 = [];
    await V.speak(btoa(unescape(encodeURIComponent('你好'))), host(l6, { path: 'C:\\u.wav' }));
    eq('speak_utf8', l6.indexOf('tts:你好') >= 0);

    // ---- setEngine ----
    var s1 = [];
    await V.setEngine('kurena', host(s1, { st: { available: true } }), true);
    eq('set_save', s1.indexOf('save:voice_engine=kurena') >= 0);
    eq('set_kurena_note', s1.indexOf('note:' + V.MSG.kurenaNote) >= 0);
    eq('set_status_called', s1.indexOf('status') >= 0);
    eq('set_avail_keep', s1.indexOf('note:' + V.MSG.kurenaNote) >= 0 && s1.indexOf('note:' + V.MSG.kurenaUnavailable) < 0);

    var s2 = [];
    await V.setEngine('kurena', host(s2, { st: { available: false } }), true);
    eq('set_unavail_overwrite', s2[s2.length - 1] === 'note:' + V.MSG.kurenaUnavailable);

    var s3 = [];
    await V.setEngine('edge', host(s3, {}), true);
    eq('set_edge_note', s3[s3.length - 1] === 'note:' + V.MSG.edgeNote);
    eq('set_edge_no_status', s3.indexOf('status') < 0);

    var s4 = [];
    await V.setEngine('kurena', host(s4, { st: { available: true } }), false);
    eq('set_no_note', only(s4, 'note:').length === 0 && s4.indexOf('status') < 0);
    eq('set_no_note_saved', s4.indexOf('save:voice_engine=kurena') >= 0);

    // ---- preview ----
    var p1 = [];
    await V.preview(host(p1, { path: 'C:\\p.wav' }));
    eq('preview_toast', p1.indexOf('toast:' + V.MSG.previewToast) >= 0);
    eq('preview_tts_line', p1.indexOf('tts:' + V.MSG.previewLine) >= 0);
    eq('preview_play', p1.indexOf('play:file:///C:/p.wav') >= 0);

    var p2 = [];
    await V.preview(host(p2, { path: '[x]' }));
    eq('preview_err_alert', p2.indexOf('alert:[x]') >= 0);

    // ---- unload ----
    var u1 = [];
    await V.unload(host(u1, {}));
    eq('unload_stop', u1.indexOf('stop') >= 0);
    eq('unload_toast', u1.indexOf('toast:' + V.MSG.unloadOk) >= 0);

    var u2 = [];
    await V.unload(host(u2, { stopThrow: true }));
    var t2 = only(u2, 'toast:')[0] || '';
    eq('unload_err_toast', t2.indexOf('toast:' + V.MSG.unloadFail + ': ') === 0);

    // ---- stats / version ----
    eq('stats_speaks', V.stats.speaks >= 6);
    eq('stats_sets', V.stats.sets >= 4);
    eq('stats_previews', V.stats.previews >= 2);
    eq('stats_unloads', V.stats.unloads >= 2);
    eq('stats_plays', V.stats.plays >= 2);
    eq('version', V.version === '0.1.0');

    window.__vores = JSON.stringify({ tot: tot, bad: bad, pass: tot - bad.length });
  })().catch(function (e) {
    window.__vores = JSON.stringify({ fatal: String(e && e.message || e) });
  });

  return 'kick';
})()
"""


def _run_voicetest():
    import traceback as _tb60
    out = os.path.join(cache_dir, "_voicetest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            window.evaluate_js(_VO_JS)
            got = ""
            for _ in range(80):
                time.sleep(0.25)
                try:
                    got = window.evaluate_js("window.__vores || ''")
                except Exception:
                    got = ""
                if got:
                    break
            res["result"] = got if got else '{"fatal":"timeout"}'
        except Exception:
            res["error"] = _tb60.format_exc()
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


# ===== 云端模型卡片渲染验收（DFY_CLOUDROWTEST=1）=====
_CLOUDROWTEST_JS = r"""
(async () => {
  const out = {ok:false, err:'', checks:{}, detail:{}};
  const diff = function(a,b){
    if(a===b) return '';
    let i = 0; while(i<a.length && i<b.length && a[i]===b[i]) i++;
    return JSON.stringify({at:i, old:a.slice(Math.max(0,i-40), i+40), now:b.slice(Math.max(0,i-40), i+40)});
  };
  const snap = function(rows){
    CLOUD_MODEL_ROWS = rows;
    window.__DFY_LEGACY_CLOUD = true;
    renderCloudModelRows();
    const a = document.getElementById('cloudModelList').innerHTML;
    window.__DFY_LEGACY_CLOUD = false;
    renderCloudModelRows();
    const b = document.getElementById('cloudModelList').innerHTML;
    return {same: a===b, lenA:a.length, lenB:b.length, diff:diff(a,b), html:b};
  };
  try{
    const ts = 1765500000000;
    const before = (window.__dfyCloud && window.__dfyCloud.stats) ? window.__dfyCloud.stats.renders : -1;

    // 1) 空清单：一句提示，没有卡片
    const r1 = snap([]);

    // 2) 免费模型、无实测：只该有「免费」徽标 + 字段行 + 能力行
    const r2 = snap([normCloudRow({id:'glm-4.7-flash', vision:false, thinking:true})]);

    // 3) 三行混合：实测成功（延迟 + 详情 + flash）/ 实测失败 / 工具未知
    const r3 = snap([
      normCloudRow({id:'glm-4.6v-flash', vision:true, thinking:true, context:204800, max_tokens:8192,
        note:'官方免费 · 支持看图',
        probe:{ok:true, ts:ts, model:'glm-4.6v-flash', latency:1234, flash:true,
               detail:{text:'ok', vision:'<能看图>', tools:'支持 & 回 400'}}}),
      normCloudRow({id:'deepseek-chat', name:'DeepSeek', tools:true,
        probe:{ok:false, ts:ts, model:'deepseek-chat', msg:'HTTP 401 未授权'}}),
      normCloudRow({id:'acme-x', probe:{ok:true, ts:ts, model:'acme-x', toolsUnknown:true}})
    ]);

    // 4) 别名/上限/别名提示等边界值：0 与空串都要落成「自动」占位而不是 0
    const r4 = snap([normCloudRow({id:'edge-1', name:'', context:0, max_tokens:4096, tools:true})]);

    out.checks.empty_same = r1.same;
    out.checks.free_same = r2.same;
    out.checks.mixed_same = r3.same;
    out.checks.edge_same = r4.same;
    out.checks.empty_text = r1.html.indexOf('还没有模型') > 0 && r1.html.indexOf('cm-card') < 0;
    out.checks.free_tag = r2.html.indexOf('cm-tag free') > 0 && r2.html.indexOf('官方免费') > 0;
    const nums4 = Array.prototype.map.call(document.querySelectorAll('#cloudModelList .cm-num'), function(x){return x.value});
    out.checks.probed_tag = r3.html.indexOf('实测 1.2s') > 0 && r3.html.indexOf('工具 ?') > 0;
    out.checks.fail_tag = r3.html.indexOf('实测失败') > 0 && r3.html.indexOf('HTTP 401 未授权') > 0;
    out.checks.detail_block = r3.html.indexOf('cm-detail') > 0 && r3.html.indexOf('&lt;能看图&gt;') > 0
                              && r3.html.indexOf('支持 &amp; 回 400') > 0;
    out.checks.flash_cls = r3.html.indexOf('cm-card flash') > 0;
    out.checks.card_count = (r3.html.match(/class="cm-card/g) || []).length === 3;
    out.checks.edge_auto = nums4.length === 2 && nums4[0] === '' && nums4[1] === '4096';

    const after = (window.__dfyCloud && window.__dfyCloud.stats) ? window.__dfyCloud.stats.renders : -1;
    out.detail.renders = {before: before, after: after};
    out.checks.stats_wired = after > before;

    // 复原：清空并回到 legacy 默认（模块优先）
    window.__DFY_LEGACY_CLOUD = false;
    CLOUD_MODEL_ROWS = [];
    renderCloudModelRows();
    out.checks.legacy_switch = !window.__dfyCloud.legacyOn() && !window.__DFY_LEGACY_CLOUD;

    out.detail.diffs = {r1:r1.diff, r2:r2.diff, r3:r3.diff, r4:r4.diff};
    out.detail.head3 = r3.html.slice(0, 700);
    out.detail.nums4 = nums4;
    out.detail.lens = {r1:[r1.lenA,r1.lenB], r2:[r2.lenA,r2.lenB], r3:[r3.lenA,r3.lenB], r4:[r4.lenA,r4.lenB]};
    out.ok = Object.keys(out.checks).every(function(k){return out.checks[k]});
  }catch(e){ out.err = String((e && e.stack) || e); }
  window.__cloudrow = JSON.stringify(out);
  return window.__cloudrow;
})()
"""


def _run_cloudrowtest():
    import traceback as _tb22
    out = os.path.join(cache_dir, "_cloudrowtest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["eval"] = window.evaluate_js(_CLOUDROWTEST_JS)
            time.sleep(1.0)
            try:
                res["result"] = window.evaluate_js("JSON.stringify(window.__cloudrow||null)")
            except Exception:
                res["result_error"] = "取不到结果"
        except Exception:
            res["error"] = _tb22.format_exc()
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


# ===== 云端页界面验收：打开设置 →「云端模型」页，截图（DFY_CLOUDSHOT=1）=====
_CLOUDSHOT_JS = r"""
(async () => {
  const out = {ok:false, err:'', base:'', model:'', rows:0, toggle:'', state:'', preset:''};
  try{
    openSettings();
    await new Promise(r=>setTimeout(r,400));
    switchTab('cloud');
    await new Promise(r=>setTimeout(r,1500));
    try{ document.getElementById('cloudModelList').scrollIntoView({block:'center'}); }catch(e){}
    await new Promise(r=>setTimeout(r,500));
    const g = (id) => (document.getElementById(id)||{}).value || '';
    out.base = g('cloudBase');
    out.model = g('cloudModel');
    out.rows = document.querySelectorAll('#cloudModelList .cm-card').length;
    out.toggle = (document.getElementById('cloudToggle')||{}).textContent || '';
    out.state = (document.getElementById('cloudState')||{}).textContent || '';
    out.preset = g('cloudPreset');
    out.tabOn = (document.getElementById('page-cloud')||{}).style ? document.getElementById('page-cloud').style.display !== 'none' : false;
    out.ok = out.tabOn && out.rows > 0;
  }catch(e){ out.err = String((e && e.message) || e); }
  window.__cloudshotS = JSON.stringify(out);
  return window.__cloudshotS;
})()
"""


def _run_cloudshot():
    import traceback as _tb21
    out = os.path.join(cache_dir, "_cloudshot.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["eval"] = window.evaluate_js(_CLOUDSHOT_JS)
            time.sleep(2.0)
            try:
                res["panel"] = window.evaluate_js("window.__cloudshotS||String(null)")
            except Exception:
                res["panel_error"] = "取不到 __cloudshot"
            try:
                h = _win_hwnd()
                if h:
                    p = os.path.join(cache_dir, "_shot_cloud.png")
                    _grab_window(h).save(p, "PNG")
                    res["shot"] = p
            except Exception:
                res["shot_error"] = _tb21.format_exc()
        except Exception:
            res["error"] = _tb21.format_exc()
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


_MPT_KICK = r"""
(function(){
window.__mpt={done:false};
var M=window.__dfyModel;
(async function(){
  var r={};
  try{
    var calls=0;
    var api1=async function(i){calls++;return {ok:true,thinking:false}};
    var c1={};
    r.caps_false=await M.probeCaps('t2',api1,c1);
    var n1=calls;
    r.caps_again=await M.probeCaps('t2',api1,c1);
    r.cache_hit=(calls===n1);
    r.caps_throw=await M.probeCaps('deepseek-r1:8b',async function(){throw new Error('x')},{});
    r.caps_notok=await M.probeCaps('qwq:32b',async function(){return {ok:false}},{});
    r.caps_empty=await M.probeCaps('',api1,{});
    r.vis_true=await M.probeVision('tvis',async function(){return {ok:true,vision:true}},{});
    r.vis_notok=await M.probeVision('qwen3-vl:8b',async function(){return {ok:false}},{});
    r.vis_empty=await M.probeVision('',async function(){return {ok:true,vision:true}},{});
    window.__mpt={done:true,r:r};
  }catch(e){window.__mpt={done:true,err:String((e&&e.stack)||e)}}
})();
return 'kicked';
})()
"""


_MPT_READ = r"""
JSON.stringify(window.__mpt||{done:false})
"""

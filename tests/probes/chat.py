# -*- coding: utf-8 -*-
# 从 大肥鱼AI.py 迁出的验收探针（A 包，2026-12-15）。
# 本文件由 dfy_probes.load() exec 进主模块命名空间，因此可直接用主程序里的
# 业务函数、os、路径变量；改名或删函数前先确认没有探针在用。

# ===== agent 无头自测（DFY_AGENTTEST=1）=====
# 为什么要有它：重启后窗口句柄常常拿不到，没法点界面做验收。
# 这里让页面自己挂上 __dfyOnAgent 记录器、自己调 agent_send，
# 再把事件序列回传成 JSON。能跑通就说明「流式推送 + 真实 WebView2」这一段是活的。
_AGENTTEST_JS = r"""
(() => {
  const st = {done:false, stage:'kick', kinds:[], deltaChars:0, answer:'',
              steps:0, step_names:[], stopped:'', result_ok:false, err:''};
  window.__agenttest = st;
  window.__dfyOnAgent = function(kind, data){
    try{
      if (st.kinds.indexOf(kind) < 0) st.kinds.push(kind);
      if (kind === 'delta') st.deltaChars += String((data && data.text) || '').length;
    }catch(_){}
  };
  (async () => {
    try{
      st.stage = 'calling';
      const r = await window.pywebview.api.agent_send(
        [{role:'system', content:'你是大肥鱼。用户问到具体目录、文件、屏幕时直接调工具去拿，别凭记忆猜，也别回答看不到。'},
         {role:'user', content:'列一下 G:\\doubaoG\\models 里有什么'}],
        null, 3);
      st.result_ok = !!(r && r.ok);
      st.answer = String((r && r.answer) || '').slice(0, 300);
      st.steps = ((r && r.steps) || []).length;
      st.step_names = ((r && r.steps) || []).map(function(s){ return s.name; });
      st.stopped = (r && r.stopped) || '';
      if (r && r.error) st.err = String(r.error);
      st.stage = 'finished';
    }catch(e){ st.err = String((e && e.message) || e); st.stage = 'error'; }
    st.done = true;
    try{ window.pywebview.api.selftest_report(JSON.stringify(st)); }catch(_){}
  })();
  return 'agenttest-started';
})()
"""


def _run_agenttest():
    """DFY_AGENTTEST=1：跑一遍真实 agent_send，把事件序列和断言写到 cache\\_agenttest.json 后退出。

    注意：必须在 loaded 事件之后再 evaluate_js。早于窗口就绪直接调，会把线程卡死
    （踩过一次：进程活着、窗口开着、就是永远没有结果）。
    """
    import traceback as _tb
    out = os.path.join(cache_dir, "_agenttest.json")
    trail = os.path.join(cache_dir, "_agenttest.trace.log")

    def _log(msg):
        try:
            with open(trail, "a", encoding="utf-8") as f:
                f.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
        except Exception:
            pass

    def _run():
        res = {"at": time.strftime("%Y-%m-%d %H:%M:%S")}
        time.sleep(2.5)                       # 让前端脚本先跑完（tools 注入等）
        try:
            _log("evaluate_js kick")
            window.evaluate_js(_AGENTTEST_JS)
            _log("kick ok")
        except Exception:
            res["kick_error"] = _tb.format_exc()
            _log("kick failed")
        got = _SELFTEST_EVT.wait(240)
        raw = _SELFTEST_BOX["data"]
        _log("wait returned %s reported=%s" % (got, bool(raw)))
        res["reported"] = bool(got)
        payload = None
        if raw:
            try:
                payload = json.loads(raw) if isinstance(raw, str) else raw
            except Exception:
                payload = {"raw": str(raw)[:500]}
        res["payload"] = payload

        p = payload if isinstance(payload, dict) else {}
        kinds = p.get("kinds") or []
        checks = {
            "event_delta": "delta" in kinds,      # 流式字真的推到页面了
            "event_run": "run" in kinds,
            "event_result": "result" in kinds,
            "event_done": "done" in kinds,
            "delta_chars": int(p.get("deltaChars") or 0) > 0,
            "has_answer": bool(str(p.get("answer") or "").strip()),
            "steps_ge_1": int(p.get("steps") or 0) >= 1,
            "list_dir_used": "list_dir" in (p.get("step_names") or []),
            "ok": bool(p.get("result_ok")),
        }
        res["checks"] = checks
        res["pass"] = all(checks.values())
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
            _log("result written pass=%s" % res["pass"])
        except Exception:
            _log("result write failed")
        time.sleep(0.5)
        os._exit(0)

    def _on_loaded():
        _log("loaded event fired")
        threading.Thread(target=_run, daemon=True, name="agenttest").start()

    try:
        window.events.loaded += _on_loaded
        _log("loaded hook registered")
    except Exception:
        _log("loaded hook failed, fallback to fixed delay")
        def _late():
            time.sleep(12.0)
            _on_loaded()
        threading.Thread(target=_late, daemon=True, name="agenttest-late").start()


# ===== 界面级自测：走真实 send()（DFY_UISENDTEST=1）=====
# 和上面的 agenttest 的区别：agenttest 是页面直接调 agent_send，绕过了界面；
# 这里真的往输入框里塞一句话、调 send()，再看聊天流里画出了什么。
# 验的是「send() 有没有切到后端循环」+「工具行 / 回答 / 历史配对」这三件事。
_UISENDTEST_JS = r"""
(() => {
  const LEGACY = __LEGACY__;   // true = 走前端 pump 那条老路（回退开关），false = 走后端 agent
  const st = {done:false, stage:'kick', err:'', events:{}, agentFlag:false,
              msgs:[], answer:'', toolRows:0, paired:true, unpaired:[],
              turn2:'', turn2Err:'', chatCalls:-1, legacy:LEGACY};
  window.__uisendtest = st;
  (async () => {
    try{
      const d = window.__dfy;
      if(!d){ st.err='window.__dfy 不存在'; st.done=true;
        try{ window.pywebview.api.selftest_report(JSON.stringify(st)); }catch(_){}
        return; }
      // 拦一层事件计数，别把原处理逻辑吃掉
      const prev = window.__dfyOnAgent;
      window.__dfyOnAgent = function(k, data){
        try{ st.events[k] = (st.events[k]||0) + 1; }catch(_){}
        if(!st.agentFlag) st.agentFlag = true;
        return prev ? prev.apply(null, arguments) : undefined;
      };
      // 干净会话，别把上一次的历史混进来（newChat 不动磁盘，测试完再把这条删掉）
      try{ if(typeof newChat==='function') newChat(); }catch(_){}
      if(LEGACY){ try{ localStorage.setItem('dfy_legacy_pump','1'); }catch(_){} }
      else { try{ localStorage.removeItem('dfy_legacy_pump'); }catch(_){} }
      d.msgs.length = 0; d.render();
      const inp = document.getElementById('input');
      // 题目要挑「不调工具就答不出来」的：
      // 不能用"列一下某目录"——send() 里有个目录预扫描，会把清单直接塞进系统提示，
      // 模型看到就照抄答案、根本不调工具（第一次跑就踩了这个，工具行是空的）。
      inp.value = '读一下 G:\\dafeiyu_v2\\data\\tools_policy.json，里面 policy 设的是哪个';
      st.stage = 'sending';
      await d.send();
      st.stage = 'collect';
      st.msgs = d.msgs.map(function(m){
        return {role:m.role, state:m.state||'', tool:m.tool_name||'',
                len:String(m.content||'').length,
                hasCalls:!!(m.tool_calls&&m.tool_calls.length),
                callId:m.tool_call_id||''};
      });
      const ai = d.msgs.filter(function(m){ return m.role==='assistant' && String(m.content||'').trim(); });
      st.answer = String(ai.length ? ai[ai.length-1].content : '').slice(0,200);
      st.toolRows = d.msgs.filter(function(m){ return m.role==='tool'; }).length;
      // 走了哪条路，看 chat.ts 的计数器：老路必然 >0，后端 agent 路必然是 0
      try{ st.chatCalls = (window.DFY && window.DFY.chatStats) ? window.DFY.chatStats.calls : -1; }catch(_){}
      // 历史配对：每条带 tool_call_id 的 tool 消息，前面必须有声明了同一个 id 的 assistant
      const ids = {};
      d.msgs.forEach(function(m){
        if(m.role==='assistant' && m.tool_calls) (m.tool_calls||[]).forEach(function(c){ if(c&&c.id) ids[c.id]=1; });
        if(m.role==='tool' && m.tool_call_id && !ids[m.tool_call_id]){ st.paired=false; st.unpaired.push(m.tool_call_id); }
      });
      st.stage = 'finished';
      // 第二轮：历史里已经带着 role:"tool" + tool_call_id，再发一次能过就说明
      // 「工具会话回填给模型」这条协议是通的（最容易 400 的地方）
      try{
        st.stage = 'turn2';
        inp.value = '刚才那个文件的 trusted 列表是空的吗？';
        await d.send();
        const ai2 = d.msgs.filter(function(m){ return m.role==='assistant' && String(m.content||'').trim(); });
        st.turn2 = String(ai2.length ? ai2[ai2.length-1].content : '').slice(0,200);
        if(/^⚠️/.test(st.turn2)) st.turn2Err = st.turn2;
        st.stage = 'finished';
      }catch(e){ st.turn2Err = '抛异常：'+String((e && e.message) || e); }
      // 测试会话由 Python 侧在退出前从 chats.json 里摘掉：界面里的 chats 是闭包变量，
      // JS 这边拿不到，硬删只会静默失败（踩过一次，脏数据留在历史里）
      try{ st.chatId = d.currentId; }catch(_){}
    }catch(e){ st.err = String((e && e.message) || e); st.stage = 'error'; }
    st.done = true;
    try{ window.pywebview.api.selftest_report(JSON.stringify(st)); }catch(_){}
  })();
  return 'uisendtest-started';
})()
"""


def _run_uisendtest():
    """DFY_UISENDTEST=1：真发一句话，看界面有没有走后端 agent 循环。结果写 cache\\_uisendtest.json。"""
    import traceback as _tb
    out = os.path.join(cache_dir, "_uisendtest.json")
    trail = os.path.join(cache_dir, "_uisendtest.trace.log")

    def _log(msg):
        try:
            with open(trail, "a", encoding="utf-8") as f:
                f.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
        except Exception:
            pass

    def _run():
        res = {"at": time.strftime("%Y-%m-%d %H:%M:%S")}
        _legacy = os.environ.get("DFY_UISENDTEST_LEGACY") == "1"
        res["mode"] = "legacy" if _legacy else "agent"
        time.sleep(3.0)                     # 等前端 boot / 模型探测跑完
        try:
            _log("evaluate_js kick mode=%s" % res["mode"])
            window.evaluate_js(_UISENDTEST_JS.replace("__LEGACY__", "true" if _legacy else "false"))
            _log("kick ok")
        except Exception:
            res["kick_error"] = _tb.format_exc()
            _log("kick failed")
        got = _SELFTEST_EVT.wait(300)
        raw = _SELFTEST_BOX["data"]
        _log("wait returned %s reported=%s" % (got, bool(raw)))
        res["reported"] = bool(got)
        payload = None
        if raw:
            try:
                payload = json.loads(raw) if isinstance(raw, str) else raw
            except Exception:
                payload = {"raw": str(raw)[:500]}
        res["payload"] = payload
        p = payload if isinstance(payload, dict) else {}
        ev = p.get("events") or {}
        checks = {
            "tool_row": int(p.get("toolRows") or 0) >= 1,                # 轨迹卡画出来了
            "paired": bool(p.get("paired")),                             # 历史能原样回给模型
            "has_answer": bool(str(p.get("answer") or "").strip()),
            "read_file_used": any(m.get("tool") == "read_file" for m in (p.get("msgs") or [])),
            "answer_matches_file": "auto" in str(p.get("answer") or "").lower(),   # 真读到了 policy=auto
            # 第二轮带着 tool 历史再发，没报错且拿到了回答
            "turn2_ok": bool(str(p.get("turn2") or "").strip()) and not p.get("turn2Err"),
        }
        if _legacy:
            # 老路：chat.ts 必须真的接住了请求（计数 >0），并且不该出现后端 agent 事件
            checks["chat_module_used"] = int(p.get("chatCalls") or 0) > 0
            checks["no_agent_events"] = sum(int(v or 0) for v in ev.values()) == 0
        else:
            # 新路：事件全到、chat.ts 计数必须是 0（证明没有第二套循环在偷偷跑）
            checks["agent_events"] = sum(int(v or 0) for v in ev.values()) > 0
            checks["event_delta"] = int(ev.get("delta") or 0) > 0
            checks["event_run"] = int(ev.get("run") or 0) > 0
            checks["event_result"] = int(ev.get("result") or 0) > 0
            checks["event_done"] = int(ev.get("done") or 0) > 0
            checks["event_meta"] = int(ev.get("meta") or 0) > 0          # token 用量也回来了
            checks["chat_module_idle"] = int(p.get("chatCalls") or 0) == 0
        res["checks"] = checks
        res["pass"] = all(checks.values())
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
            _log("result written pass=%s" % res["pass"])
        except Exception:
            _log("result write failed")

        # 把这次自测生成的会话从 chats.json 里摘掉，别脏用户的历史列表。
        # 要重试：saveChats 是异步写盘的，刚发完那一瞬间文件可能还在被写 / 还没轮到这条。
        try:
            cid = p.get("chatId")
            if cid:
                time.sleep(0.6)
                # 多轮摘：saveChats 是异步写盘，可能在第一次摘完之后又整份覆写回来
                for _round in range(4):
                    hit = False
                    for _i in range(4):
                        try:
                            with open(chats_file, "r", encoding="utf-8") as f:
                                arr = json.load(f)
                            n0 = len(arr)
                            arr2 = [c for c in arr if str(c.get("id")) != str(cid)]
                            if len(arr2) == n0:
                                time.sleep(0.25)
                                continue                 # 还没写进文件，等一下再摘
                            with open(chats_file, "w", encoding="utf-8") as f:
                                json.dump(arr2, f, ensure_ascii=False)
                            _log("test chat removed %s (%d->%d) round=%d" % (cid, n0, len(arr2), _round))
                            hit = True
                            break
                        except Exception as _e1:
                            _log("cleanup retry %d: %r" % (_i, _e1))
                            time.sleep(0.3)
                    time.sleep(0.6)
                    if not hit:
                        break                            # 这一轮文件里本来就没有，说明干净了
        except Exception:
            _log("test chat cleanup failed")
        time.sleep(0.5)
        os._exit(0)

    def _on_loaded():
        _log("loaded event fired")
        threading.Thread(target=_run, daemon=True, name="uisendtest").start()

    try:
        window.events.loaded += _on_loaded
        _log("loaded hook registered")
    except Exception:
        _log("loaded hook failed, fallback to fixed delay")
        def _late():
            time.sleep(12.0)
            _on_loaded()
        threading.Thread(target=_late, daemon=True, name="uisendtest-late").start()


# ===== 深度思考开关搬家验收（DFY_DEEPTHINKTEST=1）=====
_DT_JS = r"""
(function(){
  const out={checks:{},detail:{}};
  const w=window, M=w.__dfyDeepThink;
  const origModel=MODEL, origDT=deepThink;
  try{
    out.checks.facade=!!(M&&M.version==='0.1.0');
    const ids=['qwen3.6:8b','qwen3:8b','qwen4:7b','qwen5','deepseek-r1:7b','qwq:32b','magistral:24b','phi4-reasoning:14b','llama3:8b','','QWEN3:8B'];
    let leakSame=true; const ld=[];
    ids.forEach(function(id){
      w.__DFY_LEGACY_DEEPTHINK=true;  const a=_leaksNoThink(id);
      w.__DFY_LEGACY_DEEPTHINK=false; const b=_leaksNoThink(id);
      if(a!==b) leakSame=false;
      ld.push({id:id,a:a,b:b});
    });
    out.checks.leaks_same=leakSame; out.detail.leaks=ld;
    out.checks.leaks_vec=((M.leaksNoThink('qwen3.6:8b')===false)&&(M.leaksNoThink('qwen3:8b')===true)&&(M.leaksNoThink('qwq:32b')===true)&&(M.leaksNoThink(null)===false));

    const btn=document.getElementById('dtBtn');
    out.checks.btn=!!btn;
    let paintSame=true; const pd=[];
    [['llama3:8b',false,false],['deepseek-r1:7b',false,false],['llama3:8b',true,true],['llama3:8b',true,false]].forEach(function(c){
      MODEL=c[0]; deepThink=c[1];
      if(c[2]) _capsCache[c[0]]={}; else delete _capsCache[c[0]];
      w.__DFY_LEGACY_DEEPTHINK=true;  paintDeepThink();
      const a=[btn.textContent,btn.classList.contains('on'),btn.title].join('|');
      w.__DFY_LEGACY_DEEPTHINK=false; paintDeepThink();
      const b=[btn.textContent,btn.classList.contains('on'),btn.title].join('|');
      if(a!==b) paintSame=false;
      pd.push({c:c,a:a,b:b});
    });
    out.checks.paint_same=paintSame; out.detail.paint=pd;

    out.checks.off_tip=(
      (M.offTip('R1','deepseek-r1:7b')==='💬 深度思考已关闭：不再分析，按大肥鱼的性格直接回。\n（不过「R1」天生就在推理，思考链关不掉，它脑子里还会过一遍，只是分析不会写进正文。）')
      &&(M.offTip('L','llama3:8b')==='💬 深度思考已关闭：不再分析，按大肥鱼的性格直接回。')
    );
    out.checks.on_tip=(
      (M.onTip(true,'X')==='🔬 深度思考已开启：接下来会先拆问题再回答，准确性优先。')
      &&(M.onTip(false,'X')==='🔬 深度思考已开启：会先拆问题再回答，准确性优先。不过「X」本身没有思考链，靠提示词约束，看不到💭思考过程；想看到就换成「思考」或「深度」。')
    );
    out.checks.fail_tip=(
      (M.failTipR({ok:false})==='⚠️ 切换失败：插件没加载')
      &&(M.failTipR({error:'boom'})==='⚠️ 切换失败：boom')
      &&(M.failTipE(new Error('x'))==='⚠️ 切换失败：Error: x')
    );
    out.checks.hooked=(String(paintDeepThink).indexOf('paintPlan')>0)&&(String(toggleDeepThink).indexOf('offTip')>0)&&(String(_leaksNoThink).indexOf('leaksNoThink')>0);

    const bad=Object.keys(out.checks).filter(function(k){return !out.checks[k]});
    out.fail=bad; out.pass=Object.keys(out.checks).length-bad.length;
  }catch(e){ out.err=String((e&&e.stack)||e); }
  MODEL=origModel; deepThink=origDT;
  delete _capsCache['llama3:8b'];
  try{ paintDeepThink(); }catch(e){}
  try{ delete w.__DFY_LEGACY_DEEPTHINK; }catch(e){ w.__DFY_LEGACY_DEEPTHINK=false; }
  return JSON.stringify(out);
})()
"""


def _run_deepthinktest():
    import traceback as _tb43
    out = os.path.join(cache_dir, "_deepthinktest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_DT_JS)
        except Exception:
            res["error"] = _tb43.format_exc()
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


# ===== 工作模式循环文案搬家验收（DFY_AGENTLOOPTEST=1）=====
# agentLoop 要真模型才能跑，所以这里把老代码的拼装表达式在探针里原样镜像一份（OLD），
# 对 9 组假 act 逐函数比对；最后用源码断言确认薄壳真的接了模块。
_AL_JS = r"""
(function(){
  const out={checks:{},detail:{}};
  const w=window, M=w.__dfyAgentLoop;
  try{
    out.checks.facade=!!(M&&M.version==='0.1.0');
    const OLD={
      stepSay:function(s){return '👀 第'+s+'步：正在看屏幕分析…';},
      decideFail:function(e){return '❌ 决策出错：'+e.message;},
      historyLine:function(s,a){return '\n第'+s+'步：'+(a.reason||'')+' -> action='+(a.action||'');},
      isDone:function(a){return a.action==='done'||!a.action;},
      doneMsg:function(a){return '✅ 任务完成：'+(a.reason||'');},
      warn:function(a){return a._dangerous?'⚠️ 检测到危险操作（涉及删除/支付/卸载/关机等），请仔细核对！\n\n':'';},
      desc:function(a,pt){if(a.action==='click')return '点击 ('+pt.x+','+pt.y+')';if(a.action==='type')return '输入：「'+(a.text||'')+'」';return '按键：'+(a.key||'enter');},
      confirm:function(wd,d,a,isClick){return wd+'工作模式要执行：\n\n'+d+'\n原因：'+(a.reason||'')+'\n\n确定执行？'+(isClick?'（取消则停止）':'');},
      ok:function(a,d){if(a.action==='click')return '🖱 已'+d+' —— '+(a.reason||'');if(a.action==='type')return '⌨ 已'+d;return '🔘 已'+d;}
    };
    const acts=[
      {action:'click',x:0.1,y:0.9,reason:'点搜索'},
      {action:'click',x:0.5,y:0.5,reason:'危险操作',_dangerous:true},
      {action:'type',text:'hello world',reason:'输入关键词'},
      {action:'key',key:'enter',reason:''},
      {action:'key',reason:'默认键'},
      {action:'done',reason:'搞定'},
      {action:'',reason:'空 action'},
      {action:'unknown',reason:'怪动作'},
      {reason:'无 action 字段'}
    ];
    const pt={x:128,y:256};

    out.checks.kind=acts.every(function(a,i){
      const want=['click','click','type','key','key','none','none','none','none'][i];
      return M.kindOf(a)===want;
    });

    let sayOk=true; for(let s=1;s<=3;s++) if(M.stepSay(s)!==OLD.stepSay(s)) sayOk=false;
    out.checks.step_say=sayOk;

    out.checks.decide_fail=(M.decideFail({message:'boom'})===OLD.decideFail({message:'boom'}))&&(M.decideFail(new Error('x'))===OLD.decideFail(new Error('x')));

    let hOk=true, dOk=true, wOk=true, dsOk=true, cfOk=true, okOk=true, descOk=true;
    const dd=[];
    acts.forEach(function(a){
      const lineM=M.historyLine(3,a), lineO=OLD.historyLine(3,a);
      if(lineM!==lineO) hOk=false;
      if(M.isDone(a)!==OLD.isDone(a)) dOk=false;
      if(M.doneMsg(a)!==OLD.doneMsg(a)) dOk=false;
      if(M.warnOf(a)!==OLD.warn(a)) wOk=false;
      const k=M.kindOf(a);
      if(k==='type'||k==='key'){ if(M.descText(a)!==OLD.desc(a,pt)) dsOk=false; }
      const isClick=(k==='click');
      const descM=isClick?M.descClick(pt.x,pt.y):M.descText(a);
      const descO=OLD.desc(a,pt);
      if(descM!==descO) descOk=false;
      const wd=M.warnOf(a);
      if(M.confirmMsg(wd,descM,a.reason,isClick)!==OLD.confirm(wd,descO,a,isClick)) cfOk=false;
      const okM=isClick?M.okMsgClick(descM,a.reason):(k==='type'?M.okMsgType(descM):(k==='key'?M.okMsgKey(descM):''));
      if(k!=='none'){ if(okM!==OLD.ok(a,descO)) okOk=false; }
      dd.push({a:a.action||'(空)',line:lineM===lineO,desc:descM===descO});
    });
    out.checks.history_same=hOk;
    out.checks.done_same=dOk;
    out.checks.warn_same=wOk;
    out.checks.desc_same=descOk&&dsOk;
    out.checks.confirm_same=cfOk;
    out.checks.ok_same=okOk;
    out.detail.rows=dd;

    out.checks.danger_wrap=(M.confirmMsg(M.warnOf(acts[1]),'x','r',true).indexOf('⚠️ 检测到危险操作')===0);
    out.checks.click_tail=M.confirmMsg('','x','r',true).endsWith('确定执行？（取消则停止）');
    out.checks.type_tail=M.confirmMsg('','x','r',false).endsWith('确定执行？');
    out.checks.hooked=(String(agentLoop).indexOf('__dfyAgentLoop')>0)&&(String(agentLoop).indexOf('confirmMsg')>0);

    const bad=Object.keys(out.checks).filter(function(k){return !out.checks[k]});
    out.fail=bad; out.pass=Object.keys(out.checks).length-bad.length;
  }catch(e){ out.err=String((e&&e.stack)||e); }
  return JSON.stringify(out);
})()
"""


# ===== 工作模式实跑探针（DFY_AGENTLOOPLIVE=1）=====
# 真模型决策 + 真截图，但 click/type/key 被页面侧 spy 拦下不真执行；
# 页面侧 kick 异步 agentLoop，这里每 2 秒读一次 window.__alres，最多 90 秒。
def _run_agentlooplive():
    import traceback as _tb61
    out = os.path.join(cache_dir, "_agentlooplive.json")
    js_file = os.path.join(cache_dir, "agentloop_live.js")

    def _run():
        time.sleep(1.0)
        res = {}
        try:
            with open(js_file, encoding="utf-8") as f:
                code = f.read()
            res["kick"] = window.evaluate_js(code)
            for _ in range(45):
                time.sleep(2.0)
                try:
                    raw = window.evaluate_js("JSON.stringify(window.__alres||{done:false})")
                except Exception:
                    continue
                try:
                    state = json.loads(raw) if raw else {"done": False}
                except Exception:
                    continue
                if state.get("done"):
                    res["result"] = state
                    break
            else:
                res["timeout"] = True
                try:
                    res["partial"] = json.loads(window.evaluate_js("JSON.stringify(window.__alres||{})") or "{}")
                except Exception:
                    pass
        except Exception:
            res["error"] = _tb61.format_exc()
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


# ===== agent_send 真链路探针（DFY_AGENTSENDLIVE=1）=====
# 和真实使用完全同一条路：页面侧调 pywebview.api.agent_send(...)
# → 后端 dfy_agent.run_stream → dfy_llm.chat_stream → 11435/8090。
# 任务故意挑只读工具（read_file 一个已知内容的文件），auto=True 保证不被拦。
def _run_agentsendlive():
    import traceback as _tb64
    out = os.path.join(cache_dir, "_agentsendlive.json")
    target = os.path.join(cache_dir, "_probe_target.txt")
    try:
        with open(target, "w", encoding="utf-8") as f:
            f.write("芝麻开门-7f3a\n第二行\n")
    except Exception:
        pass

    def _run():
        time.sleep(1.0)
        res = {}
        try:
            kick = (
                "window.__ags = {events: [], done: null};"
                "window.__dfyOnAgent = function(k, d){"
                "  (window.__ags.events = window.__ags.events || []).push([k, d]);"
                "};"
                "window.pywebview.api.agent_send("
                + json.dumps([{"role": "user", "content":
                               "请用 read_file 工具读一下 %s，然后告诉我第一行的内容。只读这一个文件，不要做别的。" % target}],
                             ensure_ascii=False)
                + ", null, 2, true, [], {})"
                "  .then(function(r){ window.__ags.done = r; })"
                "  .catch(function(e){ window.__ags.done = {ok: false, error: String(e)}; });"
                "'kicked';"
            )
            res["kick"] = window.evaluate_js(kick)
            for _ in range(45):
                time.sleep(2.0)
                raw = window.evaluate_js("JSON.stringify(window.__ags||{done:null})")
                try:
                    st = json.loads(raw) if raw else {"done": None}
                except Exception:
                    continue
                if st.get("done"):
                    res["done"] = st.get("done")
                    res["events"] = st.get("events") or []
                    break
            else:
                res["timeout"] = True
                try:
                    res["partial"] = json.loads(
                        window.evaluate_js("JSON.stringify(window.__ags||{})") or "{}")
                except Exception:
                    pass
        except Exception:
            res["error"] = _tb64.format_exc()
        try:
            res["audit"] = audit_tail(15)
        except Exception:
            pass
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


# ===== send() 主链路 mock 回归（DFY_SENDMOCK=1）=====
# cache/sendmock.js 把 fetch 换成假流、把有副作用的 api 换成空实现，
# 然后调真实的 send() 跑一轮假对话，验证消息流 / 气泡收尾 / 阶段打点 / busy 复位。
def _run_sendmock():
    import traceback as _tb63
    js_file = os.path.join(cache_dir, "sendmock.js")
    out = os.path.join(cache_dir, "_sendmock.json")

    def _run():
        time.sleep(1.0)
        res = {}
        try:
            with open(js_file, encoding="utf-8") as f:
                code = f.read()
            res["kick"] = window.evaluate_js(code)
            for _ in range(40):
                time.sleep(1.0)
                raw = window.evaluate_js("JSON.stringify(window.__smres||{done:false})")
                try:
                    st = json.loads(raw) if raw else {"done": False}
                except Exception:
                    continue
                if st.get("done"):
                    res["result"] = st.get("res")
                    break
            else:
                res["timeout"] = True
        except Exception:
            res["error"] = _tb63.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=1)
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


# ===== 聚合回归（DFY_VERIFY=1）：同步 19 项 + 异步 7 项 =====
# cache/_verify.js（同步包）与 cache/_verify_async.json（异步清单，含 kick JS 与结果变量名）
# 由 G:\dafeiyu_v2\cache\build_verify.py 从本文件的各探针变量现场拼出；
# 单项抛错不影响其它项；结果落 _verify.json，判定用同一个 py 的 --judge。
def _run_verifyjs():
    import traceback as _tb62
    js_file = os.path.join(cache_dir, "_verify.js")
    async_file = os.path.join(cache_dir, "_verify_async.json")
    out = os.path.join(cache_dir, "_verify.json")

    def _run():
        time.sleep(1.0)
        res = {}
        try:
            with open(js_file, encoding="utf-8") as f:
                code = f.read()
            res["result"] = window.evaluate_js(code)
        except Exception:
            res["error"] = _tb62.format_exc()

        # —— 异步段：逐项 kick（先清空结果变量），最多等 36 秒/项 ——
        async_res = {}
        try:
            with open(async_file, encoding="utf-8") as f:
                items = json.load(f)
        except Exception:
            items = []
        for it in items:
            name = it.get("name") or "?"
            read = it.get("read") or ""
            val = None
            try:
                window.evaluate_js("%s = null;" % read)
                window.evaluate_js(it.get("js") or "")
                for _ in range(24):
                    time.sleep(1.5)
                    raw = window.evaluate_js("JSON.stringify(%s || null)" % read)
                    if raw and raw != "null":
                        try:
                            val = json.loads(raw)
                        except Exception:
                            val = raw
                        break
            except Exception:
                val = {"__err": _tb62.format_exc()[:600]}
            async_res[name] = val
        res["async"] = async_res

        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False)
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


# 通用一次性查询（DFY_EVALJS=1）：把 cache/_eval.js 丢进页面执行，结果写 _eval.json。
# 只读用途，不写任何业务状态；查完记得删 _eval.js。
def _run_evaljs():
    import traceback as _tb47
    js_file = os.path.join(cache_dir, os.environ.get("DFY_EVALFILE") or "_eval.js")
    out = os.path.join(cache_dir, "_eval.json")

    def _run():
        time.sleep(1.0)
        res = {}
        try:
            with open(js_file, encoding="utf-8") as f:
                code = f.read()
            res["result"] = window.evaluate_js(code)
        except Exception:
            res["error"] = _tb47.format_exc()
        try:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        # DFY_EVALKEEP=1：跑完不退出，留着窗口给截图用（截完手动杀掉实例）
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


# ===== 真·端到端：后端不可用时界面怎么收场（DFY_LLMDOWN=1）=====
# 把 api_base 指到一个没人听的端口（不动真 11435，不影响主实例），
# 然后从输入框真发一句，看界面是不是「留住半句话 + 错误 + 气泡停住」。
_LLMDOWN_KICK_JS = r"""
(function(){
  window.__llmdownState = function(){
    try{
      var last=null;
      for(var i=msgs.length-1;i>=0;i--){ if(msgs[i].role==='assistant'){ last=msgs[i]; break; } }
      var c = last? String(last.content||'') : '';
      return { busy: !!busy, count: msgs.length,
               content: c,
               pending: last? !!last.pending : null,
               hasErr: c.indexOf('⚠️ 错误') >= 0,
               kinds: window.__llmKinds||{},
               log: (window.__llmLog||[]).slice(-12),
               evstats: (window.__dfyAgentEvents&&window.__dfyAgentEvents.stats)||null,
               done: (!busy) && !!last && !last.pending };
    }catch(e){ return { err: String((e&&e.message)||e) }; }
  };
  var inp=document.getElementById('input');
  if(!inp) return 'no-input';
  // 数一数界面到底收到了哪些事件（用来判断「字没流出来」是后端没推还是前端没收）
  window.__llmKinds={};
  window.__llmLog=[];
  window.__llmTail=function(){
    for(var i=msgs.length-1;i>=0;i--){
      if(msgs[i].role==='assistant')return String(msgs[i].content||'')
        .replace(/\n/g,'\\n').slice(-60);
    }
    return 'NO-AI';
  };
  var _o=window.__dfyOnAgent;
  window.__dfyOnAgent=function(k,d){
    var r=_o.apply(window,arguments);           // 先走原处理，再看结果
    try{
      window.__llmKinds[k]=(window.__llmKinds[k]||0)+1;
      window.__llmLog.push(k+' => '+window.__llmTail());
    }catch(e){}
    return r;
  };
  inp.value='这一句应该失败';
  send();
  return 'kicked';
})()
"""


def _run_llmdown():
    import traceback as _tb49
    out = os.path.join(cache_dir, "_llmdown.json")

    def _run():
        time.sleep(1.5)
        mode = (os.environ.get("DFY_LLMDOWN") or "").strip().lower()
        res = {"mode": mode}
        if mode == "half":
            try:
                _llmdown_half_server()
                res["server"] = "half"
                time.sleep(0.3)
            except Exception:
                res["server_error"] = _tb49.format_exc()[:800]
        try:
            import api_base as _ab
            _ab.base = lambda: "http://127.0.0.1:11499"     # 没人听的端口
            res["patched_url"] = _ab.url("/api/chat")
        except Exception:
            res["patch_error"] = _tb49.format_exc()[:800]
        try:
            res["kick"] = window.evaluate_js(_LLMDOWN_KICK_JS)
        except Exception:
            res["kick_error"] = _tb49.format_exc()[:800]
        state = {}
        for _i in range(40):                                 # 最多等 16 秒
            time.sleep(0.4)
            try:
                raw = window.evaluate_js(
                    "JSON.stringify(window.__llmdownState?window.__llmdownState():{})")
                state = json.loads(raw or "{}")
            except Exception:
                state = {"read_error": 1}
            if state.get("done") is True:
                break
        res["state"] = state
        res["push"] = dict(_AGENT_PUSH_STATS)
        res["push"]["kinds"] = dict(_AGENT_PUSH_STATS["kinds"])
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

    # loaded 不触发时不能一声不响地等到超时：外面只看到「没写出结果文件」，
    # 分不清是窗口没起来还是断言没过。这里加一条兜底，先把状态落盘再退。
    _fired = {"v": False}

    def _start():
        if _fired["v"]:
            return
        _fired["v"] = True
        threading.Thread(target=_run, daemon=True).start()

    try:
        window.events.loaded += _start
        threading.Timer(25.0, _start).start()
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _start()), daemon=True).start()


# ===== 真机卡片「依据」端到端（DFY_CARDLIVE=1）=====
# 真模型 + 真工具 + 真渲染：让它读一个文件，然后去聊天流里读那张工具卡片右上角的字。
# 探针能验「渲染函数对接上 rule 会输出什么」，验不了「这张卡片真的挂到了界面上」。
_CARDLIVE_KICK_JS = r"""
(function(){
  window.__cardLiveState = function(){
    var rows=[], domTags=[];
    try{
      for(var i=0;i<msgs.length;i++){
        var m=msgs[i];
        if(m.role==='tool') rows.push({name:String(m.tool_name||''), rule:String(m.rule||''),
                                       state:String(m.state||''), len:String(m.content||'').length});
      }
    }catch(e){}
    try{
      var ns=document.querySelectorAll('.tool-trace .tt-tag');
      for(var j=0;j<ns.length;j++) domTags.push(String(ns[j].textContent||''));
    }catch(e){}
    var last=null;
    try{ for(var k=msgs.length-1;k>=0;k--){ if(msgs[k].role==='assistant'){ last=msgs[k]; break; } } }catch(e){}
    return { busy: !!busy, rows: rows, domTags: domTags,
             count: (function(){ try{ return msgs.length }catch(e){ return -1 } })(),
             tail: last ? String(last.content||'').slice(-120) : '',
             pending: last ? !!last.pending : null,
             done: (!busy) && !!last && !last.pending };
  };
  var inp=document.getElementById('input');
  if(!inp) return 'no-input';
  inp.value='用 read_file 工具读一下 G:\\dafeiyu_v2\\cache\\_cardlive_target.txt，然后只告诉我前三行是什么。别用别的工具。';
  send();
  return 'kicked';
})()
"""


def _run_cardlive():
    import traceback as _tb51
    out = os.path.join(cache_dir, "_cardlive.json")

    def _run():
        time.sleep(3.0)
        res = {}
        try:
            res["kick"] = window.evaluate_js(_CARDLIVE_KICK_JS)
        except Exception:
            res["kick_error"] = _tb51.format_exc()[:800]
        state = {}
        for _i in range(150):              # 最多等 120 秒：真模型要推理，还要真跑一次工具
            time.sleep(0.8)
            try:
                raw = window.evaluate_js(
                    "JSON.stringify(window.__cardLiveState?window.__cardLiveState():{})")
                state = json.loads(raw or "{}")
            except Exception:
                state = {"read_error": 1}
            if state.get("done") is True and (state.get("rows") or []):
                break
        res["state"] = state
        res["push"] = {"ok": _AGENT_PUSH_STATS.get("ok"),
                       "fail": _AGENT_PUSH_STATS.get("fail")}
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

    _fired = {"v": False}

    def _start():
        if _fired["v"]:
            return
        _fired["v"] = True
        threading.Thread(target=_run, daemon=True).start()

    try:
        window.events.loaded += _start
        threading.Timer(30.0, _start).start()      # 真模型要等更久，但兜底不能省
    except Exception:
        threading.Thread(target=lambda: (time.sleep(12.0), _start()), daemon=True).start()


# ===== 发送阶段时间线验收（DFY_SENDTRACETEST=1）=====
# 纯函数验收：dt 累加、卡住阈值边界、结束后时间冻结、时钟倒退不记负数。
_STR_JS = r"""
(function(){
var T=window.__dfySendTrace;
var out={};
function eq(k,v){out[k]=v===true}
if(!T){return JSON.stringify({fatal:'no __dfySendTrace'})}
if(typeof T.line!=='function'){return JSON.stringify({fatal:'no line()'})}
var t0=1000000;
var a=T.begin(t0,'p1');
eq('begin_steps_empty',a.steps.length===0);
eq('begin_not_done',a.done===false);
eq('begin_id',a.id==='p1');
eq('begin_runs',T.stats.runs>=1);
eq('mark_null',T.mark(null,'x',1)===null);
T.mark(a,'route',t0+100);
eq('mark1_dt_100',a.steps[0]&&a.steps[0].dt===100);
T.mark(a,'prompt',t0+500);
eq('mark2_dt_400',a.steps[1]&&a.steps[1].dt===400);
eq('steps_len_2',a.steps.length===2);
eq('elapsed_1s',T.elapsed(a,t0+1000)===1000);
eq('total_open_minus1',T.total(a)===-1);
eq('stalled_14999_false',T.isStalled(a,t0+14999)===false);
eq('stalled_15000_true',T.isStalled(a,t0+15000)===true);
eq('stalled_custom_2000',T.isStalled(a,t0+2000,2000)===true);
eq('top1_prompt',T.top(a,1)[0].n==='prompt');
eq('top_all_2',T.top(a,10).length===2);
var s1=T.summarize(a,t0+15000);
eq('sum_open_head',s1.indexOf('进行中')===0);
eq('sum_open_has_route',s1.indexOf('route 100ms')>0);
T.end(a,'ok',t0+2000);
eq('end_done',a.done===true);
eq('end_outcome',a.outcome==='ok');
eq('total_2000',T.total(a)===2000);
eq('elapsed_closed_frozen',T.elapsed(a,t0+99999)===2000);
eq('stalled_after_end_false',T.isStalled(a,t0+99999)===false);
eq('sum_end_head',T.summarize(a,t0+99999).indexOf('ok 2.0s')===0);
eq('end_appends_tail',a.steps.length===3&&a.steps[2].n==='end'&&a.steps[2].dt===1500);
eq('end_then_top',T.top(a,1)[0].n==='end');
eq('end_null',T.end(null,'x',1)===null);
var b=T.begin(t0);
T.mark(b,'x',t0-500);
eq('backwards_dt_zero',b.steps[0].dt===0);
eq('stats_runs_2',T.stats.runs>=2);
eq('version_010',T.version==='0.1.0');
eq('legacy_off',T.legacyOn()===false);

// ---------- line()：左下角那一行 ----------
var n0=T.line(null,0);
eq('line_null_idle',n0.level==='idle'&&n0.text==='');
var c=T.begin(t0);
var l1=T.line(c,t0+500);
eq('line_run_level',l1.level==='run');
eq('line_run_text',l1.text.indexOf('开始')>0&&l1.text.indexOf('0.5s')>0);
T.mark(c,'stream',t0+600);
var l2=T.line(c,t0+16000);
eq('line_slow_level',l2.level==='slow');
eq('line_slow_warn',l2.text.indexOf('可能卡住')>0);
eq('line_slow_name',l2.text.indexOf('stream')>0);
T.end(c,'blocked',t0+17000);
var l3=T.line(c,t0+17000);
eq('line_blocked_idle',l3.level==='idle'&&l3.text==='');
var d=T.begin(t0);
T.mark(d,'prompt',t0+400);
T.mark(d,'stream',t0+6400);
T.end(d,'ok',t0+7000);
var l4=T.line(d,t0+8000);
eq('line_ok_level',l4.level==='ok');
eq('line_ok_done',l4.text.indexOf('✓ 完成')===0);
eq('line_ok_total',l4.text.indexOf('7.0s')>0);
eq('line_ok_slowest',l4.text.indexOf('最慢 stream 6.0s')>0);
var e=T.begin(t0);
T.end(e,'err',t0+1000);
var l5=T.line(e,t0+1000);
eq('line_err_level',l5.level==='err');
eq('line_err_text',l5.text.indexOf('✕ 出错')===0);
var f=T.begin(t0);
T.end(f,'attach-fail',t0+300);
eq('line_attach_fail',T.line(f,t0+300).text.indexOf('附件未通过')>0);
var g=T.begin(t0);
T.end(g,'time',t0+50);
eq('line_time_label',T.line(g,t0+50).text.indexOf('本地时钟')>0);
var h=T.begin(t0);
T.end(h,'web',t0+2000);
eq('line_web_label',T.line(h,t0+2000).text.indexOf('联网搜索')>0);

// ---------- history / historyHtml（审计面板那一块） ----------
T.history.length=0;
var h1=T.begin(t0,'h1');
eq('hist_push',T.history.length===1&&T.history[0]===h1);
var i;
for(i=0;i<12;i++)T.begin(t0+i,'hx');
eq('hist_cap',T.history.length===8);
eq('hist_cap_num',T.HIST_MAX===8);
T.end(h1,'ok',t0+1200);
eq('hist_html_empty',T.historyHtml([],0)==='');
var hh=T.historyHtml([h1],t0+2000);
eq('hist_html_head',hh.indexOf('发送耗时 · 最近 1 次')>0);
eq('hist_html_lab',hh.indexOf('>完成<')>0);
eq('hist_html_sec',hh.indexOf('1.2s')>0);
eq('hist_html_tail',hh.indexOf('最慢 收尾 1.2s')>0);
eq('hhmmss_fmt',/^\d{2}:\d{2}:\d{2}$/.test(T.hhmmss(Date.now())));
// 起点异常（探针用的 t0=1e6 这种）不能让面板蹦出十几亿秒
var hbad=T.historyHtml([{id:'b',start:1000000,steps:[],outcome:'',done:false,endAt:0}],Date.now());
eq('hist_odd_dash',hbad.indexOf('—s')>0);
eq('hist_odd_no_absurd',hbad.indexOf('1797')<0);
var hok=T.historyHtml([{id:'c',start:Date.now()-2000,steps:[],outcome:'ok',done:true,endAt:Date.now()}],Date.now());
eq('hist_ok_2s',hok.indexOf('2.0s')>0);
eq('hist_ok_no_dash',hok.indexOf('—s')<0);

var _ks=Object.keys(out);
var bad=_ks.filter(function(k){return out[k]!==true});
out.__bad=bad;
out.__total=_ks.length;
out.__pass=_ks.length-bad.length;
return JSON.stringify(out);
})()
"""


def _run_sendtracetest():
    import traceback as _tb58
    out = os.path.join(cache_dir, "_sendtracetest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_STR_JS)
        except Exception:
            res["error"] = _tb58.format_exc()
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


# ===== 左下角发送细字截图验收（DFY_SENDTRAILSHOT=1）=====
# 造一条进行中的假 trace 塞进门面，paint 一次，PrintWindow 抓窗口，证明这行真的画出来了。
_STSHOT_JS = r"""
(function(){
  var T = window.__dfySendTrace;
  if (!T) { return JSON.stringify({ fatal: 'no sendtrace' }); }
  var t0 = Date.now() - 4200;
  var tr = T.begin(t0, 'shot');
  T.mark(tr, 'route', t0 + 40);
  T.mark(tr, 'prompt', t0 + 260);
  T.mark(tr, 'stream', t0 + 380);
  DFY.sendTraceStats.last = tr;
  try { paintSendTrail(); } catch (e) { return JSON.stringify({ fatal: String(e) }); }
  var el = document.getElementById('sendTrail');
  if (!el) { return JSON.stringify({ fatal: 'no el' }); }
  return JSON.stringify({ text: el.textContent, disp: el.style.display, lv: el.getAttribute('data-lv') });
})()
"""


def _run_sendtrailshot():
    import traceback as _tb59
    out = os.path.join(cache_dir, "_sendtrailshot.json")

    def _run():
        time.sleep(0.9)
        res = {}
        try:
            res["dom"] = window.evaluate_js(_STSHOT_JS)
            time.sleep(1.0)
            hwnd = _win_hwnd()
            res["hwnd"] = hwnd
            png = os.path.join(cache_dir, "_shot_sendtrail.png")
            _grab_window(hwnd).save(png)
            res["shot"] = png
        except Exception:
            res["error"] = _tb59.format_exc()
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


def _run_agentlooptest():
    import traceback as _tb44
    out = os.path.join(cache_dir, "_agentlooptest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_AL_JS)
        except Exception:
            res["error"] = _tb44.format_exc()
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


# ===== send() 纯决策层验收（DFY_SENDPLANTEST=1）=====
_SENDPLANTEST_JS = r"""
(function(){
  const out = {ok:false, err:'', checks:{}, detail:{}};
  const J = function(x){return JSON.stringify(x)};
  try{
    const SP = window.__dfySendPlan;

    // 老实现（照抄 legacy 里的表达式），用来逐个对拍
    const oldCtx = function(stk,text){ return (stk?((stk.name||'')+' '+(text||'')).trim():text); };
    const oldFallback = function(LP,lang,kind){
      var head=(LP[lang]||'')+'\n\n你叫「大肥鱼AI」，运行在用户本地电脑上。';
      if(kind==='missing') return head+'\n\n【这一轮】用户问什么就答什么，像发微信：一两句口语，不分行、不报时间。';
      return head;
    };
    const oldEnsure = function(ids,model){
      if(ids.indexOf(model)<0) return {model:ids[0],changed:true};
      return {model:model,changed:false};
    };
    const oldOpts = function(ctxLimit,temperature,maxPredict){
      var o={num_ctx:ctxLimit,temperature:temperature};
      if(maxPredict>0)o.num_predict=maxPredict;
      return o;
    };
    const oldAgent = function(messages,model,temperature,ctxLimit,maxPredict,hasThink,think){
      var o={num_predict:(maxPredict||1200),temperature:temperature,num_ctx:ctxLimit};
      if(hasThink&&typeof think==='boolean')o.think=think;
      return {messages:messages,model:model,maxSteps:4,tools:[],opts:o};
    };

    // 1) ctxTextOf
    const ctxCases = [
      [null,'你好'],
      [{name:'摸鱼'},''],
      [{name:''},'看这个'],
      [{name:'开心 '},' 哈 '],
      [{name:undefined},''],
      [{name:'无语'},'这张图如何']
    ];
    let ctxAll = true;
    out.detail.ctx = ctxCases.map(function(c){
      const a = oldCtx(c[0],c[1]), b = SP.ctxTextOf(c[0],c[1]);
      if(a !== b) ctxAll = false;
      return {same:a===b, old:a, now:b};
    });
    out.checks.ctx_same = ctxAll;

    // 2) fallbackPrompt 两种 kind
    const LP = {'zh-CN':'你是中文助手。','en':'You are helpful.'};
    const fbCases = [['zh-CN','error'],['zh-CN','missing'],['en','error'],['xx','missing']];
    let fbAll = true;
    out.detail.fb = fbCases.map(function(c){
      const a = oldFallback(LP,c[0],c[1]), b = SP.fallbackPrompt(LP,c[0],c[1]);
      if(a !== b) fbAll = false;
      return {same:a===b, len:[a.length,b.length]};
    });
    out.checks.fb_same = fbAll;
    // 两种 kind 必须真的不同（防止我把两条文案合并了）
    out.checks.fb_kinds_differ = SP.fallbackPrompt(LP,'zh-CN','error') !== SP.fallbackPrompt(LP,'zh-CN','missing');
    out.checks.fb_has_round_hint = SP.fallbackPrompt(LP,'zh-CN','missing').indexOf('【这一轮】') > 0;
    out.checks.fb_no_round_hint = SP.fallbackPrompt(LP,'zh-CN','error').indexOf('【这一轮】') < 0;

    // 3) ensureModel
    const emCases = [[['a','b'],'b'],[['a','b'],'z'],[['only'],'x'],[[],'z']];
    let emAll = true;
    out.detail.em = emCases.map(function(c){
      const a = oldEnsure(c[0],c[1]), b = SP.ensureModel(c[0],c[1]);
      const same = (a.model===b.model)&&(a.changed===b.changed);
      if(!same) emAll = false;
      return {same:same, old:a, now:b};
    });
    out.checks.em_same = emAll;

    // 4) buildOptions
    const opCases = [[8192,0.85,0],[8192,0.85,undefined],[8192,0.7,3000],[4096,1,-1],[8192,0.85,1200]];
    let opAll = true;
    out.detail.op = opCases.map(function(c){
      const a = oldOpts(c[0],c[1],c[2]), b = SP.buildOptions({ctxLimit:c[0],temperature:c[1],maxPredict:c[2]});
      const same = J(a)===J(b);
      if(!same) opAll = false;
      return {same:same, old:a, now:b};
    });
    out.checks.op_same = opAll;
    out.checks.op_no_zero_key = !('num_predict' in SP.buildOptions({ctxLimit:8,temperature:1,maxPredict:0}));

    // 5) agentArgs
    const msgs=[{role:'system',content:'s'},{role:'user',content:'u'}];
    const agCases = [
      ['思考开',   msgs,'m1',0.85,8192,0,    true,  true],
      ['思考关',   msgs,'m1',0.85,8192,3000, true,  false],
      ['不支持思考',msgs,'m1',0.7, 4096,0,    false, true],
      ['think为null',msgs,'m1',0.85,8192,0,  true,  null],
      ['无预算',   msgs,'m1',0.9, 8192,undefined,true,true]
    ];
    let agAll = true;
    out.detail.ag = agCases.map(function(c){
      const a = oldAgent(c[1],c[2],c[3],c[4],c[5],c[6],c[7]);
      const b = SP.agentArgs({messages:c[1],model:c[2],temperature:c[3],ctxLimit:c[4],maxPredict:c[5],hasThink:c[6],think:c[7]});
      const same = J(a)===J(b);
      if(!same) agAll = false;
      return {name:c[0], same:same, old:a.opts, now:b.opts};
    });
    out.checks.ag_same = agAll;
    // think 键的存在性单独钉死：不能无条件带上
    out.checks.ag_think_key_conditional = (function(){
      const a = SP.agentArgs({messages:[],model:'m',temperature:1,ctxLimit:8,hasThink:false,think:true});
      const b = SP.agentArgs({messages:[],model:'m',temperature:1,ctxLimit:8,hasThink:true,think:null});
      const c = SP.agentArgs({messages:[],model:'m',temperature:1,ctxLimit:8,hasThink:true,think:false});
      return !('think' in a.opts) && !('think' in b.opts) && (c.opts.think === false);
    })();
    out.checks.ag_shape = (function(){
      const r = SP.agentArgs({messages:msgs,model:'m',temperature:1,ctxLimit:8,hasThink:false});
      return r.maxSteps===4 && Array.isArray(r.tools) && r.tools.length===0 && r.messages===msgs && r.model==='m';
    })();

    const st = window.DFY && window.DFY.sendPlanStats;
    out.detail.stats = st ? JSON.parse(JSON.stringify(st)) : null;
    out.checks.stats_wired = !!st && st.ctx>=6 && st.fallback>=8 && st.model>=4 && st.options>=6 && st.agentArgs>=8;

    window.__DFY_LEGACY_SENDPLAN = false;
    out.checks.legacy_switch = !!SP && !SP.legacyOn();
    out.ok = Object.keys(out.checks).every(function(k){return out.checks[k]});
  }catch(e){ out.err = String((e && e.stack) || e); }
  window.__sendplan = JSON.stringify(out);
  return window.__sendplan;
})()
"""


def _run_sendplantest():
    import traceback as _tb34
    out = os.path.join(cache_dir, "_sendplantest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["result"] = window.evaluate_js(_SENDPLANTEST_JS)
        except Exception:
            res["error"] = _tb34.format_exc()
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


# ===== 发送入口路由验收（DFY_SENDTEST=1）=====
_SENDTEST_JS = r"""
(function(){
  const out = {ok:false, err:'', checks:{}, detail:{}};
  const OLDTIME = /^[\s，。？?！!]*(?:现在|当前|今天|此刻)?(?:的)?(?:系统|本机|本地|精确|准确|具体)?(?:的)?(?:时间|几点|几点了|日期|几号|多少号|星期几|周几|礼拜几)[\s，。？?！!]*$/;
  try{
    const S = window.__dfySend;

    // 1) 纯时间问题的正则：老写法 vs 模块，逐样本一致
    const samples = ['现在几点','几点了？','今天几号','星期几','系统时间','当前精确时间','你好',
                     '现在几点了啊','现在几点 顺便说下天气','  今天  ','几号？','几点','本周几点','现在是什么时候'];
    const rt = samples.map(function(s){return OLDTIME.test(s.trim()) === S.pureTimeQ(s)});
    out.checks.time_regex_same = rt.every(Boolean);
    out.detail.time_samples = samples.map(function(s){return [s, OLDTIME.test(s.trim()), S.pureTimeQ(s)]});

    // 2) 路由矩阵：steps / blockedBy / keepSticker
    const cases = [
      [{text:'',hasSticker:false,busy:false,webOn:false}, '', 'empty', true ],
      [{text:'   ',hasSticker:false,busy:false,webOn:false}, '', 'empty', true ],
      [{text:'hi',hasSticker:false,busy:true,webOn:false}, '', 'busy', false],
      [{text:'',hasSticker:true,busy:true,webOn:false}, '', 'busy', false],
      [{text:'现在几点',hasSticker:false,busy:false,webOn:false}, 'time>chat', '', false],
      [{text:'现在几点',hasSticker:false,busy:false,webOn:true}, 'time>web>chat', '', false],
      [{text:'现在几点',hasSticker:true,busy:false,webOn:true}, 'chat', '', false],
      [{text:'帮我看看这图',hasSticker:false,busy:false,webOn:true}, 'web>chat', '', false],
      [{text:'帮个忙',hasSticker:false,busy:false,webOn:false}, 'chat', '', false]
    ];
    const rows = cases.map(function(c){
      const r = S.route(c[0]);
      return {in:c[0], steps:r.steps.join('>'), want:c[1], blocked:r.blockedBy, wantBlocked:c[2],
              keep:r.keepSticker, wantKeep:c[3]};
    });
    out.checks.steps_matrix = rows.every(function(x){return x.steps === x.want});
    out.checks.blocked_matrix = rows.every(function(x){return x.blocked === x.wantBlocked});
    out.checks.keep_matrix = rows.every(function(x){return x.keep === x.wantKeep});
    out.detail.rows = rows;

    // 3) stats 有没有被调用
    const st = window.DFY && window.DFY.sendStats;
    out.detail.stats = st ? JSON.parse(JSON.stringify(st)) : null;
    out.checks.stats_wired = !!st && st.routes >= 9;
    out.checks.legacy_switch = !S.legacyOn();

    out.ok = Object.keys(out.checks).every(function(k){return out.checks[k]});
    out.msg = 'sync part ok';
  }catch(e){ out.err = String((e && e.stack) || e); }
  window.__sendA = JSON.stringify(out);
  return window.__sendA;
})()
"""


def _run_sendtest():
    import traceback as _tb25
    out = os.path.join(cache_dir, "_sendtest.json")

    def _run():
        time.sleep(0.8)
        res = {}
        try:
            res["sync"] = window.evaluate_js(_SENDTEST_JS)
            res["run"] = window.evaluate_js(_SENDTEST_RUN)
            for _ in range(20):
                time.sleep(0.5)
                done = window.evaluate_js("(window.__sendB&&window.__sendB.done)?'1':'0'")
                if str(done) == "1":
                    break
            res["async"] = window.evaluate_js("JSON.stringify(window.__sendB||null)")
        except Exception:
            res["error"] = _tb25.format_exc()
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


# ===== 后端 agent 事件验收（DFY_AGENTEVTEST=1）=====
# 同一串事件（delta/run/result×2/skip/deny/meta/done/error）分别喂老 __dfyOnAgent 与模块，
# 归一化 id/时间戳后逐字比 msgs 与会话气泡；再逐条验插入位置与状态字。
_AGENTEVTEST_JS = r"""
(() => {
  const out = {ok:false, err:'', checks:{}, detail:{}, stage:'start'};
  window.__agentevtest = out;

  const norm = (s) => String(s)
    .replace(/dfy_(call|skip|deny)_\d+_\d+/g, 'dfy_$1_#')
    .replace(/"ts":\d+/g, '"ts":#');
  const snap = () => norm(JSON.stringify(msgs));

  const INIT = () => ([
    {role:'user', content:'看下桌面', ts:1},
    {role:'assistant', content:'', ts:2, pending:true}
  ]);
  const EVENTS = [
    ['delta', {text:'你好'}],
    ['run',   {name:'read_file', args:{path:'C:\\Users'}}],
    ['result',{ok:true, content:'桌面上有 3 个文件'}],
    ['run',   {name:'list_dir', args:{path:'D:\\'}}],
    ['result',{ok:false, content:'目录不存在'}],
    ['skip',  {name:'list_dir'}],
    ['deny',  {name:'run_python', rule:'untrusted', why:'策略 ask 且不在 trusted 里'}],
    ['meta',  {prompt_eval_count:812, eval_count:96, prompt_cache_count:0, ms:1400}],
    ['done',  {stopped:'max_steps'}],
    ['error', {error:'boom'}]
  ];

  (async () => {
    const oldCur = _agCur, oldSeq = _agSeq, oldQ = _agQueue, oldMsgs = msgs;
    const oldCtx = ctxApplyUsage;
    try {
      const AE = window.__dfyAgentEvents;
      if (!AE) throw new Error('没有 __dfyAgentEvents');

      // ctxApplyUsage 换成记录器，避免污染真实 CTX
      const ctxCalls = [];
      ctxApplyUsage = function () { ctxCalls.push([].slice.call(arguments)) };

      // 1) 老路径
      msgs = INIT(); _agCur = {content:'', pending:true}; _agSeq = 0; _agQueue = [];
      window.__DFY_LEGACY_AGEV = true;
      for (const [k, d] of EVENTS) window.__dfyOnAgent(k, d);
      const oldSnap = snap();
      const oldAi = JSON.parse(JSON.stringify(_agCur));

      // 2) 新路径
      msgs = INIT(); _agCur = {content:'', pending:true}; _agSeq = 0; _agQueue = [];
      window.__DFY_LEGACY_AGEV = false;
      for (const [k, d] of EVENTS) window.__dfyOnAgent(k, d);
      const newSnap = snap();
      const newAi = JSON.parse(JSON.stringify(_agCur));

      out.checks.msgs_same = oldSnap === newSnap;
      out.checks.ai_same = JSON.stringify(oldAi) === JSON.stringify(newAi);
      if (!out.checks.msgs_same) { out.detail.oldMsgs = oldSnap.slice(0, 1600); out.detail.newMsgs = newSnap.slice(0, 1600) }
      if (!out.checks.ai_same) { out.detail.oldAi = oldAi; out.detail.newAi = newAi }

      // 3) 逐条明确期望（在新路径的结果上验形状）
      const rows = msgs;
      out.detail.roles = rows.map(r => r.role + (r.tool_name ? ':' + r.tool_name : '')).join(' > ');
      out.checks.tool_pair_order = rows[1].role === 'assistant' && !!rows[1].tool_calls
        && rows[1].tool_calls[0].function.name === 'read_file'
        && rows[2].role === 'tool' && rows[2].state === 'ok' && rows[2].content === '桌面上有 3 个文件';
      const errRow = rows.filter(r => r.role === 'tool' && r.state === 'err')[0];
      out.checks.result_err_state = !!errRow && errRow.content === '目录不存在';
      const skipRow = rows.filter(r => r.tool_call_id && r.tool_call_id.indexOf('dfy_skip_') === 0)[0];
      out.checks.skip_row = !!skipRow && skipRow.state === 'ok' && skipRow.content.indexOf('跳过没重复执行') > 0;
      const denyRow = rows.filter(r => r.tool_call_id && r.tool_call_id.indexOf('dfy_deny_') === 0)[0];
      out.checks.deny_row = !!denyRow && denyRow.state === 'deny' && denyRow.content.indexOf('tools_policy.json') > 0;
      // 拒绝理由要落在行上，卡片才说得清「按哪条判的」
      out.checks.deny_rule = !!denyRow && denyRow.rule === 'untrusted' && denyRow.why.indexOf('trusted') > 0;
      // 卡片上「只读 · 3 字」这种短标签，没 rule 时不能多出前缀
      const TB = window.__dfyToolBubble;
      const hR = TB ? TB({tool_name:'read_file', state:'ok', content:'abc', rule:'readonly'}) : '';
      const hN = TB ? TB({tool_name:'read_file', state:'ok', content:'abc'}) : '';
      out.checks.bubble_rule = /只读\s*·\s*3\s*字/.test(hR);
      out.checks.bubble_no_rule = /\d+\s*字/.test(hN) && hN.indexOf('只读') < 0;
      out.checks.bubble_deny_tag = TB ? /已拒绝/.test(TB({tool_name:'run_python', state:'deny', content:'', rule:'untrusted'})) : false;
      out.checks.meta_wired = JSON.stringify(ctxCalls[0]) === JSON.stringify([812, 96, 0, 1400])
        && _agCur.meta && _agCur.meta.ctx === 812 && _agCur.meta.out === 96 && _agCur.meta.ms === 1400;
      out.checks.done_maxsteps = _agCur.pending === false && _agCur.content.indexOf('步数上限') > 0
        && _agCur.content.indexOf('你好') === 0;
      out.checks.error_appended = _agCur.content.indexOf('⚠️ 错误：boom') > 0;

      // 4) done 带 answer 但正文为空 → 用 answer 补
      msgs = INIT(); _agCur = {content:'', pending:true}; _agSeq = 0; _agQueue = [];
      window.__dfyOnAgent('done', {answer:'来自后端的答案'});
      out.checks.done_answer_fill = _agCur.content === '来自后端的答案' && _agCur.pending === false;

      // 5) 没有当前气泡时事件丢弃，不炸
      _agCur = null;
      window.__dfyOnAgent('delta', {text:'x'});
      out.checks.no_cur_safe = true;

      out.checks.stats_wired = !!(window.DFY && window.DFY.agentEventStats
        && window.DFY.agentEventStats.runs >= 2 && window.DFY.agentEventStats.dones >= 2);
      out.stage = 'done';
    } catch (e) {
      out.err = String((e && e.stack) || e);
    } finally {
      try { ctxApplyUsage = oldCtx } catch (e) {}
      try { msgs = oldMsgs; _agCur = oldCur; _agSeq = oldSeq; _agQueue = oldQ } catch (e) {}
      try { window.__DFY_LEGACY_AGEV = false } catch (e) {}
      out.ok = Object.keys(out.checks).every(k => out.checks[k]) && !out.err;
      out.stage = 'done';
    }
  })();
})()
"""


def _run_agentevtest():
    import traceback as _tb16
    out = os.path.join(cache_dir, "_agentevtest.json")

    def _run():
        time.sleep(3.0)
        res = {}
        try:
            window.evaluate_js(_AGENTEVTEST_JS)
            for _i in range(12):
                time.sleep(1.0)
                try:
                    raw = window.evaluate_js("JSON.stringify(window.__agentevtest||{})")
                    res["result"] = raw
                    if raw and '"stage":"done"' in raw.replace(" ", ""):
                        break
                except Exception:
                    pass
        except Exception:
            res["error"] = _tb16.format_exc()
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


# ===== send() 收尾验收（DFY_FINISHTEST=1）=====
# 三块：擦时间标记（与老函数逐字比）、挂表情图（四种边界）、整段收尾（钩子调用顺序 + 长短回复分流）。
_FINISHTEST_JS = r"""
(() => {
  const out = {ok:false, err:'', checks:{}, detail:{}, stage:'start'};
  window.__finishtest = out;
  const eq = (a,b) => JSON.stringify(a) === JSON.stringify(b);

  (async () => {
    try {
      const F = window.__dfyFinish;
      if (!F) throw new Error('没有 __dfyFinish');

      // 1) 擦时间标记：8 个样本与老函数逐字比
      const samples = [
        '好的[今天 09:30]我看看',
        '[昨天]收到\n\n\n\n后面还有',
        '没有标记的一段话',
        '[刚刚 08:00][今天]两个标记',
        '[开心]',
        'line1  \nline2',
        '[2026-12-12 上午 9:05] 在的',
        '[不匹配'
      ];
      let stripSame = true; const stripDiff = [];
      for (const s of samples) {
        const a = F.stripTimeMarks(s), b = stripTimeMarks(s);
        if (a !== b) { stripSame = false; stripDiff.push({s, a, b}); }
      }
      out.checks.strip_same = stripSame;
      if (!stripSame) out.detail.stripDiff = stripDiff;

      // 2) 挂表情图
      const mkHooks = (resolver) => ({
        resolveSticker: resolver, pickSticker: () => Promise.resolve({ok:false}),
        moodJudge: () => {}, noteSpoke: () => {}, updateMood: () => {},
        reflect: () => {}, render: () => {}, save: () => {}, messages: () => []
      });
      const ai1 = {content:'笑死我了[开心]'};
      const ok1 = await F.applyStickerTag(ai1, mkHooks(() => Promise.resolve({ok:true, path:'C:\\st\\开心.png'})));
      out.checks.sticker_ok = ok1 === true && ai1.content === '笑死我了' && ai1.sticker === 'file:///C:/st/开心.png';

      const ai2 = {content:'现在是[今天 09:30]'};
      const ok2 = await F.applyStickerTag(ai2, mkHooks(() => Promise.resolve({ok:true, path:'x.png'})));
      out.checks.sticker_time_not_tag = ok2 === false && ai2.content === '现在是[今天 09:30]' && !ai2.sticker;

      const ai3 = {content:'结尾[难过]'};
      const ok3 = await F.applyStickerTag(ai3, mkHooks(() => Promise.resolve({ok:false})));
      out.checks.sticker_miss_keep = ok3 === false && ai3.content === '结尾[难过]' && !ai3.sticker;

      const ai4 = {content:'first [开心] then more [生气] tail'};
      const ok4 = await F.applyStickerTag(ai4, mkHooks(() => Promise.resolve({ok:true, path:'a\\b\\生气.png'})));
      out.checks.sticker_middle_last = ok4 === true && ai4.content === 'first [开心] then more  tail'
        && ai4.sticker === 'file:///a/b/生气.png';

      // 3) 整段收尾：钩子调用顺序
      const calls = [];
      let pickCount = 0;
      const mk = (ai) => ({
        resolveSticker: () => Promise.resolve({ok:false}),
        pickSticker: () => { pickCount++; calls.push('pick'); return Promise.resolve({ok:false}) },
        moodJudge: (c,r,k) => calls.push('mood:'+k+':'+r.length),
        noteSpoke: () => calls.push('spoke'),
        updateMood: () => calls.push('updateMood'),
        reflect: (conv) => { calls.push('reflect'); out.detail.reflect = conv },
        render: () => calls.push('render'),
        save: () => calls.push('save'),
        messages: () => [{role:'user',content:'一'},{role:'assistant',content:'二'},{role:'user',content:'三'}]
      });

      const ai5 = {content:'短回复[今天 10:00]'};
      await F.afterSend(ai5, '这轮的问题', 'qwen4-quality', mk(ai5));
      out.detail.calls = calls.join(',');
      out.checks.after_order = eq(calls, ['save','render','pick','mood:chat:3','spoke','updateMood','reflect']);
      out.checks.after_stripped = ai5.content === '短回复';
      out.checks.after_reflect_conv = out.detail.reflect === '我：一\n大肥鱼：二\n我：三';

      // 4) 长回复 / 错误回复不补图
      pickCount = 0; calls.length = 0;
      const longAi = {content:'长'.repeat(230)};
      await F.afterSend(longAi, 'q', 'm', mk(longAi));
      out.checks.long_no_pick = pickCount === 0;
      pickCount = 0; calls.length = 0;
      const errAi = {content:'⚠️ 错误：超时'};
      await F.afterSend(errAi, 'q', 'm', mk(errAi));
      out.checks.error_no_pick = pickCount === 0;

      // 5) 接线
      out.checks.stats_wired = !!(window.DFY && window.DFY.finishStats && window.DFY.finishStats.strips >= 10
        && window.DFY.finishStats.moods >= 3);
      out.stage = 'done';
    } catch (e) {
      out.err = String((e && e.stack) || e);
    } finally {
      out.ok = Object.keys(out.checks).every(k => out.checks[k]) && !out.err;
      out.stage = 'done';
    }
  })();
})()
"""


def _run_finishtest():
    import traceback as _tb15
    out = os.path.join(cache_dir, "_finishtest.json")

    def _run():
        time.sleep(3.0)
        res = {}
        try:
            window.evaluate_js(_FINISHTEST_JS)
            for _i in range(12):
                time.sleep(1.0)
                try:
                    raw = window.evaluate_js("JSON.stringify(window.__finishtest||{})")
                    res["result"] = raw
                    if raw and '"stage":"done"' in raw.replace(" ", ""):
                        break
                except Exception:
                    pass
        except Exception:
            res["error"] = _tb15.format_exc()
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


# ===== 请求体组装验收（DFY_REQUESTTEST=1）=====
# 六种组合：有没有工具、有没有图、系统提示词空不空、思考链开关/漏不漏、预算够不够。
# 模块结果与老逻辑复刻逐字对比（含被就地修改的 options）。
_REQUESTTEST_JS = r"""
(() => {
  const out = {ok:false, err:'', cases:[], checks:{}, stage:'start'};
  window.__requesttest = out;
  try{
    const R = window.__dfyRequest;
    if(!R || typeof R.buildBody !== 'function') throw new Error('没有 __dfyRequest.buildBody');

    const HIST = [
      {role:'user', content:'看看桌面', ts:1},
      {role:'assistant', content:'桌面上有 3 个文件。', ts:2},
    ];
    const TOOLS = [{type:'function', function:{name:'read_file', description:'读文件', parameters:{type:'object', properties:{path:{type:'string'}}}}}];

    // 老逻辑复刻（send() 里原来那段，逐字）
    const oldBuild = (i) => {
      const _opts = i.options;
      const _body = {model:i.model, messages:[...(i.sysInject?[{role:'system',content:i.sysInject}]:[]), ...i.hist],
        stream:true, keep_alive:i.keepAlive, options:_opts};
      const _ts = i.tools;
      if(_ts && _ts.length){
        _body.tools = _ts;
        const _sys0 = _body.messages[0];
        const _hint = '\n\n【你能动手】你手上有本机工具（读文件、列目录、联网搜索、跑 Python、截屏、打开路径）。'
          + '要目录清单、文件内容、实时信息或计算结果时，直接调工具去拿，别凭记忆猜、也别让用户自己去看。';
        if(_sys0 && _sys0.role==='system') _sys0.content += _hint;
        else _body.messages.unshift({role:'system', content:_hint.trim()});
      }
      if(i.imgs && i.imgs.length){
        const _lastM = _body.messages[_body.messages.length-1];
        if(_lastM && _lastM.role==='user') _lastM.images = i.imgs;
      }
      const _hasThink = i.thinkCapable;
      if(_hasThink) _body.think = (i.thinkOn || i.leaksNoThink);
      if(_hasThink && (!_opts.num_predict || _opts.num_predict < 3000)) _opts.num_predict = 3000;
      return JSON.stringify(_body);
    };

    const cases = [
      {name:'sys+tools',        sysInject:'你叫大肥鱼。',  tools:TOOLS, imgs:[],     thinkCapable:true,  thinkOn:false, leaksNoThink:false, num_predict:2048},
      {name:'sys_no_tools',     sysInject:'你叫大肥鱼。',  tools:null,  imgs:[],     thinkCapable:false, thinkOn:false, leaksNoThink:false, num_predict:undefined},
      {name:'no_sys+tools+img', sysInject:'',              tools:TOOLS, imgs:['AAA','BBB'], thinkCapable:true, thinkOn:true, leaksNoThink:false, num_predict:0},
      {name:'leaks',            sysInject:'你叫大肥鱼。',  tools:TOOLS, imgs:[],     thinkCapable:true,  thinkOn:false, leaksNoThink:true,  num_predict:1200},
      {name:'big_budget',       sysInject:'你叫大肥鱼。',  tools:TOOLS, imgs:[],     thinkCapable:true,  thinkOn:false, leaksNoThink:false, num_predict:5000},
      {name:'empty_hist',       sysInject:'你叫大肥鱼。',  tools:null,  imgs:[],     thinkCapable:false, thinkOn:false, leaksNoThink:false, num_predict:undefined, hist:[]},
    ];

    let all = true;
    for(const c of cases){
      const mkOpts = () => (c.num_predict === undefined ? {num_ctx:8192, temperature:0.85}
                                                       : {num_ctx:8192, temperature:0.85, num_predict:c.num_predict});
      const io = {model:'qwen4-quality', sysInject:c.sysInject, hist:c.hist||HIST, tools:c.tools,
                  imgs:c.imgs, options:mkOpts(), keepAlive:'60m',
                  thinkCapable:c.thinkCapable, thinkOn:c.thinkOn, leaksNoThink:c.leaksNoThink};
      const im = JSON.parse(JSON.stringify({...io, options:mkOpts()}));
      const r = R.buildBody(io);
      const a = JSON.stringify(r.body);
      const b = oldBuild(im);
      const optA = JSON.stringify(io.options), optB = JSON.stringify(im.options);
      const same = a === b && optA === optB;
      if(!same){ all = false; out.cases.push({name:c.name, same:false,
        a:a.slice(0,700)+' | opts='+optA, b:b.slice(0,700)+' | opts='+optB,
        notes:JSON.stringify(r.notes)}); }
      else out.cases.push({name:c.name, same:true, notes:JSON.stringify(r.notes)});
    }

    // 几个明确的期望值，防止"两边一起错"
    const r1 = R.buildBody({model:'m', sysInject:'S', hist:HIST, tools:TOOLS, imgs:[],
      options:{num_ctx:8192,temperature:0.85,num_predict:2048}, keepAlive:'60m',
      thinkCapable:true, thinkOn:false, leaksNoThink:false});
    const r2 = R.buildBody({model:'m', sysInject:'', hist:[], tools:TOOLS, imgs:[],
      options:{num_ctx:8192,temperature:0.85}, keepAlive:'60m',
      thinkCapable:false, thinkOn:false, leaksNoThink:false});

    out.checks = {
      all_equal: all,
      think_off_closed: r1.body.think === false,
      budget_boosted: r1.body.options.num_predict === 3000,
      hint_appended_to_sys: r1.body.messages[0].content.indexOf('【你能动手】') > 0,
      hint_unshifted_when_no_sys: r2.body.messages[0].role === 'system' && r2.body.messages[0].content.indexOf('【你能动手】') === 0,
      no_think_field_when_incapable: !('think' in r2.body),
      tool_hint_flag: r1.notes.toolHint === true && r2.notes.toolHint === true,
      stats_wired: !!(window.DFY && window.DFY.requestStats && window.DFY.requestStats.builds >= 8),
    };
    out.ok = Object.keys(out.checks).every(k=>out.checks[k]);
    out.stage = 'done';
  }catch(e){ out.err = String((e&&e.stack)||e); out.stage='done'; }
  window.__requesttest = out;
  return JSON.stringify(out);
})()
"""


def _run_requesttest():
    import traceback as _tb12
    out = os.path.join(cache_dir, "_requesttest.json")

    def _run():
        time.sleep(3.0)
        res = {}
        try:
            res["eval"] = window.evaluate_js(_REQUESTTEST_JS)
            for _i in range(10):
                time.sleep(1.0)
                try:
                    raw = window.evaluate_js("JSON.stringify(window.__requesttest||{})")
                    res["result"] = raw
                    if raw and '"stage":"done"' in raw.replace(" ", ""):
                        break
                except Exception:
                    pass
        except Exception:
            res["error"] = _tb12.format_exc()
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


# ===== 提示词组装验收：喂假 api，看拼出来的东西齐不齐（DFY_PROMPTTEST=1）=====
# 这一段不调模型、不碰网络，只验"该有的段都在、顺序对、回调被调过"。
_PROMPTTEST_JS = r"""
(async () => {
  const out = {ok:false, err:'', sections:[], chars:0, checks:{}, sample:''};
  try{
    const P = window.__dfyPrompt;
    if(!P || typeof P.build !== 'function') throw new Error('没有 __dfyPrompt.build');
    const calls = {deep:0, search:[]};
    const api = {
      get_time_brief: async()=> '2026年12月12日 星期六',
      get_env: async()=> '本机 IP 192.168.1.9，机器名 DESKTOP-TEST，Windows 11',
      env_sense: async()=> '【此刻的体感】显卡 62 度，风扇轻转。',
      read_mood: async()=> ({label:'有点困', mood:{fatigue:70, excitement:20, boredom:30, focus:40}}),
      list_dir: async()=> '目录：C:/Users/test/Desktop\n共2项：\na.txt (1KB)\nb.txt (2KB)',
      load_setting: async(k)=> ({ai_name:'小鱼', armor_off:'', persona_global:'温柔、话少、爱吐槽', persona_work:'专业、直接'})[k] || '',
      deep_think_context: async()=> ({ok:true, on:true, prompt:'【深度思考】先拆解再回答。', temperature:0.5, num_predict:2048, think:true}),
      load_memory: async()=> ({facts:['在做 BIM','在学 C#','养了只猫'], user:'薛先生', relationship:'老朋友'}),
      repo_search: async()=> ({ok:true, injected:'[1] 今天有个新闻…', query:'今天的新闻', detail:'命中 3 条'}),
      kb_search: async()=> '【知识库】相关条款…',
      mood_context: async()=> '刚才被夸了一句，有点飘。',
      soul_context: async()=> '【灵魂记忆】你上次答应早点睡。',
      sticker_hint: async()=> '1. 打哈欠\n2. 点赞',
    };
    const r = await P.build({
      api: api, text: '看看桌面有什么文件', ctxText: '看看桌面有什么文件',
      lang: 'zh-CN', displayMode: 'pro', model: 'qwen4-quality',
      msgs: [{role:'user', content:'在吗', ts:Date.now()}, {role:'assistant', content:'在'}],
      kbOn: true, searchEngine: 'duckduckgo', webSearchOn: true,
      hooks: {
        probeCaps: async()=> true,
        onDeepThink: (on)=>{ calls.deep++; },
        setSearch: (k,n)=>{ calls.search.push(k); },
        langPrompt: {'zh-CN':'请始终使用简体中文回答。'},
      },
    });
    out.sections = r.sections || [];
    out.chars = (r.sys||'').length;
    out.sample = (r.sys||'').slice(0, 400);
    const need = ['lang','time','timemark','env','sense','mood','dirscan','name','family','persona','persona_work',
                  'rules','deepthink','memory','web','webcap','kb','moodctx','soul','stickerhint'];
    const missing = need.filter(k=>out.sections.indexOf(k)<0);
    out.checks = {
      all_sections: missing.length === 0,
      order_ok: out.sections.indexOf('lang') === 0 && out.sections.indexOf('webcap') > out.sections.indexOf('web'),
      deep_hook: calls.deep === 1,
      search_hook: calls.search[0] === 'ok',
      temp: r.temperature === 0.5,
      max_predict: r.maxPredict === 2048,
      think: r.think === true,
      has_persona: (r.sys||'').indexOf('温柔、话少、爱吐槽') >= 0,
      has_memory: (r.sys||'').indexOf('在做 BIM') >= 0,
      has_webnote: (r.sys||'').indexOf('已联网') >= 0,
      has_tools_placeholder: (r.sys||'').indexOf('【联网能力说明】') > 0,
    };
    out.missing = missing;
    out.ok = Object.keys(out.checks).every(k=>out.checks[k]);
  }catch(e){ out.err = String((e && e.stack) || e); }
  window.__prompttest = out;
  return JSON.stringify({ok:out.ok, chars:out.chars, missing:out.missing, err:out.err});
})()
"""


def _run_prompttest():
    import traceback as _tb4
    out = os.path.join(cache_dir, "_prompttest.json")

    def _run():
        time.sleep(1.0)
        res = {}
        try:
            res["eval"] = window.evaluate_js(_PROMPTTEST_JS)
            time.sleep(0.5)
            try:
                res["result"] = window.evaluate_js("JSON.stringify(window.__prompttest||{})")
            except Exception:
                res["result_error"] = "取不到 __prompttest"
        except Exception:
            res["error"] = _tb4.format_exc()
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


_SENDTEST_RUN = r"""
(function(){
  window.__sendB = {done:false, err:'', a:null, b:null, busyBlock:null};
  const keep = msgs.slice();
  const one = function(text){
    return new Promise(function(res){
      document.getElementById('input').value = text;
      const n0 = msgs.length;
      Promise.resolve(send()).then(function(){
        const added = msgs.slice(n0);
        res({n:added.length,
             last:((added[added.length-1]||{}).content||'').slice(0,40),
             first:((added[0]||{}).content||''),
             busy:!!busy});
      }).catch(function(e){ res({n:-1, err:String(e)}); });
    });
  };
  (async function(){
    try{
      window.__DFY_LEGACY_SEND = false;
      window.__sendB.a = await one('现在几点');
      window.__DFY_LEGACY_SEND = true;
      window.__sendB.b = await one('现在几点');
      window.__DFY_LEGACY_SEND = false;
      busy = true;
      const n0 = msgs.length;
      await send();
      window.__sendB.busyBlock = {added: msgs.length - n0, busy: !!busy};
      busy = false;
    }catch(e){ window.__sendB.err = String((e && e.stack) || e); }
    msgs.length = 0; keep.forEach(function(m){ msgs.push(m); });
    try{ render(); }catch(e){}
    window.__sendB.done = true;
  })();
  return 'started';
})()
"""

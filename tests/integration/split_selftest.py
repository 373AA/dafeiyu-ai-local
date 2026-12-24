# -*- coding: utf-8 -*-
"""阶段 2a/2b 主程序瘦身自检：dfy_tool_impls 与非执行 API 五模块抽离后的名称/签名/行为与兼容导入。

跑法： G:\\dafeiyu_v2\\venv\\Scripts\\python.exe tests\\integration\\split_selftest.py
不启动主程序（主程序有单实例锁与 GUI），对 大肥鱼AI.py 只做 AST/文本检查。
"""
import ast
import inspect
import json
import os
import shutil
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SRC = os.environ.get("DFY_SRC") or REPO
TMP = tempfile.mkdtemp(prefix="split_st_")
os.environ["DFY_DATA_DIR"] = os.path.join(TMP, "data")
os.environ["DFY_CACHE_DIR"] = os.path.join(TMP, "cache")
os.makedirs(os.environ["DFY_CACHE_DIR"], exist_ok=True)
sys.path.insert(0, SRC)

checks = []


def ck(name, cond, detail=None):
    checks.append({"name": name, "ok": bool(cond)})
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else ("  << " + str(detail)[:320])))


FUNCS = [
    "_novel_note", "read_file", "read_image", "list_dir", "open_folder", "dshwork_open_file",
    "run_python", "_engine_reachable", "_proxy_enabled", "_dfy_search_hits", "web_search",
    "_purge_old_shots", "take_screenshot",
    "screen_size", "mouse_click", "type_text", "press_key", "read_clipboard", "write_clipboard",
]
CONSTS = ["_DEL_PAT", "_ENGINE_TIMEOUT", "_ENGINE_DOWN", "_ENGINE_DOWN_SEC"]
SIGS = {
    "_novel_note": "(total: int, path: str) -> str",
    "read_file": "(path)", "read_image": "(path)", "list_dir": "(path=None)",
    "open_folder": "(path=None)", "dshwork_open_file": "(path)",
    "run_python": "(code)", "web_search": "(query, engine='duckduckgo', _v2=True)",
    "take_screenshot": "()", "screen_size": "()", "mouse_click": "(x, y, button='left')",
    "type_text": "(text)", "press_key": "(keys)", "read_clipboard": "()",
    "write_clipboard": "(text)", "_engine_reachable": "(host, port=443, timeout=3.0)",
    "_proxy_enabled": "()", "_dfy_search_hits": "(query, n=6)",
    "_purge_old_shots": "(max_age=86400)",
}
EXPOSED = ["web_search", "read_file", "read_image", "run_python", "dshwork_open_file",
           "take_screenshot", "read_clipboard", "write_clipboard", "open_folder", "list_dir",
           "screen_size", "mouse_click", "type_text", "press_key"]

STAGE2B_GROUPS = {
    "dfy_settings_api": [
        "_MODEL_CAPS", "_proxy_alive", "_settings_file", "_avatar_file",
        "save_avatar", "save_setting", "load_setting",
        "sampling_get", "sampling_save", "set_ctx_size", "get_ctx_size",
        "cloud_config_get", "cloud_fetch_models", "cloud_probe_model", "cloud_config_save",
        "api_cfg_get", "api_cfg_save", "api_cfg_test", "cloud_test", "model_caps",
    ],
    "dfy_voice_api": [
        "VOICE_CALL_URL", "_voice_profile", "_legacy_engine", "tts_speak", "_voice_log",
        "voice_status", "voice_stop", "voice_warm",
        "voice_profile_list", "voice_profile_save", "voice_profile_delete", "voice_profile_activate",
        "_voice_call_health", "voice_call_status", "voice_call_ensure", "voice_call_open",
        "_tavern_voice_profile", "_tavern_tts",
    ],
    "dfy_update_api": [
        "_git", "_repo_dir", "_UPDATE_STATE", "_UPDATE_LOCK", "_UPDATE_TTL", "_AUTO_INTERVAL",
        "_update_source", "_ensure_update_remote", "_git_dirty_count", "_update_snapshot",
        "check_update", "update_status", "do_update", "auto_update_loop",
    ],
    "dfy_create_api": [
        "_create_guard", "create_info", "create_t2i", "create_list",
        "create_image", "create_thumbs", "create_open",
    ],
    "dfy_market_api": [
        "_MARKET_PRIMED", "_market_mod", "market_status", "market_categories",
        "market_search", "market_install",
        "_ENGINE_BOOT", "_engine_boot_mod", "engine_status", "engine_install",
        "_push_engine_event", "_auto_engine_bootstrap",
        "plugin_list", "plugin_set_enabled",
        "_PLUGIN_DIR", "_PLUGIN_ID_RE", "_PLUGIN_CONTRACT", "_plugin_dir",
        "_strip_code_fence", "plugin_forge_prompt", "plugin_forge_generate",
        "_forge_check", "plugin_forge_save",
    ],
    "dfy_library_api": [
        "assoc_status", "assoc_tick", "assoc_set", "open_kb", "_lib",
        "lib_info", "lib_search", "lib_read", "lib_open", "lib_add",
        "lib_index_status", "lib_reindex", "lib_debug_overview", "lib_graph_view", "lib_debug_search",
        "lib_import_dialog", "lib_add_many", "lib_delete", "lib_sources", "lib_sync_sources",
        "lib_confidence", "lib_whitelist_scan", "lib_whitelist_apply",
        "assoc_candidates_list", "assoc_feedback", "lib_search_text", "lib_read_text",
    ],
    "dfy_env_api": [
        "get_time", "get_time_brief", "get_env",
        "_last_cpu", "_cpu_percent", "_W32_LOCK", "_MEMSTATUSEX", "_LASTINPUTINFO", "_MS", "_LI",
        "_mem_percent", "_idle_seconds", "_active_window", "_gpu_cache", "_gpu_info", "env_sense",
    ],
    "dfy_memory_api": [
        "MEM_KINDS", "_MEM_KIND_RULES", "_MEM_CHITCHAT", "_MEM_JUNK", "_MEM_EVENT", "_MEM_CODE",
        "_MEM_PREF", "_MEM_DEIXIS", "_MEM_VAGUE", "_MEM_ACTION", "_MEM_ONESHOT", "_MEM_EXPLICIT",
        "_mem_kind_of", "_default_memory", "_mem_migrate", "load_memory", "_mem_norm_items",
        "save_memory", "memory_add", "memory_delete", "memory_update",
        "memory_supersede", "memory_unsupersede", "_mem_locked",
        "_mem_vec_cache", "memory_rank", "memory_search", "_sync_pet_memory", "remember_fact",
        "_olivia_memory_add", "_olivia_mood_extras", "_mem_explicit_pin", "_mem_key",
        "_mem_sim", "_mem_contained", "_mem_clean", "_mem_grounded", "_mem_pick_kind",
        "_mem_from_assistant", "_mem_pref_already_global", "reflect_memory",
        "_reflect_memory_locked", "_MEM_LOCK",
    ],
    "dfy_charcard_api": [
        "_charcard_mod", "_charcard_guard", "charcard_list", "charcard_import_dialog",
        "charcard_import_path", "charcard_get", "charcard_activate", "charcard_clear",
        "charcard_delete", "charcard_greeting", "charcard_active",
    ],
    "dfy_cron_api": [
        "_cron", "_cron_guard", "cron_list", "cron_add", "cron_update", "cron_remove",
        "cron_toggle", "cron_run", "_cron_default_model", "_cron_runner", "_boot_cron",
    ],
    "dfy_brain_api": [
        "_consol", "_playbook", "playbook_list", "playbook_add", "playbook_retire",
        "playbook_feedback", "consolidate_status", "consolidate_run", "consolidate_pending",
        "consolidate_set", "consolidate_reject", "consolidate_accept",
        "salience_status", "salience_set",
    ],
    "dfy_policy_api": [
        "tool_schemas", "tool_list", "tool_policy_get", "tool_policy_set", "tool_trusted_clear",
        "aggregate_tool_policy_state", "audit_tool", "audit_tail", "audit_stats", "audit_open",
        "policy_pre", "policy_after", "policy_status", "policy_proposals", "policy_scan",
        "policy_apply", "policy_reject", "policy_rollback", "policy_enable", "policy_open_report",
        "_policy_round_start",
    ],
    "dfy_dshwork_api": [
        "_dshui", "dsh_ui_open", "dsh_ui_close", "dsh_ui_stop",
        "_dss", "dsh_mode_info", "_dsw_guard", "dshwork_info", "dshwork_run", "dshwork_steer",
        "dshwork_task", "dshwork_poll", "dshwork_cancel", "dshwork_cancel_session", "dshwork_hist",
        "dshwork_open", "dshquestion_poll", "dshquestion_answer", "dshquestion_cancel",
        "dshwork_plugins", "dshwork_install_folder", "dshwork_install_file",
        "dshwork_uninstall", "dshwork_install_path",
    ],
    "dfy_skill_api": [
        "_skill_gw", "_SKILL_ROUND", "_SKILL_RUN_ACTIVE", "_SKILL_DEPTH", "_skill_active",
        "_OFFICE_EXT", "_office_skill_for", "_run_python_gated", "_skill_api", "_skill_run_api",
        "_skill_autoroute", "_skill_autoroute_answer", "_SKILL_RUN_ALLOW", "_SKILL_RUN_TIMEOUT",
        "_SKILL_EXEC_RULE", "_skill_log", "_skill_run_runner", "_skill_hint_for", "_with_skill_cards",
        "_PET_BRIDGE_BLOCK", "_with_pet_bridge", "_with_project_doc", "_with_stage4_context",
        "_rolecard_skill_handler", "_tavern_res_skill_handler", "_inject_skill_runner",
    ],
    "dfy_toolask_api": [
        "_AGENT_CANCEL", "_TOOL_ASKS", "_TOOL_ASKS_LOCK", "_TOOL_ASK_TIMEOUT", "_tool_ask_ready",
        "_tool_ask_push", "_deny_all_tool_asks", "_ask_user_tool", "tool_approve", "_tool_gate_ask",
        "_dsh_tool_ask", "agent_cancel",
    ],
    "dfy_agent_api": [
        "_AGENT_PUSH_STATS", "_agent_push", "_agent_budget", "_agent_impls", "_swarm_impls",
        "_petdd_api", "agent_run", "agent_send",
    ],
    "dfy_swarm_api": [
        "_SWARM_INT_KEYS", "_SWARM_NUM_KEYS", "_SWARM_BOOL_KEYS", "_swarm_available",
        "_swarm_default_model", "_swarm_opts_clean", "_swarm_chat_factory", "_swarm_event_push",
        "_swarm_ask_cb", "_swarm_brief", "swarm_run", "swarm_list", "swarm_status", "swarm_cancel",
        "swarm_pause", "swarm_resume", "swarm_cancel_sub", "swarm_steer", "swarm_retry", "swarm_open",
        "_swarm_tool_task", "_swarm_tool_ctl",
    ],
    "dfy_win_api": ["_win_hwnd", "_grab_window", "_llmdown_half_server"],
    "dfy_wiki": ["wiki_status", "wiki_build", "wiki_verify", "wiki_read_page", "wiki_conflicts", "watcher_loop"],
}

main_src = open(os.path.join(SRC, "大肥鱼AI.py"), encoding="utf-8").read()
main_tree = ast.parse(main_src)
main_defs = {n.name for n in main_tree.body if isinstance(n, ast.FunctionDef)}
main_classes = {n.name for n in main_tree.body if isinstance(n, ast.ClassDef)}

try:
    import dfy_tool_impls as T

    # ================= A. 模块与主程序兼容导入 =================
    ck("A1 dfy_tool_impls imported", os.path.isfile(os.path.join(SRC, "dfy_tool_impls.py")) and hasattr(T, "read_file"))
    ck("A2 all 19 funcs present in dfy_tool_impls",
       all(callable(getattr(T, n, None)) for n in FUNCS), [n for n in FUNCS if not callable(getattr(T, n, None))])
    ck("A3 all 4 consts present in dfy_tool_impls",
       all(hasattr(T, n) for n in CONSTS), [n for n in CONSTS if not hasattr(T, n)])

    imported = set()
    for n in main_tree.body:
        if isinstance(n, ast.ImportFrom) and n.module == "dfy_tool_impls":
            imported.update(a.name for a in n.names)
    ck("A4 main imports every moved symbol from dfy_tool_impls",
       set(FUNCS + CONSTS) <= imported, sorted(set(FUNCS + CONSTS) - imported))

    still = sorted((set(FUNCS + CONSTS) & main_defs) | (set(FUNCS + CONSTS) & main_classes))
    ck("A5 moved functions/consts are no longer defined in 大肥鱼AI.py", not still, still)

    # ================= B. 签名不变 =================
    bad_sig = {}
    for n, want in SIGS.items():
        try:
            got = str(inspect.signature(getattr(T, n)))
        except Exception as e:
            got = "<%s>" % e
        if got != want:
            bad_sig[n] = [got, want]
    ck("B1 all 19 signatures unchanged", not bad_sig, bad_sig)

    # ================= C. 主程序 expose / _agent_impls 引用不变 =================
    expose_pos = main_src.find("window.expose(")
    expose_chunk = main_src[expose_pos:expose_pos + 12000] if expose_pos >= 0 else ""
    miss_expose = [n for n in EXPOSED if n not in expose_chunk]
    ck("C1 moved exposed APIs still listed in window.expose", not miss_expose, miss_expose)

    agent_impls_src = ""
    agent_src = open(os.path.join(SRC, "dfy_agent_api.py"), encoding="utf-8").read()
    agent_tree = ast.parse(agent_src)
    for n in agent_tree.body:
        if isinstance(n, ast.FunctionDef) and n.name == "_agent_impls":
            agent_impls_src = ast.get_source_segment(agent_src, n) or ""
    for token in ("read_file", "list_dir", "web_search", "run_python", "open_folder", "SHOT_FOR_MODEL"):
        ck("C2 _agent_impls still wires " + token, token in agent_impls_src)

    for keep in ("shot_for_model", "_vl_describe", "attach_pick", "attach_probe", "attach_read"):
        ck("C3 host-dependent helper stays in main: " + keep, keep in main_defs)

    # ================= C4. 阶段 2b 非执行 API 五模块 =================
    stage2b_mods = {}
    for modname, names in STAGE2B_GROUPS.items():
        try:
            m = __import__(modname)
            stage2b_mods[modname] = m
            miss = [n for n in names if not hasattr(m, n)]
            ck("C4 %s exports all moved symbols" % modname, not miss, miss)
        except Exception as e:
            ck("C4 %s imports" % modname, False, repr(e))
    main_imported_2b = set()
    main_top_names = set()
    for n in main_tree.body:
        if isinstance(n, ast.ImportFrom) and n.module in STAGE2B_GROUPS:
            main_imported_2b.update(a.name for a in n.names)
        if isinstance(n, (ast.FunctionDef, ast.ClassDef)):
            main_top_names.add(n.name)
        elif isinstance(n, ast.Assign):
            for tg in n.targets:
                if isinstance(tg, ast.Name):
                    main_top_names.add(tg.id)
    all_2b = {nm for names in STAGE2B_GROUPS.values() for nm in names}
    miss_imp = sorted(all_2b - main_imported_2b)
    ck("C4 main compat-imports every stage2b symbol", not miss_imp, miss_imp)
    still_2b = sorted(all_2b & main_top_names)
    ck("C4 moved stage2b symbols no longer defined in 大肥鱼AI.py", not still_2b, still_2b)
    for token in ("_market_api._ui_push = _ui_push",
                  "_market_api._ollama_chat_once = _ollama_chat_once",
                  "_market_api.PLUGIN_MANIFEST = PLUGIN_MANIFEST",
                  "_library_api.KB_DIR = kb_dir",
                  "_library_api.WINDOW = window",
                  "_library_api.RECENT_USER_TEXT = _recent_user_text",
                  "_memory_api.MEMORY_FILE = memory_file",
                  "_charcard_api.WINDOW = window",
                  "_cron_api.BASE_DIR = base",
                  "_cron_api.AGENT_RUN = agent_run",
                  "_dshwork_api.WINDOW = window",
                  "_dshwork_api.SETTLE_HOOK = _maybe_reflect_work_job",
                  "_skill_mod.AGENT_RUN = agent_run",
                  "_toolask_api.UI_PUSH = _ui_push",
                  "_agent_api.UI_PUSH = _ui_push",
                  "_swarm_api.UI_PUSH = _ui_push",
                  "_toolask_api.WINDOW = window",
                  "_win_api.WINDOW = window",
                  "_agent_api.SHOT_FOR_MODEL = shot_for_model"):
        ck("C4 runtime hook present: " + token, token in main_src)
    miss_expose_2b = [n for n in ("cloud_config_get", "create_t2i", "voice_profile_list",
                                  "check_update", "market_install", "plugin_forge_generate",
                                  "lib_info", "assoc_status", "get_time", "env_sense",
                                  "memory_search", "memory_add", "charcard_list", "cron_list",
                                  "consolidate_pending", "playbook_list", "salience_status",
                                  "tool_schemas", "policy_status", "audit_tail",
                                  "dsh_ui_open", "dshwork_task", "dsh_mode_info",
                                  "agent_run", "agent_send", "tool_approve", "swarm_run", "swarm_status")
                      if n not in expose_chunk]
    ck("C4 stage2b APIs still listed in window.expose", not miss_expose_2b, miss_expose_2b)

    # ================= C5. 阶段 2c 收尾：旧工作台循环/旧前端泵已物理移除，统一 agent_send =================
    import dfy_agent as _DA
    ck("C5 dfy_agent.legacy_loop_enabled removed", not hasattr(_DA, "legacy_loop_enabled"))
    ck("C5 main legacy loop guard removed",
       "def _legacy_loop_enabled()" not in main_src and "def _wb_chat_stream(" not in main_src)
    ck("C5 agent_decide is thin stub", '"_legacy_removed": True' in main_src and "_parse_action" not in main_src)
    ck("C5 page no longer injects __DFY_LEGACY_LOOP", "__DFY_LEGACY_LOOP=%s" not in main_src)
    _legacy_js = open(os.path.join(SRC, "web", "public", "legacy-app.js"), encoding="utf-8").read()
    ck("C5 legacy-app _legacyLoopOn removed", "function _legacyLoopOn()" not in _legacy_js)
    ck("C5 _agentModeOn single path", "if(_legacyLoopOn())" not in _legacy_js
       and "agent_send);" in _legacy_js)
    ck("C5 old workbench screen loop removed", "await agentLoop(" not in _legacy_js
       and "agent_decide(task" not in _legacy_js)
    ck("C5 old frontend pump removed", "window.__dfyPump===" not in _legacy_js
       and "window.__dfyPump(" not in _legacy_js)
    _tools_ts = open(os.path.join(SRC, "web", "src", "modules", "tools.ts"), encoding="utf-8").read()
    ck("C5 tools.ts stops exposing __dfyPump", "w.__dfyPump" not in _tools_ts
       and "export async function pump(" not in _tools_ts)
    ck("C5 agent_send remains unified stream entry",
       "agent_send(_agArgs.messages" in _legacy_js and "_dfy_agent.run_stream(" in agent_src)

    # ================= G1. 主程序行数红线（AGENTS.md / README 约定） =================
    main_lines = len(main_src.splitlines())
    ck("G1 大肥鱼AI.py < 3000 lines", main_lines < 3000, main_lines)
    ck("G1 主程序红线文档存在（AGENTS.md）", os.path.isfile(os.path.join(SRC, "AGENTS.md")))

    # ================= D. 行为回归（照原样） =================
    ck("D1 cache_dir points to temp DFY_CACHE_DIR",
       os.path.abspath(T.cache_dir) == os.path.abspath(os.environ["DFY_CACHE_DIR"]), T.cache_dir)

    note0 = T._novel_note(8000, "a.txt")
    note1 = T._novel_note(9001, "a.txt")
    ck("D2 _novel_note threshold/content unchanged",
       note0 == "" and "共 9001 字" in note1 and "a.txt" in note1 and "前 8000 字" in note1, (note0, note1))

    txt = os.path.join(TMP, "a.txt")
    open(txt, "w", encoding="utf-8").write("hello-大肥鱼")
    r1 = T.read_file(txt)
    long_txt = os.path.join(TMP, "long.txt")
    open(long_txt, "w", encoding="utf-8").write("x" * 9000)
    r2 = T.read_file(long_txt)
    r3 = T.read_file(os.path.join(TMP, "x.bin"))
    ck("D3 read_file txt/long/unsupported paths unchanged",
       r1 == {"name": "a.txt", "text": "hello-大肥鱼"}
       and "共 9000 字" in r2["text"] and r2["text"].endswith("x" * 8000)
       and r3["text"] == "[不支持 .bin]", (r1, len(r2.get("text", "")), r3))

    img_bad = T.read_image(os.path.join(TMP, "a.txt"))
    ck("D4 read_image rejects non-image", img_bad.get("ok") is False and "不是图片" in img_bad.get("error", ""), img_bad)

    sub = os.path.join(TMP, "dir1")
    os.makedirs(sub, exist_ok=True)
    open(os.path.join(sub, "f.txt"), "w", encoding="utf-8").write("1")
    os.makedirs(os.path.join(sub, "sub2"), exist_ok=True)
    ld = T.list_dir(sub)
    ck("D5 list_dir lists folders & files", "共2项" in ld and "[文件夹] sub2" in ld and "f.txt (1B)" in ld, ld)

    miss = T.dshwork_open_file(os.path.join(TMP, "nope.txt"))
    ck("D6 dshwork_open_file missing file error unchanged",
       miss.get("ok") is False and "文件不存在" in miss.get("error", ""), miss)
    ck("D7 dshwork_open_file empty error unchanged", T.dshwork_open_file("") == {"ok": False, "error": "路径为空"})

    ck("D8 run_python executes code", T.run_python("print(6*7)") == "42\n", T.run_python("print(6*7)"))
    blocked = T.run_python("import os; os.remove('zzz')")
    ck("D9 run_python delete guard unchanged", blocked.startswith("[已拦截]") and "回收站" in blocked, blocked)
    ck("D10 _DEL_PAT matches delete patterns",
       bool(T._DEL_PAT.search("os.remove('x')")) and bool(T._DEL_PAT.search("p.unlink()"))
       and not T._DEL_PAT.search("print(1)"))

    # 过旧截图清理（只在临时 cache 里操作）
    oldp = os.path.join(T.cache_dir, "screenshot_old.png")
    newp = os.path.join(T.cache_dir, "screenshot_new.png")
    open(oldp, "wb").write(b"x")
    open(newp, "wb").write(b"x")
    old_ts = time.time() - 7200
    os.utime(oldp, (old_ts, old_ts))
    T._purge_old_shots(max_age=3600)
    ck("D11 _purge_old_shots deletes old cache screenshot but keeps fresh",
       (not os.path.exists(oldp)) and os.path.exists(newp))

    # web_search v2 开关：注入假命中，验证 wiring 不联网
    saved_hits = T._dfy_search_hits
    saved_env = os.environ.get("DFY_SEARCH_V2")
    try:
        T._dfy_search_hits = lambda q, n=6: [{"title": "T", "body": "B", "url": "u", "score": 1}]
        os.environ["DFY_SEARCH_V2"] = "1"
        ws1 = T.web_search("q")
        os.environ["DFY_SEARCH_V2"] = "0"
        T._dfy_search_hits = lambda q, n=6: (_ for _ in ()).throw(AssertionError("must not call v2 when off"))
        # 关闭 v2 后走老链路；这里不联网，仅确认会进 parse_engine 并安全返回（monkeypatch _fetch 不可达）
        # 为避免网络，用 engine='none' + _ENGINE_DOWN 冷却所有引擎
        saved_down = dict(T._ENGINE_DOWN)
        try:
            now = time.time()
            for eng in ("so360", "none", "bingrss", "duckduckgo", "bing", "baidu"):
                T._ENGINE_DOWN[eng] = now + 999
            ws2 = T.web_search("q", engine="none")
        finally:
            T._ENGINE_DOWN.clear(); T._ENGINE_DOWN.update(saved_down)
        ck("D12 web_search v2 switch & injected hits unchanged",
           ws1 == [{"title": "T", "body": "B", "url": "u", "score": 1}] and ws2 == [], (ws1, ws2))
    finally:
        T._dfy_search_hits = saved_hits
        if saved_env is None:
            os.environ.pop("DFY_SEARCH_V2", None)
        else:
            os.environ["DFY_SEARCH_V2"] = saved_env

    ss = T.screen_size()
    ck("D13 screen_size returns w/h dict", isinstance(ss, dict) and set(ss) == {"w", "h"}, ss)

    # ================= E. 主程序没有残留未定义引用（仅检查关键全局） =================
    for token in ("cache_dir = _paths.ensure(_paths.cache_dir())", "base = os.path.dirname(os.path.abspath(__file__))"):
        ck("E1 dfy_tool_impls defines " + token.split(" =")[0], token in open(os.path.join(SRC, "dfy_tool_impls.py"), encoding="utf-8").read())

except Exception as e:
    import traceback
    traceback.print_exc()
    ck("FATAL selftest crashed", False, "%s: %s" % (type(e).__name__, e))
finally:
    try:
        shutil.rmtree(TMP, ignore_errors=True)
    except Exception:
        pass

total = len(checks)
passed = sum(1 for c in checks if c["ok"])
failed = [c["name"] for c in checks if not c["ok"]]
print("TOTAL %d PASS %d FAIL %d" % (total, passed, total - passed))
print("JSON " + json.dumps({"total": total, "pass": passed, "fail": failed}, ensure_ascii=False))
sys.exit(0 if not failed else 1)
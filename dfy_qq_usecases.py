# -*- coding: utf-8 -*-
"""QQ 相关的前端接口（C 包第一刀：从 大肥鱼AI.py 逐个搬出）

这些函数只服务 QQ：桥接生命周期、客户端启动、语音、伴侣、DSH、市场、空间（说说）、
自启标记。它们和聊天/记忆/渲染没有耦合，留在主文件里只是让"改 QQ"和"改对话"互相干扰。

**函数体原样搬运，一个字没改。** 它们原本直接读写主文件的全局名，为了让搬运不动逻辑，
模块级放同名占位，启动时由主程序调 bind() 换成真实现：

    load_setting / save_setting  —— 设置读写（主文件）
    log_api_err                  —— 前端接口报错记录（主文件）

`_QQ`（qq_bridge.Bridge 实例）由本模块自己维护；`_qq_init()` 用的 logging 也在这边。

不在本模块的东西：`_qq_boot()`（启动期拉起机器人，属于主程序启动流程）、
引擎引导与界面推送（它们只是碰巧夹在原来那段代码里，已经在主文件原位）。
"""
import json
import logging
import os
import time

# ---------------------------------------------------------------- 注入点
load_setting = None
save_setting = None
log_api_err = None
_QQ = None
_QQ_PUSH = {"fn": None}          # push_event 延迟绑定（主程序 window 就绪后写入）


def bind(load_setting=None, save_setting=None, log_api_err=None, **kw):
    """把主程序的实现接进来，只在启动时调一次。"""
    g = globals()
    for k, v in (("load_setting", load_setting), ("save_setting", save_setting),
                 ("log_api_err", log_api_err)):
        if v is not None:
            g[k] = v
    for k, v in kw.items():
        if k in g and v is not None:
            g[k] = v
    return sorted(k for k in ("load_setting", "save_setting", "log_api_err")
                  if g[k] is not None)


_QZ_KEYS = ("总开关", "自动发", "试运行", "自动配图", "间隔分钟", "每日上限",
            "查看权限", "安静起", "安静止", "风格")


def _qq_event(evt, data):
    fn = _QQ_PUSH.get("fn")
    if fn:
        fn(evt, data)


def _qq_init():
    """创建内嵌桥接对象（只建对象，不起服务）。"""
    global _QQ
    if _QQ is not None:
        return _QQ
    try:
        import qq_bridge
        _QQ = qq_bridge.Bridge(load_setting, save_setting, _qq_event,
                               log_fn=(lambda m, lv="INFO": logging.info("QQ | " + str(m))))
    except Exception as e:
        logging.warning("QQ 桥接模块加载失败：%s", e)
    return _QQ


def qq_status():
    """QQ 桥接状态（给主界面 🐧 面板轮询）。"""
    b = _qq_init()
    if not b:
        return {"ok": True, "online": False, "error": "桥接模块不可用",
                "onebot_api": False, "recent": [], "sticker_count": 0}
    st = b.status()
    st["script_exists"] = True
    return st


def qq_start(mode="onebot"):
    """启动内嵌 QQ 桥接服务。"""
    b = _qq_init()
    if not b:
        return {"ok": False, "error": "桥接模块不可用"}
    return b.start()


def qq_stop():
    """停止内嵌 QQ 桥接服务。"""
    b = _qq_init()
    if not b:
        return {"ok": True, "note": "桥接模块不可用"}
    return b.stop()


def qq_send(target, text, kind="private", sticker=""):
    """手动发一条消息/表情包（🐧 面板用）。"""
    b = _qq_init()
    if not b:
        return {"ok": False, "error": "桥接模块不可用"}
    return b.send(target, text, kind, sticker)


def qq_reload():
    """重新加载人格/记忆/表情包（改了设置后用）。"""
    b = _qq_init()
    return b.refresh() if b else {"ok": False, "error": "桥接模块不可用"}


def qq_paths():
    """检查 QQ / NapCat 文件是否齐，顺便回传当前配置。"""
    try:
        import qq_launcher
        c = _ql_cfg()
        r = qq_launcher.check_files(c)
        r["cfg"] = {k: c[k] for k in ("qq_exe", "napcat_dir", "qq_bot", "api_port", "bridge_port")}
        r["qq_running"] = qq_launcher.qq_running()
        return r
    except Exception as e:
        return {"ok": False, "error": str(e), "missing": []}


def qq_launch(force_all=False):
    """一键启动 QQ：后台跑完整条链，界面轮询 qq_launch_state 看进度。

    force_all=True 才关掉机器上所有 QQ（含用户自己的）；默认只重启机器人实例。
    """
    try:
        import qq_launcher

        def _ready():
            b = _qq_init()
            if not b:
                return {"ok": False, "error": "桥接模块不可用"}
            return b.start() if not b.running else {"ok": True, "already": True}

        flag = force_all in (True, 1, "1", "true", "True")
        return qq_launcher.launch(_ql_cfg(), on_ready=_ready, kill_all=bool(flag))
    except Exception as e:
        return {"ok": False, "error": str(e)}


def qq_launch_state():
    """启动进度 + 端口/登录实时状态（带机器人号校验）。"""
    try:
        import qq_launcher
        want = str(load_setting("qq_bot") or "1834347962")
        return qq_launcher.state(bot_uin=want)
    except Exception as e:
        return {"ok": False, "error": str(e), "running": False}


def qq_login_shot():
    """把**机器人实例**的 QQ 窗口（含二维码）截给界面看。"""
    try:
        import qq_launcher
        return qq_launcher.login_shot()
    except Exception as e:
        return {"ok": False, "error": str(e)}


def qq_scan_view(reveal=False):
    """插件页「扫码登录」用：要不要扫码、二维码长什么样，一次拿全。

    和 qq_launch_state 的区别：这里只读、不改启动流程，可以每 2~3 秒刷一次。
    reveal=True 会把藏在后台/托盘的机器人 QQ 登录窗拽到前台再截（只在进页面时给一次）。
    """
    try:
        import qq_launcher
        want = str(load_setting("qq_bot") or "1834347962")
        st = qq_launcher.state(bot_uin=want) or {}
        view = {
            "ok": True,
            "logged_in": bool(st.get("logged_in")),
            "onebot": bool(st.get("onebot_up")),
            "qq_running": bool(st.get("qq_running")),
            "bot_alive": bool(st.get("bot_alive")),
            "running": bool(st.get("running")),
            "step": st.get("step") or "",
            "qq": st.get("uin") or "",
            "nick": st.get("nick") or "",
            "qr": None,
            "need_start": False,
            "note": "",
        }
        if view["logged_in"]:
            view["note"] = "已登录 %s %s" % (view["nick"], view["qq"])
            return view
        if view["running"]:
            view["note"] = st.get("msg") or "正在拉起机器人 QQ…"
        # NapCat 走控制台扫码：QQ 客户端是无窗口进程组，截图永远截不到码，
        # 真正的二维码落在 <napcat_dir>\cache\qrcode.png，直接读文件最快也最准。
        nq = qq_launcher.napcat_qr()
        if nq.get("ok"):
            view["qr"] = nq.get("data")
            view["qr_src"] = "napcat"
            view["qr_time"] = nq.get("mtime") or ""
            url = qq_launcher.napcat_qr_url()
            if url:
                view["qr_url"] = url
            view["note"] = "二维码由 NapCat 生成（%s 刷新），手机 QQ 扫码即可" % (nq.get("mtime") or "刚刚")
            return view
        if nq.get("stale") or nq.get("error"):
            view["note"] = nq.get("error") or view["note"]
        shot = qq_launcher.login_shot(reveal=bool(reveal))
        if shot.get("ok"):
            view["qr"] = shot.get("data")
            view["note"] = "机器人 QQ 正在等扫码"
        else:
            view["need_start"] = bool(shot.get("no_bot") or shot.get("no_window"))
            view["note"] = shot.get("error") or "机器人 QQ 窗口还没出来"
        return view
    except Exception as e:
        return {"ok": False, "error": str(e), "logged_in": False, "qr": None}


def qq_bring():
    """把机器人 QQ 窗口提到最前面。"""
    try:
        import qq_launcher
        return qq_launcher.activate_window()
    except Exception as e:
        return {"ok": False, "error": str(e)}


def qq_voice_say(text="", target="", kind="private"):
    """把一段文字念成语音条发到 QQ（界面上「试听」用）。"""
    try:
        b = _qq_init()
        if not b:
            return {"ok": False, "error": "桥接模块不可用"}
        if not getattr(b, "running", False):
            return {"ok": False, "error": "QQ 桥接没启动，先「启动 QQ 并登录」"}
        return b.voice_say(text, target, kind)
    except Exception as e:
        return {"ok": False, "error": str(e)}


def qq_voice_list():
    """可选音色清单（给设置页下拉用）。"""
    try:
        import qqbot as _qb
        return {"ok": True, "voices": _qb.Voice.VOICES}
    except Exception as e:
        return {"ok": False, "error": str(e), "voices": []}


def qq_buddy_status():
    try:
        import dfy_buddy
        return dfy_buddy.status()
    except Exception as e:
        return {"ok": False, "error": str(e)}


def qq_buddy_launch():
    try:
        import dfy_buddy
        return dfy_buddy.launch()
    except Exception as e:
        return {"ok": False, "error": str(e)}


def qq_buddy_tools():
    try:
        import dfy_buddy
        return {"ok": True, "tools": dfy_buddy.tools()}
    except Exception as e:
        return {"ok": False, "error": str(e), "tools": []}


def qq_dsh_status():
    try:
        import dfy_dsh
        return dfy_dsh.status()
    except Exception as e:
        return {"ok": False, "online": False, "error": str(e)}


def qq_dsh_start():
    try:
        import dfy_dsh
        return dfy_dsh.start()
    except Exception as e:
        return {"ok": False, "error": str(e)}


def qq_dsh_restart():
    try:
        import dfy_dsh
        return dfy_dsh.restart_host()
    except Exception as e:
        return {"ok": False, "error": str(e)}


def qq_dsh_search(q=""):
    try:
        import dfy_dsh
        return {"ok": True, "items": dfy_dsh.market_search(q)}
    except Exception as e:
        return {"ok": False, "error": str(e), "items": []}


def qq_dsh_install(name=""):
    """装插件：落点与 DSH 一致（profile/node_modules + package.json）。"""
    try:
        import dfy_dsh
        return dfy_dsh.market_install(name)
    except Exception as e:
        return {"ok": False, "error": str(e)}


def qq_dsh_toggle(name="", enabled=True):
    try:
        name = str(name or "").strip()
        # 市场装的插件现在落在 DSH 工作区（dfyheadless），开关要改那边的 bundles，
        # 不能写进 dsh_host 名单（那套宿主在本机根本没启动）。
        try:
            import dfy_dshwork as _dsw
            rows = (_dsw.plugins().get("rows") or [])
            if any((r.get("name") or "") == name for r in rows):
                if enabled:
                    if name not in _dsw._bundles(_dsw._read_pkg()):
                        _dsw._write_pkg_patch_bundle(name, True)
                    return {"ok": True, "note": "这个插件已在 DSH 工作区启用，跑任务时自动加载"}
                # 关掉只是从挂载列表摘下来，包还留着，开回来即用（不删目录）
                _dsw._write_pkg_patch_bundle(name, False)
                return {"ok": True, "note": "已从 DSH 工作区挂载列表移除（包还在）"}
        except Exception as _e:
            _log_api_err(lambda: None, _e)
        import dfy_dsh
        return dfy_dsh.toggle_plugin(name, bool(enabled))
    except Exception as e:
        return {"ok": False, "error": str(e)}


def qq_dsh_context():
    try:
        import dfy_dsh
        return {"ok": True, "parts": dfy_dsh.context_parts(force=True),
                "text": dfy_dsh.context_text(True)[:8000]}
    except Exception as e:
        return {"ok": False, "error": str(e), "parts": [], "text": ""}


def qq_market_open():
    try:
        import dfy_market
        return dfy_market.open_window()
    except Exception as e:
        return {"ok": False, "error": str(e)}


def qq_market_status():
    out = {"ok": True, "pid": 0}
    try:
        import dfy_market
        out["pid"] = dfy_market.window_pid()
        out.update(dfy_market.status())
    except Exception as e:
        out["error"] = str(e)
    return out


def qq_zone_status():
    """空间面板状态：登录态、今日计数、下次自动时间、历史。"""
    try:
        import dfy_qzone as qq_zone
        return qq_zone.status()
    except Exception as e:
        return {"ok": False, "error": str(e), "history": []}


def qq_zone_cfg():
    """读空间配置（前端用中文键名）。顺带把权威键清单带回去，前端好自检。"""
    try:
        import dfy_qzone as qq_zone
        return {"ok": True, "cfg": qq_zone._cfg(), "keys": list(qq_zone.CFG_KEYS)}
    except Exception as e:
        return {"ok": False, "error": str(e), "cfg": {}, "keys": []}


def qq_zone_set_cfg(cfg=None):
    """写空间配置。前端传的是中文键名字典。"""
    try:
        cfg = cfg or {}
        keys = _qz_keys()
        saved, skipped = [], []
        for k, v in cfg.items():
            if k not in keys:
                skipped.append(str(k))
                continue
            if isinstance(v, bool):
                v = "1" if v else "0"
            if save_setting("qzone_" + k, v) == "ok":
                saved.append(str(k))
            else:
                skipped.append(str(k))
        # 配置改了就重启定时器判断（线程里每轮都会重读，无需重启）
        try:
            import dfy_qzone as qq_zone
            qq_zone.start_scheduler()
        except Exception:
            pass
        return {"ok": True, "saved": saved, "skipped": skipped}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def qq_zone_preview(hint=""):
    """让模型写一条说说（不发布）。"""
    try:
        import dfy_qzone as qq_zone
        r = qq_zone.ai_write(hint or "", want_image=True)
        if r.get("ok"):
            return {"ok": True, "text": r.get("text", ""), "image": r.get("image", ""),
                    "image_path": r.get("image_path", "")}
        return r
    except Exception as e:
        return {"ok": False, "error": str(e)}


def qq_zone_publish(text="", pick_name="", auto_img=False):
    """发一条说说。pick_name：指定表情名；auto_img：按文案自动挑图。"""
    try:
        import dfy_qzone as qq_zone
        text = (text or "").strip()
        if not text:
            return {"ok": False, "error": "内容为空"}
        name, path = "", ""
        if pick_name:
            name, path = qq_zone.pick_sticker(pick_name)
            if not path:
                return {"ok": False, "error": "没找到表情「%s」" % pick_name}
        elif auto_img:
            name, path = qq_zone.pick_sticker(text)
        imgs = [path] if path else []
        r = qq_zone.publish(text, ugc_right=qq_zone._cfg()["查看权限"], images=imgs)
        qq_zone.bump_today()
        qq_zone._add_hist({
            "time": time.strftime("%m-%d %H:%M"), "mode": "manual",
            "ok": bool(r.get("ok")), "text": text,
            "images": imgs if r.get("images") else [],
            "err": "" if r.get("ok") else r.get("error", ""),
            "tid": r.get("tid", ""),
        })
        if r.get("ok"):
            out = {"ok": True, "tid": r.get("tid", ""),
                   "sticker": name if r.get("images") else ""}
            if r.get("warn"):
                out["warn"] = r["warn"]
            return out
        return r
    except Exception as e:
        return {"ok": False, "error": str(e)}


def qq_zone_delete(tid=""):
    """删一条说说。"""
    try:
        import dfy_qzone as qq_zone
        r = qq_zone.delete(tid)
        if r.get("ok"):
            h = [x for x in qq_zone._hist() if str(x.get("tid")) != str(tid)]
            try:
                json.dump(h, open(qq_zone.HIST_PATH, "w", encoding="utf-8"),
                          ensure_ascii=False)
            except Exception:
                pass
        return r
    except Exception as e:
        return {"ok": False, "error": str(e)}


def qq_fix_report():
    """自检并修复 NapCat 的上报配置（带 BOM 会导致整份配置读不到）。"""
    try:
        import qq_launcher

        def _g(k):
            try:
                return load_setting(k)
            except Exception:
                return None

        r = qq_launcher.ensure_report(qq_launcher.cfg_from(_g))
        if r.get("ok"):
            r["hint"] = ("已修正：%s。需要重启 QQ 才会生效，点「重启 QQ 并登录」。" % r.get("action")
                         if r.get("changed") else "上报配置本来就是对的，不用改。")
        return r
    except Exception as e:
        return {"ok": False, "error": str(e)}


def qq_kill(mode="bot"):
    """关 QQ：mode='bot' 只关机器人实例；mode='all' 全关（需用户在界面确认）。"""
    try:
        import qq_launcher
        if str(mode) == "all":
            return qq_launcher.stop_all()
        return qq_launcher.stop_bot()
    except Exception as e:
        return {"ok": False, "error": str(e)}


def qq_cfg_save(payload):
    """保存 QQ 相关配置（QQ 号 / QQ.exe / NapCat 目录 / 端口）。"""
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except Exception:
            payload = {}
    ok_keys = ("qq_bot", "qq_exe", "qq_napcat_dir", "qq_api_port")
    saved = {}
    try:
        for k, v in (payload or {}).items():
            if k in ok_keys:
                save_setting(k, str(v))
                saved[k] = str(v)
        return {"ok": True, "saved": saved}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def qq_set_autostart(on):
    """写/删 QQ 自启标记文件，供 start.ps1 在下次启动大肥鱼时拉起 QQ 客户端。"""
    # QQ 客户端目录由用户决定装哪儿（DFY_QQ_DIR 可覆盖），这里只留默认
    flag = os.path.join(os.environ.get("DFY_QQ_DIR") or r"D:\大肥鱼QQ",
                        "auto_start.flag")
    try:
        if on:
            with open(flag, "w", encoding="utf-8") as f:
                f.write("1")
        elif os.path.exists(flag):
            os.remove(flag)
        save_setting("qq_autostart", "1" if on else "0")
        return {"ok": True, "on": bool(on)}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def _ql_cfg():
    """把设置里的 QQ 路径/端口拼成启动器要的配置。"""
    import qq_launcher
    return qq_launcher.cfg_from(load_setting)


def _qz_keys():
    try:
        import dfy_qzone
        return tuple(dfy_qzone.CFG_KEYS)
    except Exception:
        return _QZ_KEYS

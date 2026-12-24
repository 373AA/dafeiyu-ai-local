# -*- coding: utf-8 -*-
"""阶段 2b（续）：DSH 原生界面与工作区（dfysdk）API 包装。

从 大肥鱼AI.py 原样搬出：dsh_ui_*、dsh_mode_info、dshquestion_*、dshwork_*。
依赖 dfy_dshui / dfy_dshsdk / dfy_memory_api；WINDOW 与结算回调 SETTLE_HOOK 由主程序注入。
"""
import os
import sys
import threading

from dfy_memory_api import reflect_memory

WINDOW = None
SETTLE_HOOK = None


# ===== DSH 原生界面（插件市场 / 插件管理直接用 DSH 自己的前端）=====
# 按需启动、关闭即释放，避免多挂一个常驻 node 进程拖慢整机。
try:
    import dfy_dshui as _dshui
except Exception as _e:
    _dshui = None
    try:
        sys.stderr.write("[dshui] import failed: %r\n" % (_e,))
    except Exception:
        pass


def dsh_ui_open():
    """打开 DSH 原生界面：返回 {ok, url}，url 自带一次性 token。"""
    if _dshui is None:
        return {"ok": False, "error": "dfy_dshui 模块没加载"}
    return _dshui.open_ui()


def dsh_ui_close():
    """断开 DSH 界面（不杀进程）：DSH 常驻，升级/重启不跟着大肥鱼走。"""
    if _dshui is None:
        return {"ok": False}
    return _dshui.close_ui()


def dsh_ui_stop():
    """真停 DSH 服务（只认自己那份 bin.js / dfyweb）。"""
    if _dshui is None:
        return {"ok": False}
    return _dshui.stop_server()


# ===== DSH 工作区（统一走常驻内核 dfysdk，0.3.0）=====
# v2 已撤掉一次性内核 dfyheadless/dfy_dshwork 兜底：所有 dshwork_* 接口只走常驻
# JSON-RPC 内核 dfysdk（agent-loop 原生 steer/interrupt、0.3.0 的问答/交付/命令都在这里）。
try:
    import dfy_dshsdk as _dss
    _dss._ON_SETTLE = lambda job: SETTLE_HOOK(job) if SETTLE_HOOK is not None else None
except Exception as _e:
    _dss = None
    try:
        sys.stderr.write("[dshsdk] import failed: %r\n" % (_e,))
    except Exception:
        pass


def dsh_mode_info():
    ok = _dss is not None
    return {"ok": True, "mode": ("sdk" if ok else ""), "resumable": ok,
            "steer": ok,
            "reason": ("" if ok else "dfy_dshsdk（常驻内核）模块没加载")}


def _dsw_guard():
    if _dss is None:
        return {"ok": False, "error": "dfy_dshsdk（常驻内核）模块没加载"}
    return None


def dshwork_info():
    g = _dsw_guard()
    if g:
        return g
    return _dss.info()


def dshwork_effort_get():
    """工作区本地档当前的推理强度（off/low/high/xhigh，默认 high）。"""
    g = _dsw_guard()
    if g:
        return g
    return _dss.effort_info()


def dshwork_effort_set(level=""):
    """切换工作区本地档推理强度；已在跑的会话下一次提交时按指纹自动重建内核。"""
    g = _dsw_guard()
    if g:
        return g
    return _dss.set_effort(str(level or ""))


def dshwork_run(task, session_id="", delivery="queue"):
    g = _dsw_guard()
    if g:
        return g
    return _dss.submit(str(task or ""), str(session_id or ""), str(delivery or "queue"))


def dshwork_steer(session_id, text):
    """任务跑到一半插话改向（引导）。"""
    g = _dsw_guard()
    if g:
        return g
    return _dss.steer(str(session_id or ""), str(text or ""))


def dshwork_task(task="", images=None, model=""):
    """主对话把一件活派给 DSH 工作区（同步等结果，最多 130 秒）。"""
    g = _dsw_guard()
    if g:
        return g
    try:
        t = str(task or "").strip()
        if not t:
            return {"ok": False, "error": "任务不能为空"}
        imgs = []
        if isinstance(images, (list, tuple)):
            for p in images:
                p = str(p or "").strip()
                if p and p not in imgs:
                    imgs.append(p)
        elif images:
            imgs = [str(images).strip()]
        imgs = imgs[:6]
        if imgs:
            t = (t + "\n\n这几张图就在本机，直接用 read_image 逐个看，不要猜：\n"
                 + "\n".join("- " + p for p in imgs))
        r = _dss.run_sync(t, timeout=130)
        if not r.get("ok"):
            return {"ok": False, "error": r.get("error") or "工作区没跑起来"}
        state = r.get("state") or ""
        if state == "err":
            return {"ok": False, "error": (r.get("error") or "工作区报错")[:300]}
        steps = r.get("steps") or []
        used = []
        for s in steps:
            if s.get("k") == "tool":
                nm = str(s.get("t") or "").split(" ")[0]
                if nm and nm not in used:
                    used.append(nm)
        try:
            _ans = (r.get("answer") or "").strip()
            if _ans and len(str(task or "")) >= 6:
                _conv = "我：" + str(task or "")[:900] + "\n大肥鱼：" + _ans[:900]
                threading.Thread(target=lambda: reflect_memory(_conv, scope="dsh"), daemon=True).start()
        except Exception:
            pass
        return {
            "ok": True,
            "answer": (r.get("answer") or "").strip()[:3000],
            "steps": len(steps),
            "tools": used[:12],
            "ms": r.get("ms") or 0,
            "sid": r.get("sid") or "",
            "deliverables": r.get("deliverables") or [],
            "note": "来自 DSH 常驻工作内核（dfysdk）",
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}


def dshwork_poll(jid, since=0):
    g = _dsw_guard()
    if g:
        return g
    r = _dss.poll(str(jid or ""), int(since or 0))
    try:
        job = _dss._JOBS.get(str(jid or ""))
        if SETTLE_HOOK is not None:
            SETTLE_HOOK(job)
    except Exception:
        pass
    return r


def dshwork_cancel(jid):
    g = _dsw_guard()
    if g:
        return g
    return _dss.cancel(str(jid or ""))


def dshwork_cancel_session(session_id="", jid=""):
    """最高优先级停止：只停当前窗口/会话的所有任务，其他会话继续跑。"""
    g = _dsw_guard()
    if g:
        return g
    return _dss.cancel_session(str(session_id or ""), str(jid or ""))


def dshwork_hist(limit=20):
    g = _dsw_guard()
    if g:
        return []
    return _dss.history(int(limit or 20))


def dshwork_open():
    g = _dsw_guard()
    if g:
        return g
    p = _dss.open_dir()
    try:
        os.startfile(p)
    except Exception:
        pass
    return {"ok": True, "dir": p}

def dshquestion_poll(session_id=""):
    """轮询挂起的 ask_user_question / 计划评审问题。"""
    g = _dsw_guard()
    if g:
        return g
    return _dss.pending_question(str(session_id or ""))


def dshquestion_answer(request_id, answers):
    g = _dsw_guard()
    if g:
        return g
    return _dss.answer_question(str(request_id or ""), answers)


def dshquestion_cancel(request_id):
    g = _dsw_guard()
    if g:
        return g
    return _dss.cancel_question(str(request_id or ""))


def dshwork_plugins():
    g = _dsw_guard()
    if g:
        return g
    return _dss.plugins()


def dshwork_install_folder():
    g = _dsw_guard()
    if g:
        return g
    try:
        import webview as _wv
        if WINDOW is None:
            return {"ok": False, "error": "窗口尚未就绪"}
        picked = WINDOW.create_file_dialog(_wv.FOLDER_DIALOG)
    except Exception as e:
        return {"ok": False, "error": "对话框打不开：%s" % e}
    if not picked:
        return {"ok": False, "error": "取消了"}
    return _dss.install_dir(picked[0])


def dshwork_install_file():
    g = _dsw_guard()
    if g:
        return g
    try:
        import webview as _wv
        if WINDOW is None:
            return {"ok": False, "error": "窗口尚未就绪"}
        picked = WINDOW.create_file_dialog(
            _wv.OPEN_DIALOG,
            file_types=("插件包 (*.tgz;*.zip)", "所有文件 (*.*)"))
    except Exception as e:
        return {"ok": False, "error": "对话框打不开：%s" % e}
    if not picked:
        return {"ok": False, "error": "取消了"}
    return _dss.install_file(picked[0])


def dshwork_uninstall(name):
    g = _dsw_guard()
    if g:
        return g
    return _dss.uninstall(str(name or ""))


def dshwork_install_path(path):
    g = _dsw_guard()
    if g:
        return g
    return _dss.install_path(str(path or ""))

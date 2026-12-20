# -*- coding: utf-8 -*-
"""Windows 子进程统一不弹黑框。

为什么要有它
------------
大肥鱼是 pythonw 起的（没有控制台），但它启动时要探一堆外部程序：
`git`、`cmd /c <引擎 CLI>`、`netstat`、`taskkill`、`node`、`powershell` …
每 spawn 一次 console 程序，Windows 就会给一个新控制台窗口——哪怕只有 0.1 秒，
用户看到的就是"一启动闪一下黑框"。

逐处加 creationflags 容易漏（仓库里几十个调用点，插件还会随时新增），
所以在主程序入口给 subprocess.Popen 打一次补丁：所有子进程一律带
CREATE_NO_WINDOW，并把 STARTUPINFO 的显示方式设成 SW_HIDE。
subprocess.run / call / check_output 内部都走 Popen，所以一并覆盖。

注意：CREATE_NO_WINDOW 与 DETACHED_PROCESS / CREATE_NEW_CONSOLE 同时给时会被系统忽略，
所以已经用 DETACHED 的（如桌宠）行为不变。
"""
import os
import subprocess

_PATCHED = False


def install_no_window():
    """给 subprocess.Popen 打补丁，重复调用无副作用。返回是否本次新打了补丁。"""
    global _PATCHED
    if _PATCHED or os.name != "nt":
        return False

    orig = subprocess.Popen
    CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    STARTF_USESHOWWINDOW = getattr(subprocess, "STARTF_USESHOWWINDOW", 0x00000001)

    # 必须用「子类」而不是函数包一层：标准库（asyncio.windows_utils、multiprocessing 等）会在
    # 模块导入时写 `class Popen(subprocess.Popen)`，Popen 一旦不是类就直接
    # TypeError: function() argument 'code' must be code, not str。
    # 2026-12-19 酒馆网关在子线程里首次 import edge_tts → import asyncio 时踩到过这个坑。
    class _Popen(orig):
        def __init__(self, *args, **kwargs):
            try:
                kwargs["creationflags"] = int(kwargs.get("creationflags") or 0) | CREATE_NO_WINDOW
                si = kwargs.get("startupinfo")
                if si is None:
                    si = subprocess.STARTUPINFO()
                si.dwFlags |= STARTF_USESHOWWINDOW
                si.wShowWindow = 0          # SW_HIDE
                kwargs["startupinfo"] = si
            except Exception:
                pass                        # 参数怪就原样交给原始 Popen
            super().__init__(*args, **kwargs)

    _Popen._dfy_orig = orig
    subprocess.Popen = _Popen
    _PATCHED = True
    return True
# -*- coding: utf-8 -*-
"""阶段 2b（续）：时间 / 本机环境 / Win32 体感监测 API。

从 大肥鱼AI.py 原样搬出（只搬不改逻辑）：
- get_time / get_time_brief / get_env（供前端与系统提示注入）
- _cpu_percent / _mem_percent / _idle_seconds / _active_window / _gpu_info / env_sense（ctypes 监测）
主程序保留同名兼容导入；模块自身不依赖主程序全局状态。
"""
import ctypes
import os
import threading
import time


def get_time():
    """返回当前本地时间的精确描述。只用于用户主动问「现在几点」，界面也会用到。"""
    try:
        import datetime
        now = datetime.datetime.now()
        h = now.hour
        if h < 6: tz = "凌晨"
        elif h < 11: tz = "早上"
        elif h < 14: tz = "中午"
        elif h < 18: tz = "下午"
        elif h < 23: tz = "晚上"
        else: tz = "深夜"
        week = ["星期一","星期二","星期三","星期四","星期五","星期六","星期日"][now.weekday()]
        return "%d年%d月%d日 %s %s%d点%02d分" % (now.year, now.month, now.day, week, tz, h, now.minute)
    except Exception:
        return ""

def get_time_brief():
    """给对话注入用的粗粒度时间：只到「几月几日 星期几」，深夜/凌晨额外标一下。

    故意不给钟点：模型看到「14点16分」就会在回复里复述「现在14:14」，人机感很重。
    精确时间留给 get_time()，用户真问几点时前端直接答，不经过模型。
    """
    try:
        import datetime
        now = datetime.datetime.now()
        week = ["星期一","星期二","星期三","星期四","星期五","星期六","星期日"][now.weekday()]
        s = "%d月%d日 %s" % (now.month, now.day, week)
        h = now.hour
        if h < 6:
            s += "（凌晨，主人可能该睡了）"
        elif h >= 23:
            s += "（深夜，主人可能该睡了）"
        return s
    except Exception:
        return ""






# ---------------------------------------------------------------- Git 自动更新


















# ---------------------------------------------------------------- 云端模型


def get_env():
    """返回本机环境信息，供主对话注入，让AI知道IP、机器名、系统、桌面路径等。"""
    try:
        import socket, platform, getpass
        # 内网IP
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            lan_ip = s.getsockname()[0]
            s.close()
        except Exception:
            lan_ip = "127.0.0.1"
        desktop = os.path.join(os.path.expanduser("~"), "Desktop")
        info = (
            "计算机名：" + socket.gethostname() +
            "；用户名：" + getpass.getuser() +
            "；操作系统：" + platform.system() + " " + platform.release() +
            "；内网IP：" + lan_ip +
            "；时区：中国标准时间(UTC+8)，使用简体中文；"
            "；桌面路径：" + desktop
        )
        return info
    except Exception:
        return ""

# ============ 环境感知：让大肥鱼"体感"这台电脑 ============
_last_cpu = {"idle": 0, "total": 0}

def _cpu_percent():
    try:
        class FT(ctypes.Structure):
            _fields_ = [("idle", ctypes.c_ulonglong), ("kernel", ctypes.c_ulonglong), ("user", ctypes.c_ulonglong)]
        ft = FT()
        ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(ft), ctypes.byref(ft), ctypes.byref(ft))
        idle = ft.idle
        total = ft.kernel + ft.user
        d_idle = idle - _last_cpu["idle"]
        d_total = total - _last_cpu["total"]
        _last_cpu["idle"] = idle
        _last_cpu["total"] = total
        if d_total <= 0:
            return 0
        return max(0, min(100, int(100 * (1 - d_idle / d_total))))
    except Exception:
        return -1

# ===== Win32 查询：结构体在模块级只定义一次，并用锁串行化 =====
# 教训：把 ctypes.Structure 定义写在函数体内、再被多个线程同时调用，会触发段错误
# （0xc0000005 / SIGSEGV，已复现）。这里改为模块级定义 + 全局锁。
_W32_LOCK = threading.RLock()


class _MEMSTATUSEX(ctypes.Structure):
    # Windows MEMORYSTATUSEX 固定 64 字节；少字段时 GlobalMemoryStatusEx 直接返回 0，
    # 旧结构只有 40 字节导致 env_sense 一直显示「内存剩余 -1% / 共 0GB」。
    _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cb", ctypes.c_uint), ("dw", ctypes.c_uint)]


_MS = _MEMSTATUSEX()
_LI = _LASTINPUTINFO()


def _mem_percent():
    try:
        with _W32_LOCK:
            _MS.dwLength = ctypes.sizeof(_MEMSTATUSEX)
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(_MS)):
                return -1, 0
            total = _MS.ullTotalPhys
            return int(_MS.ullAvailPhys * 100 / total), int(total / (1024 ** 3))
    except Exception:
        return -1, 0

def _idle_seconds():
    try:
        with _W32_LOCK:
            _LI.cb = ctypes.sizeof(_LASTINPUTINFO)
            ctypes.windll.user32.GetLastInputInfo(ctypes.byref(_LI))
            millis = ctypes.windll.kernel32.GetTickCount64() - _LI.dw
            return int(millis / 1000)
    except Exception:
        return 0

def _active_window():
    try:
        hwnd = ctypes.windll.user32.GetForegroundWindow()
        buf = ctypes.create_unicode_buffer(256)
        ctypes.windll.user32.GetWindowTextW(hwnd, buf, 256)
        return buf.value.strip()
    except Exception:
        return ""

_gpu_cache = {"t": 0.0, "v": None}

def _gpu_info():
    """显卡状态：默认关闭（返回 None）。
    历史教训：这台机器上 subprocess.run("nvidia-smi") 在 pywebview 工作线程里会触发
    python3xx.dll 的原生访问冲突（0xc0000005）；改用 ctypes 调 nvml.dll 后同样在
    nvmlDeviceGetUtilizationRates 处崩溃（见 _crash.log 12:09:22 记录）。
    结论：这台机器的显卡驱动接口在跨线程/嵌入环境下不可靠，直接不查显卡，
    让"体感"里少这一项，换取程序稳定。需要显卡数据时请用独立小工具另取。
    """
    return None


def env_sense():
    """汇总本机'体感'，返回一段给系统提示词注入的文字。"""
    try:
        now = time.localtime()
        hh = now.tm_hour
        weekdays = ["一", "二", "三", "四", "五", "六", "日"]
        # 生物钟
        if 0 <= hh < 6: circ = "深夜，该犯困了"
        elif 6 <= hh < 11: circ = "上午，精神好"
        elif 11 <= hh < 14: circ = "中午，有点困"
        elif 14 <= hh < 18: circ = "下午，专注时段"
        elif 18 <= hh < 23: circ = "晚上，放松时间"
        else: circ = "快半夜了"
        up_sec = ctypes.windll.kernel32.GetTickCount64() // 1000
        up_h = up_sec // 3600; up_m = (up_sec % 3600) // 60
        idle = _idle_seconds()
        cpu = _cpu_percent()
        mem_avail, mem_total = _mem_percent()
        aw = _active_window()
        gpu = _gpu_info()
        # C盘剩余
        free_gb = -1
        try:
            free = ctypes.c_ulonglong()
            ctypes.windll.kernel32.GetDiskFreeSpaceExW("C:\\", None, None, ctypes.byref(free))
            free_gb = int(free.value / (1024**3))
        except Exception:
            pass
        # 用户活跃度
        if idle > 1800: user_state = "用户已经很久没操作了，有点想他/她"
        elif idle > 300: user_state = "用户刚离开一会儿"
        else: user_state = "用户正在电脑前操作"
        lines = [
            "【你此刻对这台电脑的体感】",
            # 这里只给"几月几日星期几 + 生物钟"，不给钟点：
            # 原先写成 "现在时间：14:14:23" 精确到秒，模型会直接在回复里念"现在14:14"
            "今天：%d月%d日 星期%s，%s" % (now.tm_mon, now.tm_mday, weekdays[now.tm_wday], circ),
            "电脑已开机：%d小时%d分" % (up_h, up_m),
            "用户空闲：%d秒（%s）" % (idle, user_state),
            "当前活动窗口：%s" % (aw[:40] if aw else "（无）"),
            "CPU占用：%d%%" % cpu,
            "内存：剩余%d%% / 共%dGB" % (mem_avail, mem_total),
            "C盘剩余：%dGB" % free_gb,
        ]
        if gpu:
            lines.append("显卡：GPU占用%d%%，显存%d/%dMB，温度%d℃" % (gpu["util"], gpu["vram_used"], gpu["vram_total"], gpu["temp"]))
            if gpu["temp"] > 80: lines.append("（显卡有点烫，你可以提醒用户注意散热）")
        return "\n".join(lines)
    except Exception as e:
        return ""

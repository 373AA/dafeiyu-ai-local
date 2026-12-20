"""本机小模型服务：Qwen3-1.7B（轻量任务）+ Qwen3-Embedding-0.6B（向量）。

都跑 CPU（--n-gpu-layers 0），不跟 8090 的主模型抢那 16G 显存；
两个进程各占一两百 MB 内存，加载 2~3 秒，常驻即可。

主程序启动时调 ensure()：端口已被占用就跳过（说明已经有人拉起来了），
模型文件不存在就静默跳过，绝不影响主流程启动。
"""

import os
import socket
import subprocess
import time
import json
import atexit

_OWNED = {}          # pid -> port，本进程拉起的小模型；退出/下次启动时清理，避免孤儿进程占 6GB 内存
_STATE = os.path.join(os.environ.get("DFY_CACHE_DIR") or r"G:\dafeiyu_v2\cache", "smallsvc_pids.json")


def _pids_on_ports(ports):
    """找监听 8081/8082/8083 的进程 PID（优先 psutil，失败退回 netstat）。"""
    ports = set(int(p) for p in ports)
    out = []
    try:
        import psutil
        for c in psutil.net_connections(kind="tcp"):
            try:
                if c.status == psutil.CONN_LISTEN and c.laddr and int(c.laddr.port) in ports and c.pid:
                    out.append(int(c.pid))
            except Exception:
                pass
        return sorted(set(out))
    except Exception:
        pass
    try:
        txt = subprocess.check_output(["netstat", "-ano", "-p", "tcp"], text=True, errors="ignore",
                                      creationflags=0x08000000)
        for line in txt.splitlines():
            parts = line.split()
            if len(parts) >= 5 and "LISTENING" in line:
                local = parts[1]
                try:
                    port = int(local.rsplit(":", 1)[-1])
                    if port in ports:
                        out.append(int(parts[-1]))
                except Exception:
                    pass
    except Exception:
        pass
    return sorted(set(out))


def _is_ours(pid):
    """确认 PID 是 llama-server 且命令行是 Dafeiyu 的小模型，避免误杀别的进程。"""
    try:
        import psutil
        p = psutil.Process(int(pid))
        name = (p.name() or "").lower()
        if "llama-server" not in name:
            return False
        cmd = " ".join(p.cmdline() or []).lower()
        return any(k in cmd for k in ("qwen3-1.7b", "qwen3-embedding-0.6b", "qwen3-4b"))
    except Exception:
        return False


def _kill_pid(pid):
    try:
        import psutil
        p = psutil.Process(int(pid))
        if _is_ours(pid):
            for ch in p.children(recursive=True):
                try:
                    ch.kill()
                except Exception:
                    pass
            p.kill()
            return True
    except Exception:
        pass
    return False


def _load_owned():
    try:
        with open(_STATE, "r", encoding="utf-8") as f:
            d = json.load(f) or {}
        return {int(k): int(v) for k, v in d.items()}
    except Exception:
        return {}


def _save_owned():
    try:
        os.makedirs(os.path.dirname(_STATE), exist_ok=True)
        with open(_STATE, "w", encoding="utf-8") as f:
            json.dump({str(k): v for k, v in _OWNED.items()}, f)
    except Exception:
        pass


def stop_stale(ports=None):
    """清理上次主程序退出/被杀后留下的小模型孤儿进程。"""
    ports = ports or [s["port"] for s in SERVICES]
    killed = []
    cand = set(_pids_on_ports(ports))
    cand.update(_load_owned().keys())
    for pid in cand:
        if _kill_pid(pid):
            killed.append(pid)
    try:
        os.remove(_STATE)
    except Exception:
        pass
    _OWNED.clear()
    return killed


def stop_all():
    """主程序正常退出时调用；强杀时靠下次 ensure() 的 stop_stale() 兜底。"""
    killed = []
    ids = set(_OWNED.keys()) | set(_load_owned().keys()) | set(_pids_on_ports([s["port"] for s in SERVICES]))
    for pid in ids:
        if _kill_pid(pid):
            killed.append(pid)
    _OWNED.clear()
    try:
        os.remove(_STATE)
    except Exception:
        pass
    return killed


atexit.register(stop_all)


LLAMA_DIR = r"D:\002\llama.cpp-cuda12.4"
LLAMA_EXE = os.path.join(LLAMA_DIR, "llama-server.exe")
MODEL_DIR = os.path.join(LLAMA_DIR, "models", "small")

SMALL = os.path.join(MODEL_DIR, "Qwen3-1.7B-Q4_K_M.gguf")
BIG = os.path.join(MODEL_DIR, "Qwen3-4B-Q4_K_M.gguf")
EMBED = os.path.join(MODEL_DIR, "Qwen3-Embedding-0.6B-Q8_0.gguf")

# 端口约定：8081 轻量对话，8082 向量，8083 改写专用 4B
# （和 models.json / search_config.json 里的 base_url 对应，改一起改）
SERVICES = [
    {
        "name": "small",
        "port": 8081,
        "model": SMALL,
        "args": ["--ctx-size", "8192", "--threads", "6", "--jinja"],
    },
    {
        "name": "embed",
        "port": 8082,
        "model": EMBED,
        "args": ["--embeddings", "--pooling", "last", "--ctx-size", "2048", "--threads", "2"],
    },
    {
        # 4B 只干一件事：把口语问句压成检索词。1.7B 会出同音错字（烂尾→砚尾），
        # 改写错了整轮召回都歪，所以这里宁可多花两秒。
        "name": "rewrite",
        "port": 8083,
        "model": BIG,
        "args": ["--ctx-size", "4096", "--threads", "4", "--jinja"],
    },
]


def _port_up(port, timeout=0.3):
    s = socket.socket()
    s.settimeout(timeout)
    try:
        return s.connect_ex(("127.0.0.1", int(port))) == 0
    except Exception:
        return False
    finally:
        try:
            s.close()
        except Exception:
            pass


def status():
    """[{name, port, up}] —— 给设置页/自检用。"""
    return [{"name": s["name"], "port": s["port"], "up": _port_up(s["port"])} for s in SERVICES]


def ensure(log_dir=None, wait=0.0):
    """把没起来的服务拉起来；返回本次新起的名字列表。失败全静默。

    启动时先清理上一次进程留下的孤儿小模型，再按当前进程重新拉起并登记 PID；
    这样主程序重启/被杀后不会累积多个 llama-server 白占内存。
    """
    started = []
    if not os.path.isfile(LLAMA_EXE):
        return started
    try:
        old = stop_stale()
        if old:
            time.sleep(0.5)
    except Exception:
        pass
    for s in SERVICES:
        if _port_up(s["port"]):
            continue
        if not os.path.isfile(s["model"]):
            continue
        cmd = [LLAMA_EXE, "--model", s["model"], "--host", "127.0.0.1",
               "--port", str(s["port"]), "--n-gpu-layers", "0", "--no-webui"] + list(s["args"])
        try:
            kw = {}
            if os.name == "nt":
                kw["creationflags"] = 0x08000000   # CREATE_NO_WINDOW：别弹黑框
            if log_dir:
                try:
                    os.makedirs(log_dir, exist_ok=True)
                    f = open(os.path.join(log_dir, "small_%s.log" % s["name"]), "ab")
                    kw["stdout"] = f
                    kw["stderr"] = f
                except Exception:
                    pass
            proc = subprocess.Popen(cmd, cwd=LLAMA_DIR, **kw)
            try:
                _OWNED[int(proc.pid)] = int(s["port"])
                _save_owned()
            except Exception:
                pass
            started.append(s["name"])
        except Exception:
            continue
    if started and wait:
        t0 = time.time()
        while time.time() - t0 < wait:
            if all(_port_up(s["port"]) for s in SERVICES):
                break
            time.sleep(0.3)
    return started


if __name__ == "__main__":
    print("before:", status())
    print("started:", ensure(log_dir=r"G:\dafeiyu_v2\cache", wait=20))
    print("after :", status())
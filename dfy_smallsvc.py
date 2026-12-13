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
    """把没起来的服务拉起来；返回本次新起的名字列表。失败全静默。"""
    started = []
    if not os.path.isfile(LLAMA_EXE):
        return started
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
            subprocess.Popen(cmd, cwd=LLAMA_DIR, **kw)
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
    print("started:", ensure(log_dir=r"G:\dafeiyu\cache", wait=20))
    print("after :", status())
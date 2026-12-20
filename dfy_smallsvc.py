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


def _pid_alive(pid):
    try:
        import psutil
        return psutil.pid_exists(int(pid))
    except Exception:
        pass
    try:
        import ctypes
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(h)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    except Exception:
        return False


def _state_parent():
    """状态文件记录的拉起者 PID（0 = 旧格式/未知）。"""
    try:
        with open(_STATE, "r", encoding="utf-8") as f:
            d = json.load(f) or {}
        return int(d.get("parent") or 0) if isinstance(d, dict) else 0
    except Exception:
        return 0


def _load_owned():
    """{pid: port}；兼容旧格式 {pid: port} 与新格式 {"parent": pid, "pids": {...}}。"""
    try:
        with open(_STATE, "r", encoding="utf-8") as f:
            d = json.load(f) or {}
        if isinstance(d, dict) and "pids" in d:
            d = d.get("pids") or {}
        return {int(k): int(v) for k, v in d.items()}
    except Exception:
        return {}


def _save_owned():
    try:
        os.makedirs(os.path.dirname(_STATE), exist_ok=True)
        with open(_STATE, "w", encoding="utf-8") as f:
            json.dump({"parent": os.getpid(), "pids": {str(k): v for k, v in _OWNED.items()}}, f)
    except Exception:
        pass


def stop_stale(ports=None):
    """清理上次主程序退出/被杀后留下的小模型孤儿进程。

    2026-12-21：只清「孤儿」——状态文件里 parent 已不在的 PID，或端口上确认是 llama-server 小模型
    且不属于一个还活着的其它进程。旧版无条件按状态文件/端口全杀：任何进程只要 import 了本模块
    （模块自检、工具脚本），退出时 atexit 的 stop_all 就会把正在跑的主程序的小模型杀掉。
    """
    ports = ports or [s["port"] for s in SERVICES]
    killed = []
    owned = _load_owned()
    parent = _state_parent()
    owner_alive = bool(parent and _pid_alive(parent))     # 拉起者还活着（别的进程或本进程自己）
    cand = set()
    if owner_alive:
        # 不碰登记在册的孩子；只收端口上无主的遗留孤儿（比如上次被杀残留、状态文件没记到的）
        for pid in _pids_on_ports(ports):
            if pid not in owned:
                cand.add(pid)
    else:
        cand.update(owned.keys())
        cand.update(_pids_on_ports(ports))
    for pid in cand:
        if _kill_pid(pid):
            killed.append(pid)
    if not owner_alive:
        try:
            os.remove(_STATE)
        except Exception:
            pass
    _OWNED.clear()
    return killed


def stop_all():
    """本进程正常退出时调用：只清理本进程自己拉起的小模型。

    不再按状态文件/端口全杀（那是主程序下次启动时 stop_stale 的事）：别的进程（自检脚本/工具）
    只是 import 了本模块，退出时不该把正在运行的主程序的小模型带走。
    """
    killed = []
    for pid in set(_OWNED.keys()):
        if _kill_pid(pid):
            killed.append(pid)
    _OWNED.clear()
    try:
        # 状态文件是自己写的才删；别人的（活主程序的）留着
        if _state_parent() in (0, os.getpid()):
            os.remove(_STATE)
    except Exception:
        pass
    return killed


atexit.register(stop_all)


# llama.cpp 根目录不再写死：2026-12-20 用户把 D:\002\llama.cpp-cuda12.4 移到了
# E:\doubaozhuangyong\llama.cpp-cuda12.4，写死路径导致 ensure() 静默 return []、
# 8081/8082/8083 三个小模型全灭（title/classify/memory/persona/rewrite/embed 场景连不上）。
# 解析顺序：环境变量 DFY_LLAMA_DIR → 候选目录里第一个含 llama-server.exe 的。
_LLAMA_CANDIDATES = (
    r"D:\002\llama.cpp-cuda12.4",
    r"E:\doubaozhuangyong\llama.cpp-cuda12.4",
)
_GGUF_MARKS = ("Qwen3-1.7B-Q4_K_M.gguf", "Qwen3-Embedding-0.6B-Q8_0.gguf", "Qwen3-4B-Q4_K_M.gguf")


def _llama_candidates():
    env = (os.environ.get("DFY_LLAMA_DIR") or "").strip()
    out = [env] if env else []
    for d in _LLAMA_CANDIDATES:
        if d not in out:
            out.append(d)
    return out


def _find_llama_dir(cands=None):
    """返回第一个存在 llama-server.exe 的 llama.cpp 根目录；都没有就返回第一个候选（便于报错里显示）。"""
    cands = list(cands if cands is not None else _llama_candidates())
    for d in cands:
        if d and os.path.isfile(os.path.join(d, "llama-server.exe")):
            return d
    return cands[0] if cands else ""


def _find_model_dir(llama_dir, cands=None):
    """GGUF 目录：DFY_SMALL_MODELS → <llama>/models/small → 候选根下的 models/small（第一个含 GGUF 的）。"""
    cands = list(cands if cands is not None else _llama_candidates())
    try:
        env = (os.environ.get("DFY_SMALL_MODELS") or "").strip()
    except Exception:
        env = ""
    tries = []
    if env:
        tries.append(env)
    if llama_dir:
        tries.append(os.path.join(llama_dir, "models", "small"))
    for d in cands:
        if d:
            tries.append(os.path.join(d, "models", "small"))
    for d in tries:
        try:
            if any(os.path.isfile(os.path.join(d, m)) for m in _GGUF_MARKS):
                return d
        except Exception:
            pass
    return tries[0] if tries else ""


LLAMA_DIR = _find_llama_dir()
LLAMA_EXE = os.path.join(LLAMA_DIR, "llama-server.exe") if LLAMA_DIR else "llama-server.exe"
MODEL_DIR = _find_model_dir(LLAMA_DIR)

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


def _trim_log(path, limit=32 * 1024 * 1024, keep=2 * 1024 * 1024):
    """llama-server 日志按请求刷屏、只增不减（曾累积到 157MB 的 small_embed.log）。
    拉起前若超过 limit，就只保留末尾 keep 字节（留最近现场），避免 cache 目录无限膨胀。"""
    try:
        sz = os.path.getsize(path)
        if sz <= limit:
            return 0
        with open(path, "rb") as f:
            f.seek(sz - keep)
            tail = f.read()
        with open(path, "wb") as f:
            f.write(("...[trimmed %d -> %d bytes]...\n" % (sz, keep)).encode("ascii"))
            f.write(tail)
        return sz
    except Exception:
        return 0


def ensure(log_dir=None, wait=0.0):
    """把没起来的服务拉起来；返回本次新起的名字列表。失败全静默。

    启动时先清理上一次进程留下的孤儿小模型，再按当前进程重新拉起并登记 PID；
    这样主程序重启/被杀后不会累积多个 llama-server 白占内存。
    """
    started = []
    if not os.path.isfile(LLAMA_EXE):
        print("[小模型] 找不到 llama-server.exe（已查：%s），跳过；可设 DFY_LLAMA_DIR 指定"
              % " ; ".join(d for d in _llama_candidates() if d))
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
            print("[小模型] 缺模型文件 %s（MODEL_DIR=%s），跳过 %s" % (s["model"], MODEL_DIR, s["name"]))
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
                    _lp = os.path.join(log_dir, "small_%s.log" % s["name"])
                    _trim_log(_lp)
                    f = open(_lp, "ab")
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


def _selftest():
    """离线自检：用临时目录验证 llama.cpp 根/GGUF 目录的发现与回退逻辑，不碰真模型、不起进程。"""
    import shutil
    import tempfile
    tmp = tempfile.mkdtemp(prefix="dfy_smallsvc_")
    passed = failed = 0

    def ck(name, cond, detail=""):
        nonlocal passed, failed
        if cond:
            passed += 1
            print("PASS  " + name)
        else:
            failed += 1
            print("FAIL  %s  %s" % (name, detail))

    old_env = {k: os.environ.get(k) for k in ("DFY_LLAMA_DIR", "DFY_SMALL_MODELS")}
    try:
        a = os.path.join(tmp, "old", "llama.cpp-cuda12.4")
        b = os.path.join(tmp, "new", "llama.cpp-cuda12.4")
        os.makedirs(os.path.join(b, "models", "small"))
        open(os.path.join(b, "llama-server.exe"), "wb").close()
        open(os.path.join(b, "models", "small", "Qwen3-4B-Q4_K_M.gguf"), "wb").close()

        # 1) 候选里旧的没有 exe、新的有 → 选新的
        ck("find_llama_dir_skips_missing", _find_llama_dir([a, b]) == b, _find_llama_dir([a, b]))
        # 2) 都没有 → 返回第一个候选（供报错显示）
        ck("find_llama_dir_fallback_first", _find_llama_dir([a, os.path.join(tmp, "nope")]) == a,
           _find_llama_dir([a, os.path.join(tmp, "nope")]))
        # 3) 模型目录跟着发现的根走
        ck("find_model_dir_under_root", _find_model_dir(b, [a, b]) == os.path.join(b, "models", "small"),
           _find_model_dir(b, [a, b]))
        # 4) 根下没模型、兄弟候选有 → 回退到兄弟
        c2 = os.path.join(tmp, "exe_only")
        os.makedirs(c2)
        open(os.path.join(c2, "llama-server.exe"), "wb").close()
        ck("find_model_dir_fallback_sibling", _find_model_dir(c2, [a, b]) == os.path.join(b, "models", "small"),
           _find_model_dir(c2, [a, b]))
        # 5) 环境变量优先
        os.environ["DFY_LLAMA_DIR"] = b
        ck("env_llama_dir_first", _llama_candidates()[0] == b, _llama_candidates())
        os.environ.pop("DFY_LLAMA_DIR", None)
        os.environ["DFY_SMALL_MODELS"] = os.path.join(b, "models", "small")
        ck("env_model_dir_first", _find_model_dir(a, [a, b]) == os.path.join(b, "models", "small"),
           _find_model_dir(a, [a, b]))
        # 6) 模块级常量与本机实际（只断言路径形态，不要求本机一定有 exe）
        ck("module_consts_shape", bool(LLAMA_DIR) and SMALL.endswith("Qwen3-1.7B-Q4_K_M.gguf")
           and EMBED.endswith("Qwen3-Embedding-0.6B-Q8_0.gguf") and BIG.endswith("Qwen3-4B-Q4_K_M.gguf"),
           (LLAMA_DIR, SMALL, EMBED, BIG))
        # 7) 缺 exe 时 ensure 不抛异常且返回空列表
        os.environ["DFY_LLAMA_DIR"] = os.path.join(tmp, "absent")
        old_exe, old_ll = LLAMA_EXE, LLAMA_DIR
        try:
            globals()["LLAMA_EXE"] = os.path.join(tmp, "absent", "llama-server.exe")
            globals()["LLAMA_DIR"] = os.path.join(tmp, "absent")
            ck("ensure_missing_exe_empty", ensure(log_dir=None) == [], "ensure returned non-empty")
        finally:
            globals()["LLAMA_EXE"], globals()["LLAMA_DIR"] = old_exe, old_ll
            os.environ.pop("DFY_LLAMA_DIR", None)
        # 8) 归属隔离：状态文件带 parent；别的进程（自检/工具）退出时 stop_all 不得动别人的状态文件
        fake_state = os.path.join(tmp, "smallsvc_pids.json")
        old_state = _STATE
        try:
            globals()["_STATE"] = fake_state
            with open(fake_state, "w", encoding="utf-8") as f:
                json.dump({"parent": os.getpid() + 999999, "pids": {"1": 8081}}, f)
            ck("state_parent_parse", _state_parent() == os.getpid() + 999999, _state_parent())
            ck("load_owned_new_format", _load_owned() == {1: 8081}, _load_owned())
            ck("stop_all_empty_noop_keeps_other_state", stop_all() == [] and os.path.exists(fake_state),
               "stop_all touched other process state")
            with open(fake_state, "w", encoding="utf-8") as f:
                json.dump({"4": 8082}, f)   # 旧格式（无 parent）
            ck("load_owned_legacy_format", _load_owned() == {4: 8082}, _load_owned())
            ck("state_parent_legacy_zero", _state_parent() == 0, _state_parent())
            _OWNED.clear()
            _save_owned()
            ck("save_owned_new_format", _state_parent() == os.getpid() and _load_owned() == {},
               (_state_parent(), _load_owned()))
            stop_all()
            ck("stop_all_removes_own_state", not os.path.exists(fake_state), "own state not removed")
        finally:
            globals()["_STATE"] = old_state
            _OWNED.clear()
        # 9) 日志裁剪：未超限不动；超限只留末尾 keep 字节并带裁剪标记
        lp = os.path.join(tmp, "small_x.log")
        with open(lp, "wb") as f:
            f.write(b"a" * 1000 + b"TAIL")
        ck("trim_log_under_limit_untouched", _trim_log(lp, limit=5000, keep=100) == 0
           and os.path.getsize(lp) == 1004, os.path.getsize(lp))
        old_sz = _trim_log(lp, limit=500, keep=100)
        with open(lp, "rb") as f:
            body = f.read()
        ck("trim_log_trims_to_tail", old_sz == 1004 and body.endswith(b"TAIL") and len(body) < 300,
           (old_sz, len(body)))
    except Exception as e:
        failed += 1
        print("FAIL  selftest_exception  %r" % (e,))
    finally:
        for k, v in old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(tmp, ignore_errors=True)
    print("TOTAL %d  PASS %d  FAIL %d" % (passed + failed, passed, failed))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    import sys
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    print("before:", status())
    print("LlamaDir:", LLAMA_DIR, "| ModelDir:", MODEL_DIR)
    print("started:", ensure(log_dir=r"G:\dafeiyu_v2\cache", wait=20))
    print("after :", status())
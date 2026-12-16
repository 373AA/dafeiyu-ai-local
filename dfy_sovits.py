# -*- coding: utf-8 -*-
"""GPT-SoVITS 第三档语音引擎接入：给大肥鱼一个「用林离原声说话」的声音。

链路：文字 → GPT-SoVITS api_v2（本机 HTTP）→ wav。
与旧 RVC 档（dfy_voice.py）同一套对外契约，方便主程序分派：
- say(text)   → 返回 wav 路径；出错返回 "[...]"（和 tts_speak 契约一致）
- status()   → 进程状态 / 音色 / 调用统计
- warm()     → 提前把模型载进显存
- stop()     → 立刻结束进程、释放显存
- available()→ 运行时与模型文件是否齐备

为什么走常驻 api 进程：模型冷启动要 import torch + 载 hubert/bert/权重，
单次合成等待太久；驻留之后同句很快。空闲到点自动退进程还显存，打完游戏不占卡。

模型目录默认 G:\\dafeiyu\\models\\gptsovits\\olivia\\，里面放：
- gpt 权重 .ckpt、sovits 权重 .pth、参考音频 ref.wav、参考台词 ref_text.txt
- config.json（音色名 / 端口 / 语速 / 采样参数等）
路径可在 config.json 里写绝对路径，相对路径按模型目录解析。
"""
import hashlib
import json
import os
import re
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request

import dfy_paths as _paths

# ---------------------------------------------------------------- 路径与默认值
# 官方 50 系整合包（RTX 5080 / sm_120，torch 2.7.0+cu128）
PACKAGE_ROOT = os.environ.get(
    "DFY_SOVITS_ROOT", r"G:\GPT-SoVITS-v2pro-20250604-nvidia50"
)
RUNTIME_PY = os.path.join(PACKAGE_ROOT, "runtime", "python.exe")
MODEL_DIR = os.environ.get(
    "DFY_SOVITS_MODEL_DIR", r"G:\dafeiyu\models\gptsovits\olivia"
)
VOICE_DIR = os.path.join(_paths.cache_dir(), "voice")

IDLE_SEC = int(os.environ.get("DFY_SOVITS_IDLE_SEC") or 300)  # 5 分钟没人用就卸模型退进程
SAY_LIMIT = 500  # 单次合成字数上限，和 tts_speak 保持一致

# 采样/语速默认值（可被 config.json 覆盖）
DEFAULTS = {
    "voice": "Olivia Lin 林离",
    "version": "v2Pro",
    "device": "cuda",
    "is_half": True,
    "text_lang": "zh",
    "prompt_lang": "zh",
    "port": 9880,
    "speed_factor": 1.0,
    "top_k": 15,
    "top_p": 1.0,
    "temperature": 1.0,
    "repetition_penalty": 1.35,
    "seed": -1,
    "text_split_method": "cut5",
}

_lock = threading.Lock()
_proc = None
_last_use = 0.0
_reaper = None
# 已加载进程的权重签名：跨档案切到不同模型目录/权重时必须重载
_loaded_sig = None
_stats = {"calls": 0, "miss_ms": 0, "last_ms": 0}
_last_port = 9880
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _sanitize(text):
    """去掉 GBK 编不出的字符（emoji/音标等），避免 GPT-SoVITS 在 Windows 控制台打印时 400 被迫退回在线 edge。"""
    out = []
    for ch in str(text or ""):
        if ch in "\r\n\t":
            out.append(" ")
            continue
        try:
            ch.encode("gbk")
            out.append(ch)
        except Exception:
            if ch.isalnum():
                out.append(" ")
    return re.sub(r"\s+", " ", "".join(out)).strip()


def _pid_alive(pid):
    if not pid or int(pid) <= 0:
        return False
    try:
        import ctypes
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
        if not h:
            return False
        ctypes.windll.kernel32.CloseHandle(h)
        return True
    except Exception:
        try:
            os.kill(int(pid), 0)
            return True
        except Exception:
            return False


def _port_pid(port):
    """找占用本机端口的进程：优先 psutil（独立 venv 有），否则解析 netstat。"""
    try:
        import psutil
        for c in psutil.net_connections(kind="tcp"):
            if c.status == psutil.CONN_LISTEN and int(c.lport) == int(port) and c.pid:
                return int(c.pid)
    except Exception:
        pass
    try:
        out = subprocess.check_output(
            ["netstat", "-ano", "-p", "TCP"], creationflags=_NO_WINDOW, stderr=subprocess.DEVNULL
        ).decode("mbcs", "ignore")
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 5 and parts[0].upper() == "TCP" \
                    and parts[1].endswith(":%d" % int(port)) and parts[3].upper() == "LISTENING":
                return int(parts[4])
    except Exception:
        pass
    return None


class _ExternalProc:
    """接管上次主程序重启遗留的 api_v2 进程：不重复起进程，也能被 stop/unload 正常结束。"""
    def __init__(self, pid):
        self.pid = int(pid)

    def poll(self):
        return None if _pid_alive(self.pid) else 0

    def terminate(self):
        try:
            os.kill(self.pid, 15)
        except Exception:
            pass

    def kill(self):
        try:
            os.kill(self.pid, 9)
        except Exception:
            try:
                subprocess.run(["taskkill", "/PID", str(self.pid), "/F"],
                               capture_output=True, creationflags=_NO_WINDOW)
            except Exception:
                pass

    def wait(self, timeout=5):
        end = time.time() + max(0, timeout)
        while time.time() < end:
            if not _pid_alive(self.pid):
                return 0
            time.sleep(0.2)
        raise TimeoutError("process %d still alive" % self.pid)


def _kill_proc_pid(pid):
    p = _ExternalProc(pid)
    try:
        p.terminate()
        try:
            p.wait(5)
        except Exception:
            p.kill()
    except Exception:
        pass


# ---------------------------------------------------------------- 配置解析
def _load_cfg(model_dir=None):
    cfg = dict(DEFAULTS)
    md = model_dir or MODEL_DIR
    p = os.path.join(md, "config.json")
    if os.path.isfile(p):
        try:
            with open(p, encoding="utf-8") as f:
                cfg.update(json.load(f) or {})
        except Exception:
            pass
    cfg["model_dir"] = md
    return cfg


def _abs(path, model_dir=None):
    if not path:
        return ""
    md = model_dir or MODEL_DIR
    return path if os.path.isabs(path) else os.path.join(md, path)


def _weight_paths(cfg):
    md = cfg.get("model_dir") or MODEL_DIR
    gpt = _abs(cfg.get("gpt_ckpt") or cfg.get("t2s_weights_path") or "", md)
    sovits = _abs(cfg.get("sovits_pth") or cfg.get("vits_weights_path") or "", md)
    ref = _abs(cfg.get("ref_audio") or "", md)
    return gpt, sovits, ref


def _sig(cfg):
    """进程该按哪份权重起；签名变了就得重启 api_v2。"""
    gpt, sovits, ref = _weight_paths(cfg)
    return (cfg.get("model_dir") or MODEL_DIR, gpt, sovits,
            cfg.get("version"), cfg.get("device"), cfg.get("is_half"),
            int(cfg.get("port", 9880)))


def _render_yaml(cfg, gpt, sovits):
    """生成 api_v2 读取的 tts_infer.yaml；服务实际只加载 custom 块。"""
    bert = "GPT_SoVITS/pretrained_models/chinese-roberta-wwm-ext-large"
    hubert = "GPT_SoVITS/pretrained_models/chinese-hubert-base"
    yaml_path = os.path.join(cfg.get("model_dir") or MODEL_DIR, "tts_infer.yaml")

    def q(v):
        # YAML 双引号串：反斜杠要双写，否则 G:\d... 会被当成非法转义
        s = str(v).replace("\\", "\\\\").replace('"', '\\"')
        return '"' + s + '"'

    lines = [
        "custom:",
        "  bert_base_path: " + q(bert),
        "  cnhuhbert_base_path: " + q(hubert),
        "  device: " + q(cfg.get("device", "cuda")),
        "  is_half: " + ("true" if cfg.get("is_half", True) else "false"),
        "  version: " + q(cfg.get("version", "v2Pro")),
        "  t2s_weights_path: " + q(gpt),
        "  vits_weights_path: " + q(sovits),
        "",
    ]
    with open(yaml_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return yaml_path


def _yaml_device(model_dir=None):
    """读 tts_infer.yaml 的 custom.device，用来判断端口上遗留进程跑的是 GPU 还是 CPU。"""
    p = os.path.join(model_dir or MODEL_DIR, "tts_infer.yaml")
    try:
        txt = open(p, encoding="utf-8").read()
        m = re.search(r'^\s*device:\s*["\']?([^"\'\s]+)', txt, re.M)
        return (m.group(1) if m else "").strip().lower()
    except Exception:
        return ""


def _yaml_weights(model_dir=None):
    """读 tts_infer.yaml 里 custom 块的两条权重路径（t2s / vits），用来核对端口上的进程装的是不是当前档案的模型。"""
    p = os.path.join(model_dir or MODEL_DIR, "tts_infer.yaml")
    try:
        txt = open(p, encoding="utf-8").read()
        t2s = re.search(r'^\s*t2s_weights_path:\s*"?([^"\n]+)"?', txt, re.M)
        vits = re.search(r'^\s*vits_weights_path:\s*"?([^"\n]+)"?', txt, re.M)
        if not (t2s and vits):
            return None
        return (t2s.group(1).strip(), vits.group(1).strip())
    except Exception:
        return None


# ---------------------------------------------------------------- 进程管理
def _tcp_ok(port, timeout=2):
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def _spawn(cfg):
    global _proc, _loaded_sig
    gpt, sovits, ref = _weight_paths(cfg)
    yaml_path = _render_yaml(cfg, gpt, sovits)
    port = int(cfg.get("port", 9880))

    creation = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW：别弹黑框
    env = dict(os.environ)
    env["PATH"] = os.path.join(PACKAGE_ROOT, "runtime") + os.pathsep + env.get("PATH", "")
    # CPU 模式只改 yaml 的 device 不够：torch 仍会初始化 CUDA 上下文白占约 420MB 显存。
    # 清空 CUDA_VISIBLE_DEVICES 才真正零显存（语音通话 CPU 实例一直这么干，实测有效）。
    if str(cfg.get("device") or "cuda").strip().lower() == "cpu":
        env["CUDA_VISIBLE_DEVICES"] = ""
    else:
        env.pop("CUDA_VISIBLE_DEVICES", None)

    _proc = subprocess.Popen(
        [RUNTIME_PY, "api_v2.py", "-a", "127.0.0.1", "-p", str(port), "-c", yaml_path],
        cwd=PACKAGE_ROOT,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=env,
        creationflags=creation,
    )
    if _wait_ready(port):
        _loaded_sig = _sig(cfg)
    else:
        _loaded_sig = None


def _wait_ready(port, timeout=150):
    """等 api 端口起来（uvicorn 在模型加载完成后才绑定）。"""
    end = time.time() + timeout
    while time.time() < end:
        if _proc is not None and _proc.poll() is not None:
            return False
        if _tcp_ok(port):
            time.sleep(2)  # 端口刚绑，再给一点时间完成推理初始化
            return True
        time.sleep(1)
    return False


def _kill():
    global _proc, _loaded_sig
    if _proc is None:
        return
    try:
        if _proc.poll() is None:
            _proc.terminate()
            try:
                _proc.wait(timeout=5)
            except Exception:
                _proc.kill()
    except Exception:
        pass
    _proc = None
    _loaded_sig = None


def _ensure(cfg):
    # _loaded_sig 必须声明 global：下面 takeover 分支会赋值，漏了它整函数里就成了局部变量，
    # 第二次调用 alive 判定读它时会 UnboundLocalError → 误杀进程退回 edge。
    global _proc, _last_use, _reaper, _last_port, _loaded_sig
    port = int(cfg.get("port", 9880))
    _last_port = port
    alive = (_proc is not None and _proc.poll() is None
             and _tcp_ok(port) and _loaded_sig == _sig(cfg))
    if alive:
        _last_use = time.time()
        return _proc
    _kill()
    # 等旧进程彻底让出端口（切换 GPU/CPU 或换权重后重启时避免新进程 bind 失败）
    end = time.time() + 8
    while _tcp_ok(port) and time.time() < end:
        time.sleep(0.2)
    # 主程序重启后，上一实例拉起的 api_v2 可能还占着 9880 且仍在显存里；
    # 只有在 yaml 记录的目标设备与本次一致时才接管，设备不一致（例如刚切 GPU/CPU）先清掉再重起。
    if _tcp_ok(port):
        pid = _port_pid(port)
        want = str(cfg.get("device") or "cuda").strip().lower()
        have = _yaml_device(cfg.get("model_dir"))
        gpt, sovits, _ref = _weight_paths(cfg)
        have_w = _yaml_weights(cfg.get("model_dir"))
        same_w = bool(have_w) and all(
            os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))
            for a, b in zip(have_w, (gpt, sovits)))
        if pid and _pid_alive(pid) and have == want and same_w:
            _proc = _ExternalProc(pid)
            _loaded_sig = _sig(cfg)
            _last_use = time.time()
            if _reaper is None:
                _reaper = threading.Thread(target=_reap_loop, daemon=True)
                _reaper.start()
            return _proc
        # 端口上是旧档案的模型（设备或权重对不上）：结束它，按当前档案重起
        if pid and _pid_alive(pid):
            try:
                _kill_proc_pid(pid)
            except Exception:
                pass
            end = time.time() + 8
            while _tcp_ok(port) and time.time() < end:
                time.sleep(0.2)
    _spawn(cfg)
    _last_use = time.time()
    if _reaper is None:
        _reaper = threading.Thread(target=_reap_loop, daemon=True)
        _reaper.start()
    return _proc


def _reap_loop():
    """空闲到点就卸模型退进程 —— 你打游戏的时候，显存不吃着。"""
    while True:
        time.sleep(20)
        with _lock:
            if _proc is None or _proc.poll() is not None:
                return
            if time.time() - _last_use > IDLE_SEC:
                _kill()
                return


# ---------------------------------------------------------------- 对外接口
def _cache_key(text, cfg):
    gpt, sovits, ref = _weight_paths(cfg)
    raw = json.dumps([
        text, cfg.get("voice"), cfg.get("speed_factor"),
        cfg.get("text_lang"), cfg.get("prompt_lang"), ref,
        cfg.get("ref_text") or cfg.get("prompt_text") or "",
        gpt, sovits, cfg.get("version"),
        cfg.get("temperature"), cfg.get("top_k"), cfg.get("top_p"),
        cfg.get("repetition_penalty"), cfg.get("text_split_method"),
    ], ensure_ascii=False, sort_keys=True)
    return hashlib.md5(raw.encode("utf-8")).hexdigest()[:20]


def _cache_path(text, cfg):
    return os.path.join(VOICE_DIR, "sovits_%s.wav" % _cache_key(text, cfg))


def _http_tts(port, payload, timeout=180):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        "http://127.0.0.1:%d/tts" % int(port),
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _cfg_from_profile(profile):
    """档案 → SoVITS 运行配置；profile 缺省走默认模型目录与 config.json。
    设备按档案/设置页选择（cuda 显存优先，cpu 走处理器），环境变量 DFY_SOVITS_DEVICE 可强制覆盖。"""
    sv = (profile or {}).get("sovits") or {}
    model_dir = sv.get("model_dir") or MODEL_DIR
    cfg = _load_cfg(model_dir)
    cfg.update({k: v for k, v in sv.items() if v is not None})
    cfg["model_dir"] = model_dir
    device = os.environ.get("DFY_SOVITS_DEVICE") or sv.get("device") or cfg.get("device") or "cuda"
    device = str(device).strip().lower()
    if device.startswith("cuda"):
        device = "cuda"
    elif device != "cpu":
        device = "cuda"
    cfg["device"] = device
    cfg["is_half"] = bool(device == "cuda")
    return cfg


def say(text, profile=None, **over):
    """合成一句带档案音色的语音，返回 wav 路径；出错返回 "[...]"（和 tts_speak 契约一致）。"""
    text = _sanitize(text)
    if not text:
        return "[空文本]"
    text = text[:SAY_LIMIT]

    cfg = _cfg_from_profile(profile)
    cfg.update(over or {})
    gpt, sovits, ref = _weight_paths(cfg)
    if not (os.path.isfile(RUNTIME_PY) and os.path.isfile(gpt)
            and os.path.isfile(sovits) and os.path.isfile(ref)):
        return "[SoVITS 未就绪：缺运行时或模型/参考音频]"

    os.makedirs(VOICE_DIR, exist_ok=True)
    out = _cache_path(text, cfg)
    if os.path.exists(out) and os.path.getsize(out) > 0:
        _stats["calls"] += 1
        return out  # 同样的句子，直接复用，零等待

    with _lock:
        try:
            proc = _ensure(cfg)
            if proc is None or proc.poll() is not None:
                return "[SoVITS 进程未起来]"
            payload = {
                "text": text,
                "text_lang": cfg.get("text_lang", "zh"),
                "ref_audio_path": ref,
                "prompt_text": _sanitize(cfg.get("ref_text") or cfg.get("prompt_text") or ""),
                "prompt_lang": cfg.get("prompt_lang", "zh"),
                "top_k": int(cfg.get("top_k", 15)),
                "top_p": float(cfg.get("top_p", 1.0)),
                "temperature": float(cfg.get("temperature", 1.0)),
                "text_split_method": cfg.get("text_split_method", "cut5"),
                "batch_size": 1,
                "speed_factor": float(cfg.get("speed_factor", 1.0)),
                "seed": int(cfg.get("seed", -1)),
                "repetition_penalty": float(cfg.get("repetition_penalty", 1.35)),
                "media_type": "wav",
                "streaming_mode": 0,
                "parallel_infer": True,
            }
            t0 = time.time()
            data = _http_tts(cfg.get("port", 9880), payload)
            if not data:
                _kill()
                return "[SoVITS 合成无音频]"
            with open(out, "wb") as f:
                f.write(data)
            _stats["calls"] += 1
            _stats["last_ms"] = int((time.time() - t0) * 1000)
            _stats["miss_ms"] = _stats["last_ms"]
            return out
        except Exception as e:
            _kill()
            return "[SoVITS 语音失败: %s]" % e


def status(profile=None):
    alive = _proc is not None and _proc.poll() is None
    cfg = _cfg_from_profile(profile)
    gpt, sovits, ref = _weight_paths(cfg)
    return {
        "engine": "sovits",
        "ready": alive,
        "device": cfg.get("device", "cuda"),
        "is_half": bool(cfg.get("is_half", True)),
        "voice": cfg.get("voice", "Olivia Lin 林离"),
        "runtime_python": RUNTIME_PY,
        "model_dir": cfg.get("model_dir") or MODEL_DIR,
        "gpt": gpt,
        "sovits": sovits,
        "ref_audio": ref,
        "runtime_ok": os.path.isfile(RUNTIME_PY),
        "weights_ok": os.path.isfile(gpt) and os.path.isfile(sovits),
        "ref_ok": os.path.isfile(ref),
        "port": int(cfg.get("port", 9880)),
        "idle_sec": IDLE_SEC,
        "calls": _stats["calls"],
        "last_ms": _stats["last_ms"],
        "cache_files": len([f for f in os.listdir(VOICE_DIR) if f.endswith(".wav")])
        if os.path.isdir(VOICE_DIR) else 0,
    }


def warm(profile=None):
    """提前把模型载进显存（约 20 秒）。想让她"张口就来"就调它。"""
    with _lock:
        try:
            r = say("嗯。", profile=profile)
            return not (isinstance(r, str) and r.startswith("["))
        except Exception:
            _kill()
            return False


def ensure_loaded(profile=None):
    """只负责把 api_v2 进程按当前档案/设备拉起来并等它就绪（不合成、不走缓存）。

    给设置页/语音通话的「显存（GPU）/ 处理器（CPU）」按钮用：切完设备要真的
    把模型载起来并确认端口可用，才算切换成功，不能只是改一行配置。
    """
    cfg = _cfg_from_profile(profile)
    gpt, sovits, ref = _weight_paths(cfg)
    t0 = time.time()
    if not (os.path.isfile(RUNTIME_PY) and os.path.isfile(gpt)
            and os.path.isfile(sovits) and os.path.isfile(ref)):
        return {"ok": False, "error": "缺运行时或模型/参考音频", "device": cfg.get("device"),
                "model_dir": cfg.get("model_dir"), "ms": 0}
    with _lock:
        try:
            proc = _ensure(cfg)
            ok = proc is not None and proc.poll() is None
            err = "" if ok else "api_v2 进程未就绪"
        except Exception as e:
            _kill()
            ok = False
            err = str(e)
    res = {"ok": ok, "device": cfg.get("device"), "model_dir": cfg.get("model_dir"),
           "voice": cfg.get("voice"), "ms": int((time.time() - t0) * 1000),
           "pid": getattr(_proc, "pid", None)}
    if err:
        res["error"] = err
    return res


def stop():
    global _proc
    with _lock:
        had = _proc is not None and _proc.poll() is None
        if _proc is None and _tcp_ok(_last_port):
            pid = _port_pid(_last_port)
            if pid and _pid_alive(pid):
                _proc = _ExternalProc(pid)
                had = True
        _kill()
    return {"ok": True, "stopped": had}


def available(profile=None):
    cfg = _cfg_from_profile(profile)
    gpt, sovits, ref = _weight_paths(cfg)
    return (os.path.isfile(RUNTIME_PY) and os.path.isfile(gpt)
            and os.path.isfile(sovits) and os.path.isfile(ref))

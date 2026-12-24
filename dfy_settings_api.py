# -*- coding: utf-8 -*-
"""阶段 2b：设置 / 采样 / 上下文 / 云端配置 / 模型能力（从大肥鱼AI.py 机械搬运，行为不变）。"""
import json
import os
import sys
import time
import urllib.error
import urllib.request

import api_base
import llm_params
import dfy_paths as _paths

try:
    import dfy_llm as _dfy_llm
except Exception:
    _dfy_llm = None

base = os.path.dirname(os.path.abspath(__file__))
FROZEN = getattr(sys, "frozen", False)
DATA_DIR = _paths.ensure(_paths.data_dir())


def _settings_file():
    # exe 模式写 data\settings.json（与 Qt 版共用）；源码模式维持原路径
    return (os.path.join(DATA_DIR, "settings.json") if FROZEN
            else os.path.join(base, "ds图片", "settings.json"))


def _avatar_file():
    return (os.path.join(DATA_DIR, "user_avatar.jpg") if FROZEN
            else os.path.join(base, "ds图片", "user_avatar.jpg"))


def save_avatar(b64, filename):
    """Save base64 image to user_avatar.jpg"""
    try:
        import base64
        data = base64.b64decode(b64)
        if len(data) > 5*1024*1024:
            return "[error: file too large]"
        dest = _avatar_file()
        with open(dest, "wb") as f:
            f.write(data)
        if FROZEN:
            # exe 模式：同步写一份到解压目录，让网页端预览立即生效
            try:
                with open(os.path.join(base, "ds图片", "user_avatar.jpg"), "wb") as f2:
                    f2.write(data)
            except Exception:
                pass
        return dest
    except Exception as e:
        return "[error: " + str(e) + "]"


def save_setting(key, value):
    try:
        import json
        sp = _settings_file()
        data = {}
        if os.path.exists(sp):
            # utf-8-sig：文件被记事本/PowerShell 写过就可能带 BOM，用 utf-8 读会直接抛错
            try:
                raw = open(sp, encoding='utf-8-sig').read()
                data = json.JSONDecoder().raw_decode(raw.lstrip())[0]
            except Exception:
                data = {}      # 文件已经坏了就别在坏数据上继续写，整份重建
        data[key] = value
        # 先写同目录临时文件再 os.replace：主程序/网页端/桌宠/QQ 桥接是四个独立进程，
        # 直接往原文件 dump 会被并发写撕成"半截尾部重复"的坏 JSON（已经真实踩到过一次，
        # 结果模型悄悄退回默认、语音开关读成空值显示"语音关"）。
        tmp = sp + ".tmp"
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, sp)
        return "ok"
    except Exception as e:
        return str(e)


def load_setting(key):
    try:
        sp = _settings_file()
        if os.path.exists(sp):
            import json
            # 兼容带 BOM 的文件，否则 json 解析会失败、所有设置读出来都是空
            try:
                data = json.load(open(sp, encoding='utf-8-sig'))
            except Exception:
                # 文件被写坏（并发写撕出重复尾巴）时，取最前面那段完整 JSON，别让所有设置一起变空
                raw = open(sp, encoding='utf-8-sig').read()
                data = json.JSONDecoder().raw_decode(raw.lstrip())[0]
            return data.get(key, "")
        return ""
    except:
        return ""


def sampling_get():
    """四档采样温度（设置页读）。work 给 11437 中转用，其余三个给前端提示词模块用。"""
    try:
        import dfy_sampling_proxy as _sp
        return {"ok": True, "cfg": _sp.load_all(), "path": _sp._cfg_path()}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def sampling_save(cfg):
    """写 sampling.json。改完即时对下一次请求生效（中转每次现读）。"""
    try:
        import dfy_sampling_proxy as _sp
        d = cfg if isinstance(cfg, dict) else {}
        return _sp.save_all(d)
    except Exception as e:
        return {"ok": False, "error": str(e)}


def set_ctx_size(n):
    """前端"上下文用量"面板的拨杆：设置上下文窗口大小。

    同时做两件事：
      1. 写 settings.json（ctx_size）——重启后仍然保留；
      2. 运行时 apply_ctx() 改 llm_params.NUM_CTX——主对话和所有插件立刻统一生效，
         不用重启，也不会因为主对话/插件 num_ctx 不一致让 Ollama 反复重载模型。
    """
    import llm_params as _lp
    val = _lp.apply_ctx(n)
    try:
        save_setting("ctx_size", val)
    except Exception:
        pass
    return {"ok": True, "ctx": val}


def get_ctx_size():
    """读当前生效的上下文窗口大小。"""
    import llm_params as _lp
    return {"ok": True, "ctx": _lp.current_ctx()}


_MODEL_CAPS = {}


def _proxy_alive():
    import socket
    s = socket.socket()
    s.settimeout(0.6)
    try:
        s.connect(("127.0.0.1", 11435))
        return True
    except Exception:
        return False
    finally:
        s.close()


def cloud_config_get():
    c = api_base.config()
    c["api_key"] = "*" * 8 if c.get("api_key") else ""   # 不回显完整 key
    c["base"] = api_base.base()
    c["proxy_alive"] = _proxy_alive()
    c["models"] = api_base.cloud_models(c)
    c["mode"] = api_base.active_mode(c)
    c["local"] = api_base.local_block(c)
    # 本地实际档位与全局设置对齐：启动器切到哪一档（8090 /health 的 served），
    # 就把 local_model 落盘成同一档，设置页/主对话/工作模式/下次冷启动都按它走。
    try:
        _served = str(c["local"].get("served") or "").strip()
        _multi = bool(c["local"].get("multi"))
        _old_lm = str(c.get("local_model") or "").strip()
        _known = any(str(m.get("id") or "") == _served for m in (c.get("models") or [])
                     if isinstance(m, dict))
        # 路由模式（8090 一份配置多档）下 served 只是"当前热着的那一档"，
        # 不能拿它把用户选的 local_model 覆盖掉，否则在肥鱼里永远切不动。
        if _served and not _multi and _served != _old_lm and _known:
            api_base.save_config({"local_model": _served})
            c["local_model"] = _served
    except Exception:
        pass
    c["cloud"] = api_base.cloud_block(c)
    # 本地块 key 不回显全文（占位即可，界面只读端点/模型）
    if c["local"].get("key"):
        c["local"]["key"] = "*" * 8
    return c


def cloud_fetch_models(base_url="", api_key=""):
    """问厂商"这个 Key 能用哪些模型"。

    智谱是 /api/paas/v4/models，OpenAI 兼容那批是 /v1/models，形状一样。
    Key 可以从参数传（用户填了还没保存），也可以留空用配置里存着的。
    """
    base = (base_url or "").strip().rstrip("/")
    key = (api_key or "").strip()
    if not base:
        base = (api_base.config().get("base_url") or "").strip().rstrip("/")
    if not key:
        key = (api_base.config().get("api_key") or "").strip()
    if not base:
        return {"ok": False, "msg": "没填接口地址"}

    root = base
    for suffix in ("/chat/completions", "/completions"):
        if root.endswith(suffix):
            root = root[:-len(suffix)]
            break
    if not root.rstrip("/").split("/")[-1].startswith("v"):
        root += "/v1"
    url = root + "/models"

    headers = {"Accept": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    # 出公网这一跳：国内 API 直连，走配置里的代理就带上
    px = (api_base.config().get("proxy") or "").strip()
    if px:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": px, "https": px}))
    else:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        req = urllib.request.Request(url, headers=headers)
        with opener.open(req, timeout=25) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            body = e.read().decode("utf-8", errors="replace")
            j = json.loads(body)
            err = j.get("error") or {}
            msg = "%s %s" % (err.get("code"), err.get("message"))
        except Exception:
            msg = str(e)
        return {"ok": False, "msg": "厂商返回 %s：%s" % (e.code, msg[:200]), "url": url}
    except Exception as e:
        return {"ok": False, "msg": str(e)[:200], "url": url}

    items = []
    for it in (data.get("data") or []):
        if isinstance(it, dict):
            mid = str(it.get("id") or "").strip()
            if mid:
                items.append(mid)
    # 厂商的 /models 接口常常不列免费模型（智谱实测 12 个里一个免费的都没有），
    # 所以必须并上内置的免费目录，否则用户永远看不到那批模型。
    free = api_base.free_models_for(base)
    have = set(items)
    for f in free:
        if f["id"] not in have:
            items.append(f["id"])
    items = sorted(set(items))
    # 每个模型的"出厂猜测"：上下文窗口 / 单次输出上限。
    # 厂商的 /models 只给 id，前端拿到清单后总得给每个新模型填一套默认值，
    # 否则用户得一个一个查窗口——DSH 的模型目录就是这么把元数据带出去的。
    hints = {mid: api_base.model_hints(mid) for mid in items}
    return {"ok": True, "url": url, "models": items, "count": len(items),
            "hints": hints, "free": [f for f in free]}


def cloud_probe_model(model, base_url="", api_key="", proxy=""):
    """实测一个云端模型支持哪些能力（文本 / 思考链 / 看图 / 工具调用）。

    "增模型"以前要用户自己勾「看图/思考链」，勾错了厂商直接 400。
    这里真打三次极小请求来判定，判定结果回填到模型条目，前端显示"实测"徽标。
    """
    model = str(model or "").strip()
    if not model:
        return {"ok": False, "msg": "先填模型 id 再探测"}
    try:
        import cloud_proxy
        return cloud_proxy.probe_model(model, base_url, api_key, proxy)
    except Exception as e:
        return {"ok": False, "msg": "探测失败：%s" % str(e)[:200], "model": model}


def cloud_config_save(cfg_json):
    """设置页保存。开启云端时自动启动代理，关闭时不必停（无害，纯透传）。"""
    try:
        c = json.loads(cfg_json) if isinstance(cfg_json, str) else dict(cfg_json or {})
    except Exception as e:
        return {"ok": False, "msg": "配置格式不对：%s" % e}
    if c.get("api_key") == "*" * 8:
        c.pop("api_key")           # 页面没改 key
    # 嵌套 local 块拍平到顶层（端点 / 本地模型 / 本地 key）
    lb = c.get("local")
    if isinstance(lb, dict):
        if str(lb.get("endpoint") or "").strip():
            c["llamacpp_url"] = str(lb["endpoint"]).strip()
        if str(lb.get("model") or "").strip():
            c["local_model"] = str(lb["model"]).strip()
        if str(lb.get("key") or "").strip() and lb["key"] != "*" * 8:
            c["local_key"] = str(lb["key"]).strip()
    saved = api_base.save_config(c)
    # 云端直连厂家，不再依赖 11435 那层翻译；这里只报告"代理不再需要"，不再自动拉起。
    alive = True
    return {"ok": True, "enabled": saved.get("enabled"),
            "mode": api_base.active_mode(saved),
            "base": api_base.base(), "proxy_alive": alive,
            "msg": ("已开启云端（直连，不需要 11435）" if api_base.active_mode(saved) == "cloud"
                    else "已开启本地模型")
            if saved.get("enabled") else "已关闭，恢复纯本地"}


def api_cfg_get():
    """用户端 API 记忆（百炼：改写 / 向量 / 看图共用一份 key）。

    存 <DFY_DATA_DIR>/api_config.json，不跟源码走——重装、换目录都不用重填。
    key 只回显头尾，界面不拿到全文。
    """
    try:
        import dfy_apicfg
        return dfy_apicfg.masked()
    except Exception as e:
        return {"has_key": False, "error": str(e)}


def api_cfg_save(cfg_json):
    """设置页保存。空 key 视为「不修改」，不会把已存的抹掉。"""
    try:
        d = json.loads(cfg_json) if isinstance(cfg_json, str) else dict(cfg_json or {})
    except Exception as e:
        return {"ok": False, "msg": "配置格式不对：%s" % e}
    try:
        import dfy_apicfg
        dfy_apicfg.save(d)
        return {"ok": True, "cfg": dfy_apicfg.masked()}
    except Exception as e:
        return {"ok": False, "msg": str(e)}


def api_cfg_test():
    """测试这一份 key 是否真的能用：问 /models，顺手看三个模型在不在清单里。"""
    try:
        import dfy_apicfg
        k = dfy_apicfg.key()
        base = dfy_apicfg.base_url()
        c = dfy_apicfg.get()
    except Exception as e:
        return {"ok": False, "msg": str(e)}
    if not k:
        return {"ok": False, "msg": "还没存 key"}
    req = urllib.request.Request(base + "/models",
                                 headers={"Authorization": "Bearer " + k})
    try:
        d = json.loads(urllib.request.urlopen(req, timeout=20).read().decode("utf-8", "ignore"))
    except urllib.error.HTTPError as e:
        return {"ok": False, "msg": "厂商返回 %s（key 或地址不对）" % e.code}
    except Exception as e:
        return {"ok": False, "msg": str(e)[:200]}
    ids = [str(x.get("id") or "") for x in (d.get("data") or []) if isinstance(x, dict)]
    text_m = c.get("text_model")
    vis_m = c.get("vision_model")
    emb_m = c.get("embed_model")
    ok_map = {}
    for w in (text_m, vis_m):
        if w:
            ok_map[w] = w in ids
    # 向量模型一般不列在 /models 里（实测 text-embedding-v4 就不在），
    # 查清单会误判「不可用」。这里真打一次 1 条向量，几毫秒，比查清单准。
    if emb_m:
        try:
            _b = json.dumps({"model": emb_m, "input": ["ping"]}).encode("utf-8")
            _r = urllib.request.Request(
                base + "/embeddings", _b,
                {"Content-Type": "application/json", "Authorization": "Bearer " + k})
            _d = json.loads(urllib.request.urlopen(_r, timeout=15).read().decode("utf-8", "ignore"))
            ok_map[emb_m] = bool(_d.get("data"))
        except Exception:
            ok_map[emb_m] = False
    return {"ok": True, "count": len(ids), "models_ok": ok_map, "base": base}


def cloud_test():
    """从前端点「测试连接」：按当前主模型模式走完整链路发一句 hi。

    cloud → 代理转发云端；local → 代理把请求翻成 OpenAI 协议打到本机端点（8090）。
    """
    c = api_base.config()
    mode = api_base.active_mode(c)
    am = api_base.active_main(c)
    if mode == "local":
        h = api_base.local_health(c, timeout=2.0)
        if h is None:
            return {"ok": False, "msg": "本地服务 %s 没有响应。请先在「AI启动器」的 Basalt 页启动对应档位（端口 8090）。"
                    % api_base.llamacpp_url(c)}
        if h.get("loading") and not h.get("loaded"):
            pct = h.get("percent")
            return {"ok": False, "msg": "本地模型还在加载%s，等几秒再点测试。"
                    % (("（%s%%）" % pct) if pct is not None else "")}
        if not h.get("loaded"):
            return {"ok": False, "msg": "Basalt 服务已启动，但模型尚未加载完成。"}
        served = str(h.get("model") or "").strip()
        if served:
            am["model"] = served
    am["model"] = api_base.normalize_model(am.get("model"), c) or am.get("model")
    if not am.get("model"):
        return {"ok": False, "msg": "当前模式还没选模型"}
    body = llm_params.payload(am["model"],
                              [{"role": "user", "content": "hi"}],
                              stream=False, num_predict=8)
    try:
        if am["mode"] == "local" and api_base.local_backend(c) == "llamacpp" \
                and api_base.is_basalt_model(am["model"], c):
            _u = api_base.llamacpp_url(c).rstrip("/") + "/chat/completions"
        else:
            _u = api_base.chat_target(am["model"], c)[0]
        msg = _dfy_llm.chat_once(_u, body, timeout=120, opener=api_base.opener()) or {}
        reply = msg.get("content", "") or msg.get("thinking", "")
        return {"ok": True, "reply": reply[:120], "model": am["model"], "mode": am["mode"]}
    except urllib.error.HTTPError as e:
        # 上游已经把错误翻成人话的，直接从响应体里取，别只显示 "HTTP Error 502"
        try:
            j = json.loads(e.read().decode("utf-8", errors="replace"))
            msg = j.get("error") or str(e)
        except Exception:
            msg = str(e)
        return {"ok": False, "msg": str(msg)[:400]}
    except Exception as e:
        import socket as _sock
        import http.client as _hc
        tx = str(e)
        low = tx.lower()
        if isinstance(e, (_sock.timeout, TimeoutError)) or "timed out" in low:
            msg = ("本地模型 120 秒内没有返回（可能正在长生成或排队）。"
                   "稍后再试；如果一直不动，到 AI 启动器点「停止 Basalt」后重新拉起当前档位清空队列。"
                   if am["mode"] == "local" else tx[:300])
        elif am["mode"] == "local" and (isinstance(e, (_hc.RemoteDisconnected, ConnectionResetError, BrokenPipeError))
                                        or "remote end closed" in low or "connection aborted" in low
                                        or "10061" in low or "积极拒绝" in tx):
            msg = ("本机 Basalt 断开了连接（服务可能卡死或正在重启）。"
                   "请到 AI 启动器点「停止 Basalt」，再点当前档位重新拉起后重试。")
        else:
            msg = tx[:300]
        return {"ok": False, "msg": msg}


def model_caps(model=None):
    """查这个模型到底支不支持思考链——以 Ollama /api/show 返回的 capabilities 为准。

    为什么不靠名字猜：qwen3-vl、gpt-oss、deepseek-v3.1 这些新模型的命名跟不上正则，
    而猜错的后果很硬——给不支持的模型传 think=true，Ollama 直接 400，整轮对话发不出去。
    「不支持」也不代表不能用深度思考：那时只是没有独立的思考链，靠提示词约束。
    """
    try:
        m = str(model or "").strip()
        if not m:
            return {"ok": False, "error": "没指定模型"}
        if m in _MODEL_CAPS:
            return _MODEL_CAPS[m]
        req = urllib.request.Request(
            api_base.url("/api/show"),
            json.dumps({"model": m}).encode("utf-8"),
            {"Content-Type": "application/json"})
        d = json.loads(urllib.request.urlopen(req, timeout=10).read().decode("utf-8"))
        caps = d.get("capabilities") or []
        out = {"ok": True, "model": m, "caps": caps,
               "thinking": "thinking" in caps, "vision": "vision" in caps}
        _MODEL_CAPS[m] = out
        return out
    except Exception as e:
        return {"ok": False, "error": repr(e)}

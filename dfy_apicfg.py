# -*- coding: utf-8 -*-
"""用户端 API 记忆：key / 模型只存一份，放用户数据目录。

以前的毛病：百炼 key 在 search_config.json 里写了两遍（rewrite + embed），
截图转述又单独读一次。源码换目录、重装、给别人拷一份，都得重填；
而且明文 key 跟着源码走，容易误提交。

现在统一收到 <DFY_DATA_DIR>/api_config.json：
  * 用户填一次（或脚本写一次），之后改写 / 向量 / 截图转述都认这份
  * 程序每次现读，改完不用重启
  * 读不到就返回空，调用方各自退化成「没有这个能力」，不抛异常

优先级：search_config.json 里显式写了 key 就用它（老配置照样生效），
没写才回落到这里——所以这个文件是「默认值」，不是「覆盖」。
"""
import json
import os
import time

DEFAULTS = {
    "provider": "dashscope",
    "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
    "api_key": "",
    "text_model": "qwen3-vl-plus",      # Query 改写
    "embed_model": "text-embedding-v4",  # 语义重排
    "vision_model": "qwen3-vl-plus",     # 截图转述
    "updated": "",
}


def _data_dir():
    return os.environ.get("DFY_DATA_DIR") or r"G:\dafeiyu_v2\data"


def path():
    return os.path.join(_data_dir(), "api_config.json")


def get():
    """读用户端配置，缺的字段用默认值补齐。"""
    c = dict(DEFAULTS)
    try:
        with open(path(), "r", encoding="utf-8") as f:
            d = json.load(f) or {}
        if isinstance(d, dict):
            c.update(d)
    except Exception:
        pass
    return c


def save(patch, path_override=None):
    """写用户端配置。

    空 api_key 视为「不修改」——前端换渠道时会把 Key 框清空，
    照写就会把已存的 Key 抹掉，下次请求 401 更难查（和 api_base 一个规矩）。
    先写 .tmp 再 replace，避免断电/崩溃留下半个 JSON。
    """
    c = get()
    for k, v in (patch or {}).items():
        if k not in DEFAULTS or v is None:
            continue
        if k == "api_key" and not str(v).strip():
            continue
        c[k] = v
    c["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
    p = path_override or path()
    d = os.path.dirname(p)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(c, f, ensure_ascii=False, indent=2)
    os.replace(tmp, p)
    return c


def key():
    return str(get().get("api_key") or "").strip()


def base_url():
    return str(get().get("base_url") or DEFAULTS["base_url"]).strip().rstrip("/")


def masked():
    """给界面看的版本：key 只留长度和头尾，不回显全文。"""
    c = get()
    k = str(c.get("api_key") or "")
    c["api_key"] = ("%s…%s（%d 位）" % (k[:6], k[-4:], len(k))) if k else ""
    c["has_key"] = bool(k)
    c["path"] = path()
    return c
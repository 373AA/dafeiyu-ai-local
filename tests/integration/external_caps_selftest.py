# -*- coding: utf-8 -*-
"""外部能力配置自检：出图 Key 与聊天 Key 分离、数据目录配置优先。

不联网、不打印/不落真实密钥；只用临时目录里的假 Key。
"""
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, HERE)

tmp = tempfile.mkdtemp(prefix="dfy_ext_")
os.environ["DFY_DATA_DIR"] = tmp
os.environ.pop("DASHSCOPE_API_KEY", None)
passed = 0
failed = []


def chk(name, cond, extra=""):
    global passed
    if cond:
        passed += 1
    else:
        failed.append("%s %s" % (name, extra))


def write_cfg(d):
    with open(os.path.join(tmp, "cloud_config.json"), "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False)


try:
    import dfy_create as c

    # 1) 数据目录配置覆盖源码目录默认桩（源码桩 enabled=false、无 key）
    write_cfg({"base_url": "https://api.deepseek.com/v1", "api_key": "sk-chat-fake",
               "enabled": True})
    merged = c._cfg()
    chk("data_cfg_overrides_src_stub", merged.get("base_url") == "https://api.deepseek.com/v1",
        merged.get("base_url"))

    # 2) 别家聊天 Key 不会被当成出图 Key
    chk("deepseek_key_not_used_for_image", c._key() == "", repr(c._key()))

    # 3) 没 Key 时在发请求前就报清晰错误
    err = ""
    try:
        c._req("/services/aigc/text2image/image-synthesis")
    except Exception as e:
        err = str(e)
    chk("missing_key_error_before_network", "dashscope_api_key" in err or "DASHSCOPE_API_KEY" in err, err)

    # 4) 专用 dashscope_api_key 优先
    write_cfg({"base_url": "https://api.deepseek.com/v1", "api_key": "sk-chat-fake",
               "dashscope_api_key": "sk-dash-fake"})
    chk("dedicated_dashscope_key", c._key() == "sk-dash-fake", repr(c._key()))

    # 5) create_api_key 兼容名
    write_cfg({"base_url": "https://api.deepseek.com/v1", "api_key": "sk-chat-fake",
               "create_api_key": "sk-create-fake"})
    chk("create_api_key_alias", c._key() == "sk-create-fake", repr(c._key()))

    # 6) 环境变量兜底
    write_cfg({"base_url": "https://api.deepseek.com/v1", "api_key": "sk-chat-fake"})
    os.environ["DASHSCOPE_API_KEY"] = "sk-env-fake"
    chk("env_fallback", c._key() == "sk-env-fake", repr(c._key()))
    os.environ.pop("DASHSCOPE_API_KEY", None)

    # 7) 聊天本身走百炼时才复用 api_key
    write_cfg({"base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
               "api_key": "sk-bailian-chat"})
    chk("dashscope_chat_reuses_key", c._key() == "sk-bailian-chat", repr(c._key()))

    # 8) 其他地址（非 DeepSeek 也一样）不复用
    write_cfg({"base_url": "https://api.openai.com/v1", "api_key": "sk-openai-chat"})
    chk("other_chat_not_reused", c._key() == "", repr(c._key()))
finally:
    os.environ.pop("DASHSCOPE_API_KEY", None)
    try:
        shutil.rmtree(tmp, ignore_errors=True)
    except Exception:
        pass

print("external_caps_selftest: %d passed, %d failed" % (passed, len(failed)))
for f in failed:
    print("FAIL", f)
sys.exit(1 if failed else 0)
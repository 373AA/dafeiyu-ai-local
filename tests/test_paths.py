# -*- coding: utf-8 -*-
"""dfy_paths 的解析规则测试：三种情形各跑一遍，断言落点。直接跑即可。"""
import importlib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

bad = 0


def check(label, cond, extra=""):
    global bad
    print("  %-44s %s %s" % (label, "OK" if cond else "!! FAIL", extra))
    if not cond:
        bad += 1


def fresh(**env):
    """重载模块，返回干净的解析结果（环境和 frozen 都能改）。"""
    for k in ("DFY_DATA_DIR", "DFY_CACHE_DIR", "DFY_MODELS_DIR"):
        os.environ.pop(k, None)
    for k, v in env.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    import dfy_paths
    return importlib.reload(dfy_paths)


print("情形一：源码运行、没有环境变量")
m = fresh()
check("数据目录落在源码目录/data", m.data_dir().endswith(os.sep + "data") and not m.data_dir().startswith("D:"),
      m.data_dir())
check("缓存目录落在源码目录/cache", m.cache_dir().endswith(os.sep + "cache"), m.cache_dir())
check("设置文件在 ds图片 下", m.settings_file().endswith(os.path.join("ds图片", "settings.json")),
      m.settings_file())
check("不再出现 D:\\本地部署 兜底", "本地部署大肥鱼环境" not in m.data_dir())

print("\n情形二：部署脚本给了环境变量（现在线上就是这样）")
m = fresh(DFY_DATA_DIR=r"G:\dafeiyu_v2\data", DFY_CACHE_DIR=r"G:\dafeiyu_v2\cache")
check("数据目录听环境变量", m.data_dir() == os.path.abspath(r"G:\dafeiyu_v2\data"), m.data_dir())
check("缓存目录听环境变量", m.cache_dir() == os.path.abspath(r"G:\dafeiyu_v2\cache"), m.cache_dir())
check("记忆/聊天跟着数据目录走", m.memory_file().startswith(os.path.abspath(r"G:\dafeiyu_v2\data")),
      m.memory_file())
check("情绪文件在记忆旁边", os.path.dirname(m.mood_file()) == m.data_dir())
check("知识库在数据目录/library", m.kb_dir().endswith(os.path.join("data", "library")), m.kb_dir())

print("\n情形三：打包运行（模拟 sys.frozen）")
for k in ("DFY_DATA_DIR", "DFY_CACHE_DIR", "DFY_MODELS_DIR"):
    os.environ.pop(k, None)
import dfy_paths  # noqa: E402

dfy_paths.frozen = lambda: True
print("  %-44s %s" % ("frozen 时数据目录用 helper 同目录", "OK" if dfy_paths.data_dir().endswith("data") else "!! FAIL"))
print("  %-44s %s" % ("frozen 时设置文件进 data", "OK" if dfy_paths.settings_file() ==
                                              os.path.join(dfy_paths.data_dir(), "settings.json") else "!! FAIL"))

print("\n情形四：目录不存在时要能建出来")
m = fresh(DFY_DATA_DIR=r"G:\dafeiyu_v2\.tmp-pathtest", DFY_CACHE_DIR=r"G:\dafeiyu_v2\.tmp-pathtest\c")
p = m.ensure(m.data_dir())
check("ensure 建出目录", os.path.isdir(p), p)
try:
    os.rmdir(os.path.join(p, "c"))
    os.rmdir(p)
except OSError:
    pass

print("\n结果：%s" % ("全部通过" if bad == 0 else "%d 项失败" % bad))
sys.exit(0 if bad == 0 else 1)
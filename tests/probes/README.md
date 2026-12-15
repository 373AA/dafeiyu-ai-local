# 验收探针（tests/probes）

从 `大肥鱼AI.py` 搬出来的 68 个 `_run_*` 探针和 61 个 `_*_JS` 前端夹具，按主题分文件。

## 它们怎么跑

主文件只在探针触发块之前放一行装载语句：

```python
import dfy_probes as _dfy_probes
_dfy_probes.load(globals())
```

装载方式是把本目录的 `.py` 文件 `exec` 进**主模块的命名空间**，所以探针里可以直接用
主程序的 `os`、路径变量、业务函数、`_ui_push`、`window.evaluate_js`——和它们当初写在
主文件里时完全一样。

触发还是原来的环境变量门控，例如 `DFY_AGENTTEST=1`、`DFY_SELFTEST=1`，
调用点留在主文件里没动。

## 文件分工

| 文件 | 管什么 |
| --- | --- |
| `chat.py` | 真发消息：`agent_send`/`send` 全链路、流式、附件、历史裁剪、提示词组装 |
| `ui.py` | 界面渲染与对拍：innerHTML 逐字节比较、上下文面板、插件页、历史页 |
| `hub.py` | 插件市场 / 大肥鱼 Hub 的列表、详情、分页、切换 |
| `qq.py` | QQ 桥接：拉起、面板、群助手、空间 |
| `config.py` | 模型、设置面板、云端配置、语音、传输层 |
| `audit.py` | 工具审计、策略、自检、bug 修复回归 |

## 加新探针的规矩

1. 新探针**不要**写进 `大肥鱼AI.py`，直接写在这里，函数名仍用 `_run_xxx`。
2. 前端夹具用模块级常量，命名 `_XXX_JS`，和它的探针放同一个文件。
3. 触发用一个没被占用的环境变量，在 `大肥鱼AI.py` 的触发块区域加三行：
   ```python
   if os.environ.get("DFY_XXXTEST") == "1":
       _run_xxxtest()
   ```
4. 加完跑一下 `python dfy_probes.py check` 看有没有重名。

# archive —— 已下线但不删的旧实现

这个目录下的东西**不在任何启动链路里**，只作为「万一要回滚」的留档。

## 为什么放这里

2026-12-15 之前，大肥鱼有两套桌面前端：

| | pywebview 版 | Qt 版 |
|---|---|---|
| 入口 | `大肥鱼AI.py`（在根目录，**生产用**） | `archive/大肥鱼AI_Qt.py` |
| 界面 | 系统 WebView2 + HTML/JS | PySide6 原生控件 |
| 后端 | 自带全部业务函数 | 复用 `archive/dfy_core.py` |

两套实现让同一个功能写了两遍（实测 88 组同名函数，其中 55 组来自这里），
而且已经**漂移**：`_wb_chat_stream`（看截图说话）在两边用的视觉模型、token 预算、
思考开关全都不一样。用户确认不再使用 Qt 版，于是归档。

## 归档内容

- `大肥鱼AI_Qt.py`（2,058 行）—— Qt 前端主程序
- `dfy_core.py`（1,463 行）—— 供 Qt 用的后端核心，84% 是 `大肥鱼AI.py` 的副本
- `大肥鱼AI_Qt.spec` —— Qt 版的 PyInstaller 打包脚本

## 顺手做的三处解绑

1. `packaging/大肥鱼AI_install.spec` 的 `hidden` 里删掉 `'dfy_core'`（主程序不再 import 它）；
2. `README.md` 的文件清单与安装说明去掉 Qt 版两行；
3. `packaging/README.md` 的验证清单去掉 `dfy_core`。

## 如果哪天要把它捞回来

```powershell
cd E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local
git mv archive/大肥鱼AI_Qt.py .
git mv archive/dfy_core.py .
git mv archive/大肥鱼AI_Qt.spec .
```

然后恢复上面三处引用，并重跑 `python dfy_dup_check.py --update` 把重复实现基线调回去。
注意：`dfy_core.py` 里的业务逻辑已经落后主程序，捞回来之前得先同步——这正是当初该归档的原因。
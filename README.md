# 微信群聊导出助手

在 Windows 上勾选多个微信群，通过 USB 连接安卓手机，按顺序将聊天页面整理成 Excel、Markdown 和可核对的消息截图。群名和正文由本机 OCR 识别。

**适配范围**　当前按 **1156 × 2510** 竖屏、微信浅色模式、默认聊天背景和默认字号开发。首次使用建议选一个群、最近 2 屏，先核对发言人、顺序和文字。

![多群勾选与导出设置，示例使用虚构群名](docs/window.png)

## 快速开始

准备 Windows 10 或 11 x64、Python 3.12 x64、Windows 简体中文 OCR 组件以及 [Android SDK Platform-Tools](https://developer.android.com/tools/releases/platform-tools)。将 `adb.exe` 所在目录加入 PATH，或设置 `ANDROID_SDK_ROOT` 指向 SDK 根目录。

在 PowerShell 中进入仓库目录，依次运行以下命令。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe prepare_model.py
.\.venv\Scripts\python.exe main.py
```

首次安装依赖和准备模型需要联网。`prepare_model.py` 从 PyPI 获取固定版本的 RapidOCR 安装包，校验安装包和模型的 SHA-256，再将中文识别模型保存到本地。之后识别在本机完成。

### 打包成 Windows 程序

在安装依赖后运行以下命令。构建脚本会检查模型并调用 PyInstaller。

```powershell
.\build.ps1
```

生成的 `dist\WeChatGroupExporter.exe` 可双击启动。目标电脑仍需 ADB 和 Windows 简体中文 OCR。

## 导出群聊

自动搜索需要在手机上安装「群聊导出输入助手」。程序通过 USB 临时选用该输入法，在微信搜索框输入完整群名，随后恢复原输入法。也可以手动打开目标群，在电脑端单独勾选该群后导出。

1. 通过数据线连接一台安卓手机，解锁并允许 USB 调试。打开已登录的微信，回到消息列表。
2. 点击「检测连接」。每行输入一个完整群名，按 Ctrl + Enter 添加，勾选本次需要的群。
3. 选择「全部可加载记录」或「最近 N 屏」，确认保存位置，点击「开始导出」。程序会按清单顺序查找群聊、核对标题和人数，再从最新消息往前翻页。
4. 采集期间保持手机亮屏和微信在前台。打开聊天可能使未读消息变成已读。点击「停止并保存」可结束后续任务并整理当前群已经对齐的页面。
5. 点击「打开目录」。每次运行都会创建独立的时间戳目录，每个群都有自己的子目录。

| 文件 | 用途 |
| --- | --- |
| `聊天记录.xlsx` | 按微信时间分组、发言人和类型筛选，可点击「查看截图」核对识别结果。 |
| `聊天记录.md` | 按时间顺序阅读，包含对应图片的相对链接。 |
| `图片/` | 保存逐条裁剪的聊天画面。移动文档时请一同保留此目录。 |

## 采集边界与排查

- **范围**　程序依据可见聊天页面工作。连续三次向前滚动后画面保持原位时结束。微信加载情况、动态图片和界面变化都可能影响结果。时间沿用微信分组，图片、文件、视频和语音按可见画面记录。
- **同名或找不到群**　可手动打开目标群，确认群名和人数完整可见，收起键盘后单独重试。表情、特殊符号或被截断的群名可能影响 OCR。
- **翻页中断**　相邻屏幕通过重叠区域拼接。若重试后仍无法确认连续性，程序会保留已对齐的部分，并在结果中标记原因。重要记录请结合截图复核。
- **本地数据**　群名、勾选状态和保存位置保存在 `%LOCALAPPDATA%\WeChatGroupExport\groups.json`。仅导出你有权处理的聊天。提交问题时请使用虚构示例，避免上传群聊截图或个人信息。

## 本地测试

准备好模型后可在 Windows 上运行以下检查。测试使用合成聊天画面和模拟设备，不需要连接手机。

```powershell
.\.venv\Scripts\python.exe main.py --self-test
.\.venv\Scripts\python.exe tests\check_nav.py
.\.venv\Scripts\python.exe tests\check.py --report
.\.venv\Scripts\python.exe tests\check_window.py
```

这些检查覆盖标题核对、模拟切群、翻页拼接、连续重复消息、表格和截图链接，以及停止并保存。

## 许可与依赖

本项目原创代码采用 [MIT 许可证](LICENSE)。本项目由社区独立开发，与微信官方无隶属关系。

界面使用 [PySide6](https://pypi.org/project/PySide6-Essentials/)，截图识别使用 Windows OCR 和 [ONNX Runtime](https://onnxruntime.ai/)。中文识别模型来自 [RapidOCR 1.4.4](https://pypi.org/project/rapidocr-onnxruntime/1.4.4/) 中的 [PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR) PP-OCRv4。第三方软件、模型及构建工具各自遵循上游许可。

# 微信群聊导出助手

用 Mac 或 Windows 电脑通过 USB 连接一台已授权的安卓手机，从微信可见页面导出 Excel、Markdown 和对照截图。默认使用本地 OCR。

## macOS 快速开始

如果已有打包版本，直接打开 `dist/WeChatGroupExporter.app`。本机打包使用 Apple Silicon，应用仍需 ADB。支持从 PATH、Homebrew、`~/Library/Android/sdk/platform-tools`、ANDROID_HOME 和 ANDROID_SDK_ROOT 查找 ADB。

1. 用数据线连接安卓手机，解锁并允许 USB 调试。打开要测试的微信群，保持亮屏，收起键盘。使用浅色模式、默认聊天背景和默认字号。
2. 点「检测连接」，再点「仅导出当前屏」。不需要添加群名、装输入法或更换默认输入法。这个入口只读取一屏，不点击或翻页。它按标题中的群名、人数和工具栏检查页面。标题截断、联系人昵称以人数格式结尾等情况可能引起误判。
3. 点「打开目录」核对文件。默认目录是 `~/WeChatGroupExports`。Mac 端图形界面的群名清单保存在本机应用设置中。请只处理有权导出的内容，避免将保存目录设为云同步文件夹。
4. 批量导出选择「开始导出」，默认最近 2 屏。自动搜索需安装原项目的安卓输入助手，详见下文。批量流程会操作手机，可能使未读消息变为已读。

### 只导出当日聊天

勾选群聊，在「导出设置 → 每个群的采集范围」选「当日」，点击「开始导出」。助手按安卓手机的日期，从最新消息向前翻到「昨天」、星期或日期分隔处。每个群单独筛选，不受「最近」的屏数限制。

- 以聊天区居中的灰色时分（如 `08:16`）为当日标记，从首个可识别的标记起保留后续连续消息。状态栏、消息气泡里的时间和「昨天 17:35」下方至首个当日标记之前的消息均排除。
- 两种识别方式都先在本机筛选，华数预览和导出文件使用筛选后的内容。未识别到当日标记时跳过该群。若手机日期在采集时变化，请重新导出。
- 「仅导出当前屏」也遵循「当日」选项，但不会翻页。首个可见时间之前的消息可能属于同一天，需用「开始导出」向前查找。助手依赖微信可见的时间分隔，漏识、跨午夜连续发言或采集中断可能导致遗漏，重要记录请与手机核对。

### 查看导出历史

单屏或批量导出完成后，首页自动切到「导出历史」。每个群的每次导出单独列出，最近的排在最前。以前导出的聊天记录也可直接查看。列表按当前保存位置中的「聊天记录.xlsx」生成，切换目录或移走文件会改变列表。

客户使用群名。每张新工单的「需求提出人」取自直接提出该需求的消息，保留聊天页显示的群昵称。仅回复「收到」的人不会成为提出人。未显示昵称或来源不明确时显示「待核实」，可在工单中编辑。

点击群名，在软件中查看聊天记录，按发言人、时间或正文筛选。查看记录无需手机或 API Key。点「工单预览」可将这份记录带入待核对页面，单独导入或粘贴一份含日期、菜品、主食、辅食的完整菜单，可用「本地生成备餐工单」生成一张待核实工单。包含其他对话时，点「付费识别」才会调用华数。已生成的工单在「工单历史」中查看。

### 配置华数 API Key

1. 在「导出设置」右上方点「华数 API Key 设置」，粘贴从 [华数网关](https://token.wasu.cn/) 获取的独立密钥。配置时无需连接手机。
2. 「测试连接」只向 `https://token.wasu.cn/v1/models` 查询是否列出 `deepseek-v4.1-flash`。此操作不提交聊天截图，不验证余额或实际读图效果。
3. 点击「保存」将密钥明文写入当前用户的本地文件。Mac 路径为 `~/Library/Application Support/WeChatGroupExport/credentials/wasu.key`，目录权限为 700，文件权限为 600。Windows 路径为 `%LOCALAPPDATA%\WeChatGroupExport\credentials\wasu.key`，仅授权当前用户访问。密钥不会写入系统钥匙串。请勿共享这个文件或其备份。再次输入并保存即可替换，「清除」只删除这个应用的华数密钥。应用不会把密钥写入群名清单或导出文件。
4. 想快速试一屏时，在「聊天记录识别」中选择「华数 DeepSeek V4.1 Flash（付费）」，打开手机微信群后点「仅导出当前屏」。确认预览图后才会调用 `https://token.wasu.cn/v1/chat/completions`。预览页可输入仅使用一次的临时密钥，其优先级高于本地文件。没有保存密钥时可以通过环境变量 `WASU_API_KEY` 配置。不会读取或发送 DeepSeek 官方密钥。

### 选择聊天记录识别方式

在「导出设置 → 聊天记录识别」中选择引擎，适用于「仅导出当前屏」和「开始导出」。每次启动默认使用本地 OCR。批量导出按群依次完成截图采集、正文识别和文件生成，再进入下一个群。导出聊天记录不会自动提取工单。

- **本地 OCR（免费）**　在本机识别聊天内容，无需密钥，图片不上传。
- **华数 DeepSeek V4.1 Flash（付费）**　搜索群聊和翻页仍在本机完成。批量导出时，助手先去掉相邻屏幕重叠的区域，再按消息顺序拼成预览图。每个群单独确认，可翻看全部图片，确认前显示图片总数和最多请求次数。选「改用本地 OCR」或关闭本群预览后，本群不会上传。
- **费用与隐私**　每张确认的预览图最多请求一次，按华数 API 用量计费。图中可能包含头像、昵称及聊天内容，请只上传有权处理的内容。点击「停止并保存」会停止后续请求，已发出的请求仍可能计费。批量识别遇到错误时，本群不会自动重试，已经成功的结果保留，其余部分改用本地 OCR。

两种方式都生成 Excel、Markdown 和对照截图。华数识别结果标记为「请核对」，可点击截图链接查看对应的预览图。

**适配范围**　以 1156 × 2510 为参考布局，其他竖屏按比例转换。已用 720 × 1600、1080 × 2400、1156 × 2510 和 1440 × 3200 的合成画面测试。不同系统栏、微信版本、字体、密度和背景仍可能造成漏识别或翻页失败。请勿将合成测试等同于真机验证。

### 从源码启动和打包

在 Apple Silicon Mac 上使用 Python 3.12 和 Android SDK Platform-Tools。首次安装和下载模型需要联网。macOS 端使用 Apple Vision 核对群标题，默认使用本地 PP-OCRv4 模型识别正文。

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements-macos.txt
.venv/bin/python prepare_model.py
.venv/bin/python main.py
```

命令行默认只在本地读取一屏，退出码 0 表示识别到文字消息，2 表示已导出但没有识别到文字消息，1 表示失败。可用 `--output` 选择目标目录。

```bash
.venv/bin/python snapshot.py
```

只有明确传入 `--deepseek` 且已通过本地文件或 `WASU_API_KEY` 配置密钥时，命令行才会上传该屏聊天区。命令行没有图形预览，如需检查图片，使用图形界面。不要在命令参数里写密钥。

以下自检只使用合成内容和模拟响应。打包命令会运行成品自检。生成的应用用于本机运行，未做发行公证。

```bash
.venv/bin/python main.py --self-test
.venv/bin/python tests/check_nav.py
.venv/bin/python tests/check.py --report
.venv/bin/python tests/check_window.py
.venv/bin/python tests/check_snapshot.py
.venv/bin/python tests/check_deepseek.py
.venv/bin/python tests/check_key_settings.py
.venv/bin/python tests/check_key_file.py
.venv/bin/python -m unittest discover -s tests -p 'test_*.py'
.venv/bin/python main.py --test-order-preview
./build-macos.sh
```

![多群勾选与导出设置，示例使用虚构群名](docs/window.png)

## Windows 快速开始

准备 Windows 10 或 11 x64、Python 3.12 x64、Windows 简体中文 OCR 组件以及 [Android SDK Platform-Tools](https://developer.android.com/tools/releases/platform-tools)。将 `adb.exe` 所在目录加入 PATH，或设置 `ANDROID_SDK_ROOT` 指向 SDK 根目录。

测试包可以直接运行 `WeChatGroupExporter.exe`。在「导出设置」里打开「华数 API Key 设置」，输入自己的密钥即可测试连接、保存、更换和清除。打开本地历史不需要密钥或手机。Windows 版与 Mac 版的密钥分开保存在各自的电脑上。

从源码启动时，在 PowerShell 中进入仓库目录，依次运行以下命令。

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
3. 选择「全部记录」「当日」或「最近 N 屏」，确认保存位置，点击「开始导出」。程序会按清单顺序查找群聊、核对标题和人数，再从最新消息往前翻页。
4. 采集期间保持手机亮屏和微信在前台。打开聊天可能使未读消息变成已读。点击「停止并保存」可结束后续任务并整理当前群已经对齐的页面。
5. 点击「打开目录」。有导出结果时会创建独立的时间戳目录，每个群都有自己的子目录。

| 文件 | 用途 |
| --- | --- |
| `聊天记录.xlsx` | 按微信时间分组、发言人和类型筛选，可点击「查看截图」核对识别结果。 |
| `聊天记录.md` | 按时间顺序阅读，包含对应图片的相对链接。 |
| `图片/` | 保存逐条裁剪的聊天画面。移动文档时请一同保留此目录。 |

## 采集边界与排查

- **范围**　程序依据可见聊天页面工作。连续三次向前滚动后画面保持原位时结束。微信加载情况、动态图片和界面变化都可能影响结果。时间沿用微信分组，图片、文件、视频和语音按可见画面记录。
- **搜到群却无法导出**　请填聊天页顶部的完整群名，不含末尾人数。「群聊」搜索结果可能把长名称折叠为省略号。助手找到唯一匹配项后尝试打开。若电脑提示「请在手机上点开目标群」，请在 15 秒内手动点开并收起键盘。按清单导出时，聊天标题可以省略中间文字，也无需识别到人数。助手会比对可见的开头和结尾，使用清单中的完整群名保存。若进群后仍无法判断，请对照手机选择「是，继续导出」或「跳过此群」。确认期间不要切换聊天。
- **翻页中断**　助手会短距离滑动，等滚动停稳后用重叠区域拼接。屏数按采集画面计数，相邻两屏只保留一份重叠内容。遇到动态表情等局部变化时，助手会原地重试，利用稳定的画面定位，截图保留原图。请勿同时运行其他采集任务或手动滑动。若动态内容、加载延迟等导致重试后仍无法对齐，程序会保留连续部分并标明原因。重要记录请结合截图复核。
- **本地数据**　群名、勾选状态和保存位置保存在 `%LOCALAPPDATA%\WeChatGroupExport\groups.json`。仅导出你有权处理的聊天。提交问题时请使用虚构示例，避免上传群聊截图或个人信息。

## Windows 本地测试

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

界面使用 [PySide6](https://pypi.org/project/PySide6-Essentials/)，截图识别使用 Apple Vision 或 Windows OCR，以及 [ONNX Runtime](https://onnxruntime.ai/)。中文识别模型来自 [RapidOCR 1.4.4](https://pypi.org/project/rapidocr-onnxruntime/1.4.4/) 中的 [PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR) PP-OCRv4。第三方软件、模型及构建工具各自遵循上游许可。

## 可选的工单预览

点击右侧「工单预览」可以在没有连接手机的情况下导入聊天。首页左侧「工单历史」列出群名、时间、工单数量和待核实数量。点击一行在同一窗口打开详情，点击「返回」回到列表。详情中，左侧是聊天记录，右侧可以编辑、确认、撤销确认或删除工单。更改自动保存在本机，已确认工单修改后会重新变成待核实。不入库，不派单。

选「识别新对话」可粘贴对话或导入聊天记录表。核对客户群名和正文中的个人信息后，点击「付费识别」。华数模型仅接收消息、时间和发言人代号。查看和核对历史不会再次请求模型。未保存密钥时也可通过环境变量 `WASU_API_KEY` 配置工单识别。详见[工单核对与本地存储说明](work_orders/README.md)。

# 媒体文件管理器

个人本地媒体（图片、动图、音频、视频）管理工具。可使用独立桌面窗口或本机网页，支持桌面快捷浮球。数据库和媒体保存在便携目录，可整体复制到另一台电脑。

- 按发布者、平台、标签和智能集合检索，支持批量标注、收藏、备注及撤销/重做。
- 文件或文件夹导入、命名规则识别、内容指纹判重、相似图片人工去重。
- 详情预览与播放、混合媒体组、图片与动图组下拉/双页阅读、漫游时悬停播放动图、音频和视频，可切换为进入可见区域播放。
- 格式转换、提取音频、按标签导出 ZIP、配置备份、移除记录与恢复。

**第一次在 Windows 使用**，在仓库页点 **Code → Download ZIP**，将压缩包完整解压到可写的文件夹，然后双击 `启动桌面版.vbs` 或 `启动网页版.vbs`。如果弹窗提示缺少 Python 或组件，按[环境与安装](#环境与安装)操作一次，再双击原来的启动脚本。

## 文档入口

界面、手册与开发讨论中的专用名称见[项目词汇表](docs/glossary.md)。

| 文档 | 用途 |
| --- | --- |
| [操作手册](user-guide.md) | 完整网页/浮球操作、文件夹命名、备份恢复与常见问题 |
| [开发协作指南](AGENTS.md) | AI 与开发者的规则和模块导航 |
| [架构](docs/architecture.md) / [数据库](docs/database.md) / [界面流程](docs/ui.md) | 实现细节 |
| [测试说明](docs/testing.md) / [历史验收清单](docs/validation-checklist.md) | 验证命令、隔离方法和已有检查记录 |

## 一键启动

Windows 完成下方依赖安装后，双击 [启动桌面版.vbs](启动桌面版.vbs) 直接打开独立窗口。关闭主窗口时，由它启动的本地服务和浮球会一起退出。也可运行 `python app/main.py --desktop`。再次启动会唤回同一媒体库的桌面窗口。桌面窗口与网页版共用本地服务，操作说明见 [桌面窗口](user-guide.md#桌面窗口)。

Windows 用户完成首次环境安装后，双击根目录 [启动网页版.vbs](启动网页版.vbs)，程序会在浏览器中打开。脚本优先使用项目 `.venv`，否则尝试系统 Python；缺少 Python 或依赖时会弹窗提示。启动时会保留可见的运行终端。关闭网页只关闭页面；结束使用时在设置中“退出服务”，或在运行终端按Ctrl+C。关闭运行终端也会结束工具及它创建的媒体处理子进程。

Windows 启动脚本的快捷方式可在「属性 → 更改图标」中选用 [媒体管理器图标](app/src/web/static/app-icon.ico)。

## 环境与安装

在解压后能看到 `app` 和两个启动脚本的文件夹中打开 PowerShell。先运行 `python --version`。如果命令找不到、打开了 Microsoft Store，或显示的版本无法安装依赖，请从 [Python 官方 Windows 下载页](https://www.python.org/downloads/windows/)安装 64 位 Python 3.14，重新打开 PowerShell 后再检查版本。如果电脑上 `py -3.14 --version` 能显示版本，也可以在下面第一条命令中把 `python` 换成 `py -3.14`。

首次使用时运行下列命令，安装 [requirements.txt](app/requirements.txt) 中的 PySide6、Pillow 和 ImageHash。已有项目虚拟环境、只缺组件时，直接执行第二条：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r app/requirements.txt
```

安装完成后双击启动脚本。只需整理图片或标签时，上述依赖就足够了。需要视频预览或格式转换时，再安装 [FFmpeg](#可选工具与播放限制)。

若已有的虚拟环境提示 `No module named pip`，可用系统 pip 管理它：`python -m pip --python .venv install -r app/requirements.txt`。

已有可用 Python 环境时，也可直接安装依赖并运行：

```powershell
python -m pip install -r app/requirements.txt
python app/main.py
```

首次启动自动创建 `data/`。程序打开浏览器，仅监听 `127.0.0.1:8765`，适用于本机单用户。Chrome采集只需加载 `app/extension/`，打开工具网页后会自动发现并连接，无需填写地址或配对码。升级后在Chrome扩展页重新加载一次扩展。

## 启动与退出

| 命令 | 用途 |
| --- | --- |
| `python app/main.py` | 默认网页界面 |
| `python app/main.py --desktop` | 独立桌面窗口，复用当前媒体库 |
| `python app/main.py --desktop --demo --port 0` | 使用临时合成媒体预览桌面版 |
| `python app/main.py --port 8765` | 固定端口，便于收藏筛选网址 |
| `python app/main.py --no-browser --console` | 只启动服务，在终端查看地址 |
| `python app/main.py --demo --console` | 使用临时合成媒体预览，不访问真实媒体库 |
| `python app/main.py --no-floating` | 不启动桌面快捷浮球 |
| `python app/main.py --port 0` | 自动选择空闲端口；扩展从工具网页自动发现地址 |
| `python app/main.py --console` | 网页启动器使用的兼容参数 |

桌面启动器使用 Windows 的 pythonw 运行，只显示应用窗口。网页启动器保留终端，显示本地地址和退出提示。
关闭网页不会停止服务或任务，运行终端和浮球仍可见。设置“退出服务”或终端Ctrl+C会请求取消并等待当前文件处理后退出；直接关闭运行终端会结束工具及其媒体处理子进程，不影响Chrome。

## 目录与便携迁移

```text
项目根目录/
├── 启动网页版.vbs       # 打开浏览器和服务终端
├── 启动桌面版.vbs           # 直接打开独立桌面窗口
├── README.md               # 安装、启动和分发说明
├── user-guide.md           # 完整网页与浮球操作手册
├── AGENTS.md               # 开发规则入口
├── app/
│   ├── main.py             # 启动入口
│   ├── requirements.txt
│   ├── bin/                # 可选 ffmpeg / ffprobe
│   └── src/                # 数据核心、web/ 网页与服务、原生浮球
├── data/                   # 首次运行自动创建的用户数据
│   ├── media/              # 原媒体
│   ├── thumbs/             # 缩略图
│   ├── library.db          # SQLite 媒体、标签、发布者、简介、链接、图标及关系
│   └── settings.json       # 设置
├── docs/                   # 开发说明和维护记录
└── testProject/            # 隔离测试与检查工具
```

迁移自己的媒体库时，先退出程序，再复制 `app/`、`data/`、两个启动脚本、两份用户文档和 `LICENSE`。库内路径按数据目录相对保存。在目标电脑重新创建虚拟环境并安装依赖。给别人提供空白程序时，按下方“发布源码到 GitHub”操作。

配置 ZIP 不含原媒体，迁移或备份时必须另外保留 `data/media/`。配置覆盖与合并、回收站文件还原、记录恢复的完整步骤见 [操作手册](user-guide.md)。

在 `data/media/` 下，未分组的图片、动图、音频和视频分别存入 `image/`、`animation/`、`audio/` 和 `video/`，各自保留自定义子目录。组内作品集中在 `组/组名/`，网页的「组信息」会显示实际路径。升级后，启动时的后台路径检索会按此规则整理已登记的旧文件，也可在设置中手动运行「检索媒体路径」。

## 可选工具与播放限制

FFmpeg 是可选工具，源码版由用户按需安装。Windows 用户可从 [FFmpeg 下载页](https://ffmpeg.org/download.html)选择 Windows 构建，将解压后的 `ffmpeg.exe` 和 `ffprobe.exe` 放入本项目的 `app/bin/`。也可以把含有这两个程序的目录加入系统 `PATH`，再重新启动媒体管理器。程序优先使用 `app/bin/` 里的工具。

没有 ffmpeg 时仍可整理媒体，但视频缩略图、预览帧、音视频元数据提取和相关转换能力受限。网页播放取决于浏览器支持的编码，不支持时下载或转换；可下载原文件后使用其它播放器。

网页导入始终复制源文件，导入与网站采集均先进入独立编辑页；操作见手册。网页导出后需下载结果，待重试上传与临时导出在服务退出后清理。

## 打包与分发

### 发布源码到 GitHub

项目原创代码及文档采用 [MIT 许可证](LICENSE)，Chrome 扩展的下载包也附有该许可。PySide6、Pillow、ImageHash 和可选的 FFmpeg 各自适用上游许可证。

1. 在项目根目录初始化 Git。`.gitignore` 会排除个人 `data/`（含媒体、数据库和 AI 连接配置）、虚拟环境、测试临时文件、日志、任务记录、打包产物和本机安装的 FFmpeg 工具。
2. 第一次提交前运行 `git add --dry-run .` 预览文件，再用 `git add .` 暂存，并用 `git diff --cached --name-only` 核对清单。确认其中有 `LICENSE`、两个启动脚本和扩展图标，个人文件均已排除后再提交。
3. 如需单独提供源码 ZIP，在已核对的提交上运行 `git archive --format=zip --output=../mediaFilesManager-source.zip HEAD`。这份压缩包只包含该提交的文件。接收方安装 Python 依赖后启动程序，首次运行会创建自己的空库。

### 可选的 Windows 可执行程序

可选使用 PyInstaller 文件夹模式。以下命令在项目根目录的 PowerShell 中执行：

```powershell
python -m pip install pyinstaller
Push-Location app
python -m PyInstaller --noconfirm --windowed --name MediaFilesManager --icon "src/web/static/app-icon.ico" --add-data "src;src" --add-data "extension;extension" --paths . main.py
Pop-Location
```

将 `app/dist/MediaFilesManager/` 全部内容复制到空白交付目录的 `app/`，并将 `LICENSE`、`README.md` 和 `user-guide.md` 放在交付根目录。分发前核对随包第三方组件的许可证与声明。FFmpeg 由接收方按上面的步骤安装。首次运行会在 `app/` 旁创建 `data/`。

网页右上角的帮助问号打开[图文使用手册](app/src/web/static/guide.html)。分发时随网页静态资源保留 `guide-images/` 步骤图目录。完整文字参考见根目录 `user-guide.md`。Chrome 扩展需独立加载，要求 Chrome 116 及以上。分发前在另一目录验证网页资源、帮助和所需播放/转换功能；本文整理未重新验证打包产物。PyInstaller 产物较大，可按实际依赖评估排除未用 Qt 模块。

## 开发与验证

先按 [AGENTS.md](AGENTS.md)定位模块规则。检查使用临时数据库和合成媒体，不读取或修改真实 `data/`：

```powershell
python testProject/check_agent_docs.py
python testProject/run_all.py
```

按改动范围选择单项测试及环境排障步骤，见 [测试说明](docs/testing.md)。历史验收清单是已有实现的检查记录，不代表当前环境、真实媒体库、所有硬件或编码均已验证。

桌面窗口和浏览器共用编辑页。标签分类支持原位编辑、拖动排序和保存前对照。

Chrome 扩展支持 Pixiv 单图、多图、うごイラ，X 图片、动图、视频，Tenor 详情页 GIF，TikTok 视频和图集，哔哩哔哩 BV 视频和图文正文图片，以及 Rule34.xxx、Danbooru 单帖的图片、动图和视频。点击浮球或在目标作品页按 Shift+Alt+C 可自动获取整份作品，组合键可在设置中输入或录制。点击扩展图标可预览、按项获取及直接打开库内作品或待确认草稿。更新到扩展 1.11.1 后，重启工具，在 Chrome 中重新加载扩展并刷新作品页。详见 [采集适配](docs/capture-adapters.md)。

普通启动会核对指定端口上媒体管理器的协议、源码版本和媒体库位置。同一版本的同一普通库会复用已有服务。遇到其他便携目录、演示库或旧服务时，程序在新地址打开当前库，原页面可以继续使用。

同版本的普通库在数据目录的 `.service-<构建标识>` 文件上持有进程锁，并记录实际监听端口。因此首选端口被另一份库占用时，再次使用相同命令也能打开已运行的当前库。进程退出后操作系统释放锁。演示库使用自己的临时目录。

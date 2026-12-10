# 测试与隔离验证

## 命令与选择

`python testProject/test_review_workflows.py` 使用两个回环客户端复验同时保存、草稿领取、配置合并与导入重试，并检查恢复、导出、照片方向、动图时长和奇数尺寸视频。离屏浏览器测试另用同一浏览器配置的两个页面及两份独立浏览器配置，验证冲突提示、撤销、列表刷新和采集审核。

根目录使用当前Python或`.venv/Scripts/python.exe`运行独立脚本，无需pytest或npm。

| 范围 | 命令 |
| --- | --- |
| 两种 VBS 入口、桌面无控制台、窗口关闭释放端口、同库唤回、嵌套全屏恢复、主题滚动条、导入下载、帮助和 MP4 播放 | `python testProject/test_desktop.py`。使用临时项目副本和合成库，通过 FFmpeg 生成 H.264/AAC 短片。仅重拍操作图时将 `MFM_DESKTOP_GUIDE_DIR` 设为手册配图目录。 |
| 全部回归 | `python testProject/run_all.py` |
| 组的磁盘目录、旧库整理、占用回滚、归档恢复、配置及分组 ZIP | `python testProject/test_group_folders.py`，仅使用临时目录 |
| HTTP、上传、权限、媒体流、组、任务 | `python testProject/test_web.py` |
| 媒体存储策略、NTFS 实际按需读取、数据库检查缓存及后台切换/重试 | `python testProject/test_media_storage.py`、`python testProject/test_storage_db.py`、`python testProject/test_storage_workflow.py`；原生压缩实测需要支持的 Windows NTFS 临时卷 |
| 有损存储编码、启用确认和库内文件替换 | `python testProject/test_lossy_storage.py` 验证编解码，`test_storage_workflow.py` 验证后台处理，`test_web.py` 验证下载、Range 与 ZIP，`test_web_ui.py` 验证确认弹窗，`test_regressions.py` 验证配置恢复不会自动启用 |
| 编辑事务、采集临时区、认证/WebSocket、配置链接/头像 | `python testProject/test_editor.py` |
| 同类名称、全局标签删除、手动/继承合并、集合/恢复引用、规则配置迁移 | `python testProject/test_tag_aliases.py` |
| 多图顺序/分组、动图像素/时序、X 字段与原图校验、Tenor GIF、TikTok 活动作品和图集、哔哩哔哩正文原图及分 P 音画合并、Rule34.xxx 单帖、Danbooru 原件及逐帧动图时序、采集适配器合成响应 | `python testProject/test_capture.py`（适配器脚本需已有Node） |
| 自动发现、端口变更、失败诊断、浮球坐标、实际进程退出 | `python testProject/test_connection.py` |
| 日志脱敏、轮转、保留/清除、写盘失败与事件大小 | `python testProject/test_diagnostics.py` |
| 实际网页、原位编辑、差异确认、拖动分类、返回选择与草稿保护 | `python testProject/test_web_ui.py` |
| 组卡片0–4项自适应、输入法组词期间节点/焦点/光标保留、两处显式标签合并与取消、多选合并至已有/新标签、模态弹层真实鼠标搜索、组编辑跨页草稿与成员定位 | 同上，使用合成图片与 composition 事件；输入法系统候选窗仍需真实浏览器人工确认 |
| 问号提示的真实悬停/点击、键盘聚焦/Esc、模态清理、窄屏定位及不误触相邻功能 | `python testProject/test_web_ui.py` 中的 help 测试 |
| 使用手册的直达条目、站内搜索、浏览器前进后退、窄屏及步骤图翻页 | `python testProject/test_web_ui.py -k cookbook`。静态入口、截图格式和目录边界使用 `python testProject/test_web.py -k guide` |
| 原图缩放、漫游悬停和可见两种模式下的动图、音视频播放与释放、首屏缩略图及预览请求、跨页筛选与分页、侧栏占用和设置维护状态 | `python testProject/test_web_ui.py`。图标按当前链接计数、只重试失败网站、旧链接迁移与缺失缩略图修复见 `python testProject/test_editor.py` |
| 作者别名合并、来源上下文、配置及迁移 | `python testProject/test_author_aliases.py` |
| 作者/平台及命名导入 | `python testProject/test_author_import_features.py`、`python testProject/test_authors.py` |
| 恢复、配置回滚、指纹、筛选、转换 | `python testProject/test_management_workflow.py`、`python testProject/test_config.py`、`python testProject/test_regressions.py` |
| 指令层级、本地引用/标题锚点、按需读取路由 | `python testProject/check_agent_docs.py`（独立标准库检查，不导入应用） |
| Python语法 | `python -m compileall -q app testProject` |

## 夹具与清理

`test_group_folders.py` 同时验证独立图片、动图、音频和视频的入库、路径迁移、分组进出、冲突重试、旧配置合并与 ZIP。仅重制手册图时设置 `MFM_VISUAL_GUIDE_DIR` 为图片输出目录，运行 `python testProject/test_group_folders.py -k visual_folder_guide_example`，截取临时库整理前后的目录树。

`test_web_ui.py -k group_info_shows_real_disk_directory` 检查网页组信息与库内实际文件。仅重新制作手册图时设置 `MFM_GROUP_GUIDE_DIR` 为图片输出目录，`MFM_GUIDE_BROWSER` 为本机 Chrome 或 Edge 可执行文件路径；使用已有 Node、一次性浏览器配置和隔离的文件列表。

应用模块访问数据前先import test_support，将所有paths和设置缓存重定向到临时目录。仅给Database临时路径不足以隔离。媒体即时合成，不复制或枚举真实data。关闭线程、HTTP、浏览器资料和数据库后清理临时目录。
UI使用随PySide6安装的QtWebEngine离屏Chromium，QApplication创建前设置QT_QPA_PLATFORM=offscreen。浏览器确认默认拒绝，用合成图片和隔离HTTP测试。GPU回退日志不代表行为检查失败。
截图仅使用合成媒体，双主题、窄屏验证须区分真实Chrome设备。桌面窗口使用 test_desktop.py 验证。离屏回归覆盖窗口状态和内容，Windows 显示过渡的耗时应在原生窗口测量。

AI 连接与协议验证运行 `python testProject/test_ai.py`。使用合成密钥、五种协议响应与本机临时 HTTP 服务检查 Responses 优先、针对接口不兼容的单次回退、旧配置及测试状态。浏览器回归使用 `python testProject/test_web_ui.py -k ai_`，覆盖四种可选格式、多页目录逐模型图文及文字测试、失败隔离、无需填写模型的保存、错误弹窗、逐连接圆点、刷新与编辑草稿，采集别名另用 `-k capture_alias_review`。生成 AI 手册配图时设置 `MFM_AI_GUIDE_DIR` 与 `MFM_GUIDE_BROWSER`，运行 `test_ai_settings_and_review_workflow` 用例，以临时 Chrome 配置截取设置与审核区。仅重拍连接设置和标签模型选择时，设置 MFM_CONNECTION_GUIDE_DIR 和 MFM_GUIDE_BROWSER 并运行同一用例及 test_ai_tag_manager_organizes_without_media。采集手册的七站检索使用 test_capture_guide_lists_each_site_and_searches_media_formats 检查。`test_editor.py` 验证重复导入只应用明确接受的标签增减。

沉浸画廊使用 `python testProject/test_web_ui.py -k gallery` 验证合成视频的静态预览、悬停播放与释放、瀑布流跨批、失败重试和返回位置。设置 `MFM_GALLERY_GUIDE_DIR` 与 `MFM_GUIDE_BROWSER` 后可用合成视频重拍对应网页手册图。

`python testProject/test_web_ui.py -k roam_reader_rotation` 验证逐件查看器的左右旋转、窄屏适配、大图缩放和视频进度。设置 `MFM_ROTATION_GUIDE_DIR` 和 `MFM_GUIDE_BROWSER` 可用横置的合成灯塔视频重拍旋转前后的操作图。

`python testProject/test_web.py -k reveal_file` 检查文件定位的请求认证、库内路径与缺失处理，也检查组目录直接打开的行为。用 `python testProject/test_web_ui.py -k detail_reveals_current_file` 与 `-k group_info_shows_real_disk_directory` 验证详情入口和未保存备注。重拍单个媒体详情图时设置 `MFM_LAYOUT_GUIDE_DIR`，重拍组详情图时设置 `MFM_REVEAL_GUIDE_DIR` 和 `MFM_GUIDE_BROWSER`。资源管理器图用临时文件打开后核对选中项，并裁取文件列表。

多批导入使用 `python testProject/test_web_ui.py -k batch_modifier_progress` 验证批次选择、成员进度及全部保存和取消。设置 `MFM_IMPORT_GUIDE_DIR` 可用合成导入重拍三张操作图。

`test_capture.py -k capture_opens_editor_only` 验证首批、后续批次及后台完成查询。`-k extension_adapter_fixtures` 同时演练扩展激活工具标签页和在原网页提示的两条路径。`test_web_ui.py -k later_capture_stays` 检查后续批次保留当前路由和待处理入口，设置 `MFM_LAYOUT_GUIDE_DIR` 可重拍工具页截图，另设 `MFM_CAPTURE_NOTICE_GUIDE_DIR` 和 `MFM_GUIDE_BROWSER` 可重拍原网页提示图。

`test_web_ui.py -k import_tag_conflicts` 用三批合成媒体检查相同分类自动沿用、冲突来源、返回草稿和逐项选择。`-k import_reviews_colliding_name` 检查名称被占用和新增的合并对象。`test_editor.py -k import_tag_versions` 检查排队期间标签再次修改或删除。重拍冲突选择配图时设置 `MFM_CONFLICT_GUIDE_DIR` 和 `MFM_GUIDE_BROWSER`，待审核计数配图使用前述批次进度用例及 `MFM_LAYOUT_GUIDE_DIR`。

时间漫游使用 `python testProject/test_web_ui.py -k timeline_scrolls` 验证跨月滚动、最早作品、月份筛选和末尾页脚。设置 `MFM_TIMELINE_GUIDE_DIR` 与 `MFM_GUIDE_BROWSER` 可用合成图片重拍手册中的时间漫游步骤。

## 验证边界

`python testProject/test_ai.py` 核对公共前缀、编号回复、缓存额度与重开、并发复用、协议回退和各服务的 token 字段。`python testProject/test_editor.py -k ai_` 检查有效输入变更与失败重试。`python testProject/test_web_ui.py -k ai_resume_usage_and_refresh` 在两件合成作品上停止、继续、拒绝和强制重算；设置 `MFM_AI_USAGE_GUIDE_DIR` 和 `MFM_GUIDE_BROWSER` 可重拍手册配图。合成响应只验证统计方式，实际缓存命中与费用需查看所选服务的用量。

`python testProject/test_web_ui.py -k ai_library -k ai_tag_manager_organizes` 用临时模型响应验证独立打标页的多页组、混选、跨页勾选、预览与建议同步、批量审核、保存和放弃，以及标签页仅勾选部分变更。设置 `MFM_GUIDE_BROWSER` 及 `MFM_LIBRARY_AI_GUIDE_DIR`、`MFM_TAG_ORGANIZE_GUIDE_DIR` 可分别重拍对应手册图。

`python testProject/test_web_ui.py -k ai_taxonomy` 从标签页进入编辑页，使用模拟模型验证自定义分类配色、双向同类名称、分类建议的取消、编辑和保存。设置 `MFM_AI_TAXONOMY_GUIDE_DIR` 和 `MFM_GUIDE_BROWSER` 可生成对应的四张 Chrome 截图。

`test_web_ui.py -k ai_import_classifies -k ai_whole_library -k ai_tag_manager -k ai_review_window -k disabled_action` 验证采集草稿标签分类、全库单次文本请求、主页面内的实时更新、分栏宽度、跨页审核与通知、写入保护及禁用按钮原因。设置 `MFM_DRAFT_TAG_GUIDE_DIR` 或 `MFM_TAG_ORGANIZE_GUIDE_DIR` 并指定 `MFM_GUIDE_BROWSER`，分别重拍草稿分类或整理范围、双栏审核截图。`test_tag_aliases.py -k reviewed_split` 验证拆分保留原关联及同名冲突整体回滚。

`python testProject/test_web_ui.py -k editor_tag_rename -k editor_tag_settings_scrolls` 验证共享标签改名、取消、名称冲突和只显示名称的选择列表。设置 `MFM_TAG_RENAME_GUIDE_DIR` 与 `MFM_GUIDE_BROWSER` 可重拍标签设置及重命名的操作截图。

测试不读取真实库，不代表已验证真实万级库、所有编解码器、当前用户Chrome扩展权限或Pixiv登录资源。Pixiv适配还需在用户加载扩展后进行实际作品验收；扩展JS语法可用node --check检查，结构化元数据转换可用合成网页响应验证。
演示使用`python app/main.py --demo --console --port 0`，不访问真实媒体库且不创建浮球。受限环境需允许本机套接字。默认临时目录不可写时使用项目专用.test_tmp，不改用真实data。

`test_connection.py`以合成凭据/页面检查自动连接边界，并用Node中的Chrome/WebSocket接口替身验证扩展发现与重连；Windows作业测试仅启动并终止本测试创建的休眠进程。退出测试运行临时演示服务，保持扩展WebSocket连接后请求退出，验证服务确实退出。均不访问真实库。

用 `python testProject/test_web_ui.py -k capture_shortcut` 验证作品页按键与设置录制、输入和保存，设置 `MFM_LAYOUT_GUIDE_DIR` 可生成浮球与快捷键手册图。

连接回归使用旧健康接口、两个临时便携目录和演示库，验证普通启动只复用同一库的当前版本，另测 CP1252 输出管道下的帮助和启动退出。采集和连接的 JS 回归会按 PATH 顺序查找能返回版本号的 Node，跳过未配置运行时的代理。扩展替身还覆盖旧页面和 Chrome 注入被拒的提示。

采集适配器使用test_capture_adapters.mjs的合成元数据覆盖Pixiv单图/多图/うごイラ和X图片/动图/视频、原图/最高MP4、主帖身份、发布时间和混合类型顺序，不读取真实浏览器。1.5.0额外验证旧版评论参数不会重新启用采集，新媒体不保存评论；旧JSON仍可撤销/归档/备份，旧设置键被忽略。

网页测试覆盖分类背景颜色、浅深主题和选中状态的实际文字对比度（12种底色、3类控件，至少4.5:1）、没有独立色点、颜色保存确认/CSP兼容、输入焦点与弹层滚动、复制多语言标签、上传时间和日志。评论区域与开关在详情/编辑/组阅读/设置中均不可见，三种媒体采集仍可用。日志的隔离、脱敏、轮转与清除由独立日志测试验证。

数据库及采集回归覆盖时间时区、旧值NULL、无效日期回滚、撤销/归档/配置合并、组与同源重复补空不覆盖；合成验证不代表已完成登录站点或特定网络验收。

扩展作品面板用 test_capture.py 的 work_status、rule34_artist 和 test_web_ui.py 的 extension_work_panel 用例验证。设置 MFM_LAYOUT_GUIDE_DIR 可重拍扩展面板及多作者手册图，测试均使用合成作品。

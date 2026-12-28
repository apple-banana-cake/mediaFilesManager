# 测试与隔离验证

## 命令与选择

标签拼音与首字母运行 `python testProject/test_web.py -k tag_spelling -k word_search -k visual_library_examples` 和 `python testProject/test_web_ui.py -k tag_spelling -k quick_tags -k phone_choices -k mobile_pairing -k editor_tag_settings_scrolls`。核对原名与同类名称、组合词排除、组、工具选图、标签管理、编辑草稿、快捷键、窄屏触摸和手机保存范围。单独运行界面用例 `-k tag_spelling` 并设置临时 `MFM_LAYOUT_GUIDE_DIR` 可重拍 tagSearch。

缩略图与翻页运行 `python testProject/test_web.py -k local_read_reuse -k cache_revalidation -k ranges_head -k http_security` 及 `python testProject/test_web_ui.py -k grid_visible_priority -k media_pagination_dots -k library_cards_keep -k roaming_paints_existing -k phone_tools`，核对连接复用后的权限、退出、可见图优先、预加载取消和返回复用。

漫游发现验证运行 `python testProject/test_web.py -k roam`、`python testProject/test_mobile.py -k separate_authority` 和 `python testProject/test_web_ui.py -k roam_discovery -k roam_modes_search_history -k roam_overview_sparse -k roam_jump_and_favorites`。覆盖跨月抽样、历史开关与清空、范围、去重、偏好、相似延伸、手机和逐件浏览。单独执行 UI 的 `-k roam_discovery` 并设置临时 `MFM_LAYOUT_GUIDE_DIR` 可重拍 discovery。

多词搜索验证运行 `python testProject/test_web.py -k combined_search -k word_search -k media_content_search -k roam`、`python testProject/test_web_ui.py -k live_search_ime -k search_keeps_focus -k word_search -k media_content_search -k roam_search_matches`。覆盖同类名称、发布者别名、精确优先、组内排除、越界分页、输入法、取消旧请求、无结果调整和手机显示。单独运行 `-k word_search` 并设置临时 `MFM_LAYOUT_GUIDE_DIR` 可生成 wordSearch 图。

灵感板运行 `python testProject/test_web.py -k inspiration_board`、`python testProject/test_mobile.py -k separate_authority`、`python testProject/test_web_ui.py -k board_layout_crop -k phone_tools`。验证位置和数量约束、跨设备并发、重映射、拖动、局部取景及未保存保护。

视觉检索与主题展运行 `python testProject/test_web.py -k visual_` 及 `python testProject/test_web_ui.py -k visual_local_search -k page_keys_on_theme -k phone_tools`，检查标签别名、无文字样例、冷暖色与构图、持久缓存、后台补建、坏缓存回退、批量比对与逐项结果、超出缓存容量的连续扫描、缩略图更新、四种展览及逐件查看。

跨设备与视频标记运行 `python testProject/test_web.py -k shared_reading`、`python testProject/test_web_ui.py -k shared_reading_exact -k video_marks_seek -k group_reading -k roam_resume`。覆盖组内改序定位、独立浏览器模拟手机、视频跳转与标记归档合并。

整理中心与来源运行 `python testProject/test_web.py -k organize_later -k workshop`，界面运行 `python testProject/test_web_ui.py -k organize_later_history -k habits_opt_in -k phone_tools -k workshop`。核对工具链导入、配置重映射、权限、建议开关、编辑与草稿隔离。

图片查重运行 `python testProject/test_regressions.py -k similar_`，验证批量比较和原算法的分组顺序、跨块关联、兼容回退、密集图集和中途取消。

版本关系运行 `python testProject/test_web.py -k version_family`、`python testProject/test_web_ui.py -k version_comparison -k tools_similar -k pixel_review` 和手机 separate_authority。覆盖归档恢复、配置重映射、主版本、忽略恢复、移除前核对与窄屏。

导入批次合并和快速打标运行 `python testProject/test_ai.py`、`python testProject/test_editor.py -k ai_`、`python testProject/test_mobile.py -k bidirectional_handoff` 和 `python testProject/test_web_ui.py -k quick_tags -k ai_import_stream -k batch_modifier_progress -k multi_import_workspace -k suspended_batches_accept`。合成模型分段返回，检查预估不出网、图片限额、容量拆分、协议回退计数、限流停止、编号、漏答、中断、复用、先保存已完成批次和左侧合计。离屏浏览器检查 F2、组词、方向键、增减、保存、从标签页进入及窄屏触摸。将 MFM_LAYOUT_GUIDE_DIR 指向临时目录可重拍 quickTags、batchCapacity 和 importStream 图片。真实模型容量、计费、系统输入法和 Android 软键盘仍需实机核对。

手机分享和视频封面运行 `python testProject/test_web_ui.py -k phone_share -k mobile_pairing -k roam_reader_rotation -k cookbook_search`，验证单件、整组、空组、离线跨页、视频封面和手册。设置 `MFM_TEST_JAVA=1` 后运行 `python testProject/test_mobile.py -k android_transport`，使用临时库、配对服务与 JDK 核对文件内容、ZIP 顺序与命名、过期、越界、缺件、组变化和取消清理。真机另验系统分享面板、接收应用能否只读打开文件、取消和断网重试。

连续处理与参数方案还需运行 `python testProject/test_web_ui.py -k workshop_flow` 和 `python testProject/test_mobile.py -k phone_tools`，覆盖展开组、上一步的结果、跨设备隔离、取色找图、拼接裁剪、参数复用、窄屏和返回位置。设置临时 MFM_LAYOUT_GUIDE_DIR 可重拍 toolFlow 和 toolPresets。

电脑工具运行 `python testProject/test_web.py -k workshop`，覆盖输入边界、后台取消、分页、组图核对、图片与音视频输出和导出。运行 `python testProject/test_web_ui.py -k workshop -k tools_similar` 验证网页提交、跨工具入口、窄屏、任务结果、拖放粘贴和副本导入。音视频需要本机 FFmpeg、ffprobe。仅重拍手册时，将 MFM_LAYOUT_GUIDE_DIR 指向配图目录并单独运行 `-k workshop_media`。手机访问权限运行 `python testProject/test_mobile.py -k separate_authority`。

工具页、找来源和查重入口使用 `python testProject/test_web_ui.py -k tools_similar -k smart_storage_preview -k source_search -k task_failure_details -k cookbook_search`。查重的分页和失效记录使用 `python testProject/test_web.py -k duplicate_tools`，旧版相似比较算法用 `python testProject/test_regressions.py -k similar_groups`，手机访问范围用 `python testProject/test_mobile.py -k separate_authority`。

Android 接入使用 `python testProject/test_mobile.py`，其中 `-k paired_android_update` 覆盖更新鉴权、缺包、替换、错误包和撤销设备，`-k phone_tools` 验证混合输入、跨设备拒绝、像素查重与副本草稿。电脑回环直连用 `python testProject/test_connection.py -k loopback_health`。设置 `MFM_TEST_JAVA=1` 后还会用构建所用的 JDK 和 SDK 运行 APK 的 Java TLS 代码，在拒绝代理查询的环境中连接临时回环服务。界面使用 `python testProject/test_web_ui.py -k phone_tools_and_touch -k phone_choices -k phone_update_on_connect -k mobile_pairing -k mobile_smart_storage -k pc_handoff`，验证全部工具窄屏入口、长按和滑动、比较与裁剪、离线跨页和搜索回车，模拟键盘改变窗口高度、中文组词、点击筛选选项和弹窗内分类建议，模拟版本提示、拒绝安装权限、授权返回、同版与旧版、选择器和手机存储响应，设置 `MFM_LAYOUT_GUIDE_DIR` 可重拍手机和交接步骤图。扩展模拟分享、重复和页面切换见 `test_capture_completion.mjs`。真实站点登录、系统安装与覆盖升级、系统输入法、系统分享、Android Keystore、系统相册与文件选择器、实际 Wi-Fi、断网重启、音视频解码仍需设备验收。

`python testProject/test_review_workflows.py` 使用两个回环客户端复验同时保存、草稿领取、配置合并与导入重试，并检查恢复、导出、照片方向、动图时长和奇数尺寸视频。离屏浏览器测试另用同一浏览器配置的两个页面及两份独立浏览器配置，验证冲突提示、撤销、列表刷新和采集审核。

根目录使用当前Python或`.venv/Scripts/python.exe`运行独立脚本，无需pytest或npm。

| 范围 | 命令 |
| --- | --- |
| 两种 VBS 入口、桌面无控制台、窗口关闭释放端口、同库唤回、嵌套全屏恢复、主题滚动条、导入下载、帮助和页面内播放 | `python testProject/test_desktop.py`。使用临时项目副本和合成库。播放专项加 `-k mp4 -k native_webm -k inline_playback -k audio_only`，验证音视频解码、跨片段跳转、循环、全屏、画廊悬停、草稿重试、原生直放及请求边界。仅重拍视频操作图时将 `MFM_DESKTOP_GUIDE_DIR` 设为手册配图目录并用 `-k mp4_plays_in_page`。 |
| 全部回归 | `python testProject/run_all.py` |
| 两端同时使用 | `test_web.py` 检查共享偏好、任务摘要、锁等待取消和并发预览。用 `test_storage_db.py` 和 `test_storage_workflow.py` 验证旧库升级、回滚、跨端计量和重复处理。界面分别运行 `python testProject/test_web_ui.py -k peer_ -k large_filter -k task_failure` 和 `python testProject/test_desktop.py -k explicit_desktop_capture`。 |
| 扩展同时发现两端、桌面采集及网页连接延时 | `python testProject/test_connection.py ConnectionTests` 包含阻塞桌面握手和标签读取的回归。将 `MFM_TEST_EXTENSION_BROWSER` 设为支持加载解压扩展的 Chromium 浏览器可执行文件，再运行 `python testProject/test_desktop.py DesktopTests.test_chromium_extension_direct_capture`。需要 Node；使用临时浏览器配置、端口和合成作品，检查自动连接、选择桌面端、快捷键和桌面审核。可选 `MFM_EXTENSION_GUIDE_DIR` 保存双端状态截图。 |
| 组的磁盘目录、旧库整理、占用回滚、归档恢复、配置及分组 ZIP | `python testProject/test_group_folders.py`，仅使用临时目录 |
| HTTP、上传、权限、媒体流、组、任务 | `python testProject/test_web.py` |
| 媒体存储策略、NTFS 实际按需读取、数据库检查缓存及后台切换/重试 | `python testProject/test_media_storage.py`、`python testProject/test_storage_db.py`、`python testProject/test_storage_workflow.py`；原生压缩实测需要支持的 Windows NTFS 临时卷 |
| 格式与画质、试压、像素查重及存储恢复 | `python testProject/test_lossy_storage.py`、`python testProject/test_storage_workflow.py`、`python testProject/test_web.py -k storage`。桌面播放用 `python testProject/test_desktop.py -k av1_storage`，手机离线清单用 `python testProject/test_mobile.py -k smart_storage`。界面用 `python testProject/test_web_ui.py -k storage_ -k cookbook_search`，仅重拍操作图时设置 MFM_LAYOUT_GUIDE_DIR 指向手册配图目录并使用 `-k smart_storage`。 |
| 有损存储编码、启用确认和库内文件替换 | `python testProject/test_lossy_storage.py` 验证编解码，`test_storage_workflow.py` 验证后台处理，`test_web.py` 验证下载、Range 与 ZIP，`test_web_ui.py` 验证确认弹窗，`test_regressions.py` 验证配置恢复不会自动启用 |
| 编辑事务、采集临时区、认证/WebSocket、配置链接/头像 | `python testProject/test_editor.py` |
| 同类名称、全局标签删除、手动/继承合并、集合/恢复引用、规则配置迁移 | `python testProject/test_tag_aliases.py` |
| 多图顺序/分组、动图像素/时序、X 字段与原图校验、Tenor GIF、TikTok 活动作品和图集、哔哩哔哩正文原图及分 P 音画合并、Rule34.xxx 单帖、Danbooru 原件及逐帧动图时序、采集适配器合成响应 | `python testProject/test_capture.py`（适配器脚本需已有Node） |
| 自动发现、端口变更、失败诊断、浮球坐标、实际进程退出 | `python testProject/test_connection.py` |
| 日志脱敏、轮转、保留/清除、写盘失败与事件大小 | `python testProject/test_diagnostics.py` |
| 实际网页、原位编辑、差异确认、拖动分类、返回选择与草稿保护 | `python testProject/test_web_ui.py` |
| 组卡片0–4项自适应、输入法组词期间节点/焦点/光标保留、两处显式标签合并与取消、多选合并至已有/新标签、模态弹层真实鼠标搜索、组编辑跨页草稿与成员定位 | 同上，使用合成图片与 composition 事件；输入法系统候选窗仍需真实浏览器人工确认 |
| 问号提示的真实悬停/点击、键盘聚焦/Esc、模态清理、窄屏定位及不误触相邻功能 | `python testProject/test_web_ui.py` 中的 help 测试 |
| 使用手册的主题目录、常用问法、命中片段、常见问题、问号直达、浏览器前进后退、窄屏及步骤图翻页 | `python testProject/test_web_ui.py -k cookbook -k guide_ -k help_tooltip -k disabled_action_explains`。静态入口、截图格式和目录边界使用 `python testProject/test_web.py -k guide` |
| 原图缩放、漫游悬停和可见两种模式下的动图、音视频播放与释放、首屏缩略图及预览请求、跨页筛选与分页、侧栏占用和设置维护状态 | `python testProject/test_web_ui.py`。图标按当前链接计数、只重试失败网站、旧链接迁移与缺失缩略图修复见 `python testProject/test_editor.py` |
| 作者别名合并、来源上下文、配置及迁移 | `python testProject/test_author_aliases.py` |
| 作者/平台及命名导入 | `python testProject/test_author_import_features.py`、`python testProject/test_authors.py` |
| 恢复、配置回滚、指纹、筛选、转换 | `python testProject/test_management_workflow.py`、`python testProject/test_config.py`、`python testProject/test_regressions.py` |
| 指令层级、本地引用/标题锚点、按需读取路由 | `python testProject/check_agent_docs.py`（独立标准库检查，不导入应用） |
| Python语法 | `python -m compileall -q app testProject` |

手机多批交接用 `python testProject/test_mobile.py -k phone_transfers -k bidirectional_handoff` 检查同名文件、重复回执、双向交接和编辑权。运行 `python testProject/test_web_ui.py -k phone_batches -k pc_handoff -k restart_import_link -k suspended_batches` 检查打开、切换、追加、暂离计数、重启恢复及交给手机后不自动取回。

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

多批导入使用 `python testProject/test_web_ui.py -k batch_modifier_progress -k switching_import_batches` 验证批次选择、按钮和 Esc 退出、长列表滚动、成员进度及全部保存和取消。设置 `MFM_IMPORT_GUIDE_DIR` 可用合成导入重拍三张操作图。

关闭后继续导入使用 `python testProject/test_editor.py -k restart`。覆盖本地与采集草稿、接收中断、损坏清单、双端隔离、正常退出及独立测试进程在第二份文件复制中直接退出。用 `python testProject/test_web_ui.py -k restart_import` 验证「继续导入」、编辑内容和 AI 建议恢复、取消后清理。仅重拍恢复提示时将 `MFM_RESTART_IMPORT_GUIDE_DIR` 设为手册配图目录。

`test_capture.py -k capture_opens_editor_only` 验证首批、后续批次及后台完成查询。`-k extension_adapter_fixtures` 同时演练扩展激活工具标签页和在原网页提示的两条路径。`test_web_ui.py -k later_capture_stays` 检查后续批次保留当前路由和待处理入口，设置 `MFM_LAYOUT_GUIDE_DIR` 可重拍工具页截图，另设 `MFM_CAPTURE_NOTICE_GUIDE_DIR` 和 `MFM_GUIDE_BROWSER` 可重拍原网页提示图。

`test_web_ui.py -k import_tag_conflicts` 用三批合成媒体检查相同分类自动沿用、冲突来源、返回草稿和逐项选择。`-k import_reviews_colliding_name` 检查名称被占用和新增的合并对象。`test_editor.py -k import_tag_versions` 检查排队期间标签再次修改或删除。重拍冲突选择配图时设置 `MFM_CONFLICT_GUIDE_DIR` 和 `MFM_GUIDE_BROWSER`，待审核计数配图使用前述批次进度用例及 `MFM_LAYOUT_GUIDE_DIR`。

时间漫游使用 `python testProject/test_web_ui.py -k timeline_scrolls` 验证跨月滚动、最早作品、月份筛选和末尾页脚。设置 `MFM_TIMELINE_GUIDE_DIR` 与 `MFM_GUIDE_BROWSER` 可用合成图片重拍手册中的时间漫游步骤。

## 验证边界

`python testProject/test_editor.py -k receipt_time -k restart_during_import` 覆盖分批接收、重启后反序确认、去重和成组、旧清单与未完成上传、导入中断后重试。`python testProject/test_web.py -k retry_failed_import` 覆盖文件夹导入重试。`python testProject/test_mobile.py -k bidirectional_handoff -k confirmed_group_import` 检查手机暂存时间在交接和直接导入时的传递及未来时间回退。

`python testProject/test_web_ui.py -k receipt_time` 检查接收时间排序、日期兼容、详情及手机问号。可设置 `MFM_LAYOUT_GUIDE_DIR` 重拍手册的两张配图。`-k batch_modifier_progress` 检查四批一起确认时遇到失败再提交，五件媒体仍各自使用原批次的接收时间。

`python testProject/test_ai.py -k review_ -k organization` 验证五种协议的流式和完整回复、思考与正文分离、并行工具参数、DeepSeek 服务端调用去重、用量、截断、断流和合并目标。`python testProject/test_web_ui.py -k ai_review_` 验证模型识别、长回复跟随和暂停、桌面与 Android 分栏、错误提示及保存。设置 `MFM_LAYOUT_GUIDE_DIR` 并运行 `-k ai_review_deepseek` 可用合成响应重拍模型活动配图。

`python testProject/test_mobile.py -k phone_tag_review_activity` 使用临时配对的本机 HTTPS 服务检查手机访问权限、活动事件、隐藏字段过滤及复用时不重放上轮内容。

`python testProject/test_ai.py` 核对公共前缀、自动思考档位、按编号分组与旧回复还原、缓存额度与重开、并发复用、协议回退及普通和流式回复的 token 字段。`python testProject/test_editor.py -k ai_` 检查有效输入变更与失败重试。`python testProject/test_web_ui.py -k ai_resume_usage_and_refresh` 在两件合成作品上停止、继续、拒绝和强制重算；设置 `MFM_AI_USAGE_GUIDE_DIR` 和 `MFM_GUIDE_BROWSER` 可重拍手册配图。合成响应只验证统计方式，实际缓存命中与费用需查看所选服务的用量。

`python testProject/test_editor.py -k ai_rule` 核对模式持久化、恢复默认、冲突保护、高低档与两种格式的实际请求、预览一致性及缓存隔离。`python testProject/test_web_ui.py -k ai_rule_settings -k ai_whole_library_reviews -k ai_settings_and_review_workflow -k ai_resume_usage` 用模拟连接验证设置、新增模式、预览、独立选择、记忆、删除、旧偏好迁移与标签页整理。设置 `MFM_RULE_GUIDE_DIR` 为手册图片目录可重拍 aiRules、aiTagOrganize、aiTagging 和 aiUsage 的相关配图。

`python testProject/test_web_ui.py -k ai_classification_presets -k multi_import_workspace_keeps_drafts_and_selected_ai_scope` 核对分步打标、文字复用、重复打标提示和保存时分类作用范围。设置 `MFM_CLASSIFY_GUIDE_DIR` 为手册图片目录可重拍两张 aiClassification 配图。模型和服务测试覆盖 65 项逐条分类、字符串编号、冲突、证据不足、补查失败和多次请求用量。使用合成回复，未测实际识别准确率。

`python testProject/test_web_ui.py -k ai_library -k ai_tag_manager_organizes -k ai_whole_library_reviews` 用临时模型响应验证独立打标页的多页组、混选、跨页勾选、预览与建议同步、批量审核、保存和放弃，以及标签页仅勾选部分变更、整理结果复用和强制重算。设置 `MFM_GUIDE_BROWSER` 及 `MFM_LIBRARY_AI_GUIDE_DIR`、`MFM_TAG_ORGANIZE_GUIDE_DIR` 可分别重拍对应手册图。

`python testProject/test_web_ui.py -k ai_taxonomy` 从标签页进入编辑页，使用模拟模型验证自定义分类配色、双向同类名称、分类建议的取消、编辑和保存。设置 `MFM_AI_TAXONOMY_GUIDE_DIR` 和 `MFM_GUIDE_BROWSER` 可生成对应的四张 Chrome 截图。

`test_web_ui.py -k ai_import_classifies -k ai_whole_library -k ai_tag_manager -k ai_review_window -k disabled_action` 验证采集草稿标签分类、全库单次文本请求、主页面内的实时更新、分栏宽度、跨页审核与通知、写入保护及禁用按钮原因。设置 `MFM_DRAFT_TAG_GUIDE_DIR` 或 `MFM_TAG_ORGANIZE_GUIDE_DIR` 并指定 `MFM_GUIDE_BROWSER`，分别重拍草稿分类或整理范围、双栏审核截图。`test_tag_aliases.py -k reviewed_split` 验证拆分保留原关联及同名冲突整体回滚。

`python testProject/test_web_ui.py -k editor_tag_rename -k editor_tag_settings_scrolls` 验证共享标签改名、取消、名称冲突和只显示名称的选择列表。设置 `MFM_TAG_RENAME_GUIDE_DIR` 与 `MFM_GUIDE_BROWSER` 可重拍标签设置及重命名的操作截图。

测试不读取真实库，不代表已验证真实万级库、所有编解码器、当前用户Chrome扩展权限或Pixiv登录资源。Pixiv适配还需在用户加载扩展后进行实际作品验收；扩展JS语法可用node --check检查，结构化元数据转换可用合成网页响应验证。
演示使用`python app/main.py --demo --console --port 0`，不访问真实媒体库且不创建浮球。受限环境需允许本机套接字。默认临时目录不可写时使用项目专用.test_tmp，不改用真实data。

`test_connection.py` 以合成凭据和页面检查自动连接边界。其调用的 `test_auto_discovery.mjs` 用模拟时钟让浏览器先空闲 18 秒，再依次开启网页版和使用临时端口的桌面版，验证无刷新连接、保留接收端、连齐后停查和断线重连。Windows 作业测试仅启动并终止本测试创建的休眠进程。退出测试运行临时演示服务，保持扩展 WebSocket 连接后请求退出，验证服务确实退出。均不访问真实库。

用 `python testProject/test_web_ui.py -k capture_shortcut` 验证作品页按键与设置录制、输入和保存，设置 `MFM_LAYOUT_GUIDE_DIR` 可生成浮球与快捷键手册图。

连接回归使用旧健康接口、两个临时便携目录和演示库，验证普通启动只复用同一库的当前版本，另测 CP1252 输出管道下的帮助和启动退出。采集和连接的 JS 回归会按 PATH 顺序查找能返回版本号的 Node，跳过未配置运行时的代理。扩展替身还覆盖旧页面和 Chrome 注入被拒的提示。

采集适配器使用test_capture_adapters.mjs的合成元数据覆盖Pixiv单图/多图/うごイラ和X图片/动图/视频、原图/最高MP4、主帖身份、发布时间和混合类型顺序，不读取真实浏览器。1.5.0额外验证旧版评论参数不会重新启用采集，新媒体不保存评论；旧JSON仍可撤销/归档/备份，旧设置键被忽略。

网页测试覆盖分类背景颜色、浅深主题和选中状态的实际文字对比度（12种底色、3类控件，至少4.5:1）、没有独立色点、颜色保存确认/CSP兼容、输入焦点与弹层滚动、复制多语言标签、上传时间和日志。评论区域与开关在详情/编辑/组阅读/设置中均不可见，三种媒体采集仍可用。日志的隔离、脱敏、轮转与清除由独立日志测试验证。

数据库及采集回归覆盖时间时区、旧值NULL、无效日期回滚、撤销/归档/配置合并、组与同源重复补空不覆盖；合成验证不代表已完成登录站点或特定网络验收。

扩展图标的整份获取和冲突分支由 `python testProject/test_connection.py ConnectionTests` 验证，含状态异常和独立窗口回退。`python testProject/test_capture.py` 包含 X 单条动图、work_status 和 rule34_artist 用例。配置上文的 `MFM_TEST_EXTENSION_BROWSER` 后可运行 `python testProject/test_desktop.py -k chromium_extension`，无头浏览器直接调用工具栏处理函数，验证新作品生成草稿、重复点击显示草稿入口及双端选择。`python testProject/test_web_ui.py -k extension_work_panel` 验证列表勾选与记录跳转。设置 MFM_LAYOUT_GUIDE_DIR 可重拍扩展面板及多作者手册图，测试均使用合成作品。

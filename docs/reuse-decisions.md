# 复杂功能的现有实现与选型

只在修改对应复杂能力或替换依赖时读相关行。依据官方文档和项目兼容性选型，不以未经核实的下载量或 star 数作结论。

| 能力 | 调研及选用的实现 | 原因 |
| --- | --- | --- |
| 回收站 | [QFile.moveToTrash](https://doc.qt.io/qt-6/qfile.html#moveToTrash)；也调研了 [Send2Trash](https://github.com/arsenetar/send2trash/blob/master/README.rst) | Qt 已随 PySide6 安装，使用 Windows/macOS 原生 API；不自行实现系统回收站协议，也不在失败时退回永久删除。Qt 在部分系统不返回垃圾文件路径，文件还原交给系统，应用恢复关联记录 |
| 撤销/重做 | [Qt Undo Framework](https://doc.qt.io/qt-6/qundo.html) | 使用 QUndoStack/QUndoCommand，项目仅实现标注与组关系的前后状态，最多 30 步 |
| 后台任务 | [QThreadPool](https://doc.qt.io/qt-6/qthreadpool.html)、[Qt 线程技术比较](https://doc.qt.io/qtforpython-6/overviews/qtdoc-threads-technologies.html) | QRunnable 及排队信号复用现有 worker，库任务串行；无需 Redis/Celery 等独立服务 |
| 可取消进程 | [QProcess](https://doc.qt.io/qt-6/qprocess.html) | 后台周期等待并检查取消，不被静默 stdout 阻塞；编码和容器继续使用 ffmpeg |
| 安全写入与快照 | [QSaveFile](https://doc.qt.io/qt-6/qsavefile.html)、[sqlite3 backup](https://docs.python.org/3/library/sqlite3.html#sqlite3.Connection.backup) | JSON 使用 Qt 原子保存，数据库使用一致性快照；不直接复制活动 WAL 库 |
| 智能集合 | 现有 SQLite、SearchSpec、Qt model/view | 存储经过验证的条件，使用绑定参数及 LIMIT/OFFSET；不引入新搜索服务，库与漫游共用标签选择器 |
| 本机网页 | [Python ThreadingHTTPServer](https://docs.python.org/3/library/http.server.html)、原生 HTML/CSS/JavaScript、现有 Database/importer/converter/config_io | 复用已安装依赖和全部便携数据格式，无前端构建。仅绑定本机，显式限制文件路由、来源和写入 token；不作为公网生产服务器使用 |
| 网页播放与导入 | [HTTP Range](https://developer.mozilla.org/en-US/docs/Web/HTTP/Guides/Range_requests)、[目录选择](https://developer.mozilla.org/en-US/docs/Web/API/HTMLInputElement/webkitdirectory)、现有原文件 decode_original | 原生播放器分段读文件；逐文件上传后复用导入和命名规则，源文件保留；原文件预览复用 Qt 解码器并限制并发和缓存 |
| 主题选择与分类输入 | [WAI-ARIA Combobox](https://www.w3.org/WAI/ARIA/apg/patterns/combobox/)、[原生 select 样式限制](https://developer.mozilla.org/en-US/docs/Web/HTML/Reference/Elements/select)、浏览器 Popover API | 继续使用原生 select 作为数据源，独立小模块显示主题弹层并处理键盘及可访问名称；分类输入允许自由文本与已有项查找，无新增依赖。使用原生系统弹层无法稳定统一跨平台主题，因此不只给闭合按钮加样式 |
| 内容指纹 | [Python hashlib](https://docs.python.org/3/library/hashlib.html)、原有 imagehash | 精确重复使用完整 SHA256 与索引；pHash 继续用于人工相似判断，不替代精确内容比较 |
| 原件无损压缩 | [Windows 文件压缩控制码](https://learn.microsoft.com/en-us/windows/win32/api/winioctl/ni-winioctl-fsctl_set_compression)、标准库 ctypes / zlib | NTFS 处理按需读取；保持原路径和可寻址字节流，避免应用维护压缩包、解包缓存和两份文件间的崩溃恢复。zlib 只用于小样本估算收益。其他文件系统保持普通存储。 |
| 原件重编码 | 已有 Pillow、ffmpeg、ffprobe 和存储整理线程 | 旧版授权只覆盖同格式处理。可选 WebP 无损、AVIF 和 AV1 复用同一套预估与编码、校验、持久标记及中断恢复。像素查重与相似项比较分开，避免把相似画面判为重复文件。 |
| 诊断日志 | [RotatingFileHandler](https://docs.python.org/3/library/logging.handlers.html#rotatingfilehandler)、标准库queue/threading | 复用标准库轮转文件和有界后台队列，结构化计数串联扩展到保存，无第三方遥测或新依赖；错误不记录凭据/正文，设置页提供查看清除 |

本轮未新增依赖。恢复信息、导入映射与任务状态属于项目业务；底层系统交互、线程、进程、撤销栈和安全写入均使用现有实现。

标签同类名称沿用现有 SQLite 事务、外键及 [UPSERT](https://www.sqlite.org/lang_upsert.html)，以独立名称映射表复用主标签；关联冲突使用现有 MIN(auto) 手动优先规则。无需额外搜索/同义词依赖；规则只由用户明确设置，不自动推断不同语言是否同义。

AI 连接沿用标准库 HTTP 与已有预览解码，不增加 SDK。OpenAI 格式提供 Responses，服务不支持该接口时自动尝试 Chat Completions。Anthropic、Gemini 和 Ollama 可选各自的原生协议。协议依据见 [OpenAI 两种生成接口的差异](https://developers.openai.com/api/docs/guides/migrate-to-responses)、[OpenAI 图像输入](https://developers.openai.com/api/docs/guides/images-vision)、[Anthropic 图像输入](https://platform.claude.com/docs/en/build-with-claude/vision)、[Gemini 模型目录](https://ai.google.dev/api/models)及 [Ollama Chat](https://docs.ollama.com/api/chat)。

作品打标与标签整理共用[项目的 AI 标签命名规则](../user-guide.md#ai-标签命名规则)。事实标签沿用库内词汇和 [Danbooru 的可见特征命名惯例](https://safebooru.donmai.us/wiki_pages/howto%3Atag)。情境和主题复用已有标签分类、建议理由及保存前审核。

## 边界

- 撤销是当前进程的编辑历史，不跨重启；目录/作者主数据删除、媒体移除与配置导入会清空相关历史。媒体移除另有持久化恢复记录。
- 系统回收站和 SQLite 没有共同事务：先保存恢复信息，原生回收成功后移除当前记录；最后一步若失败，恢复信息仍在。不能声称二者原子提交。
- 配置覆盖先验证、迁移候选库，再备份数据库、设置与缩略图；可捕获异常时回滚。断电/强制终止仍需使用备份；合并有多次提交，没有全程事务回滚。
- 任务队列属于当前会话，保留最多 100 条任务；导入批次写入数据库。导入以文件边界取消，当前文件可能先完成，重试只处理剩余输入。
- 主程序的扫描、目录收集、导入、组成员导入、转换、ZIP、JSON 与指纹补全已接入任务中心。设置中的部分维护、独立窗口兼容路径与相似比较仍保留旧协调方式，不能描述成所有代码已统一异步化。

## 网页独立编辑与采集

源码桌面入口复用已有 PySide6 的 Qt WebEngine，和浏览器共享 HTML/CSS/JS 与 SQLite 编辑事务。Qt 同时用于浮球、解码和原生回收站。Chrome 扩展使用 Manifest V3 的 scripting、WebSocket 及限定域名 DNR，在已有登录页读取当前作品。
浮球到扩展经认证本机WebSocket，Chrome116+以20秒消息维持worker，断线重连有alarm补偿，依据 [官方示例](https://developer.chrome.com/docs/extensions/how-to/web-platform/websockets)。图标用标准库urllib/HTMLParser加现有Pillow解码为PNG，不依赖第三方图标服务；网站HTML或SVG图标无法解码则尝试favicon.ico后占位。

自动发现复用Chrome已有loopback主机权限、content_scripts及scripting，通过工具网页元数据传递连接信息，普通API认证保持不变。浮球使用固定大小的 Qt 窗口，直接发送自动采集指令。快捷键由已获授权的站点页面处理，复用认证连接同步设置。生命周期复用标准库ctypes的Windows Job Object，浏览器显式分离；不引入原生宿主安装、注册表项或新依赖。

Pixiv多页/うごイラ与X适配参考 [gallery-dl Pixiv](https://github.com/mikf/gallery-dl/blob/master/gallery_dl/extractor/pixiv.py)、[gallery-dl X](https://github.com/mikf/gallery-dl/blob/master/gallery_dl/extractor/twitter.py) 及 [yt-dlp X](https://github.com/yt-dlp/yt-dlp/blob/master/yt_dlp/extractor/twitter.py) 的资源字段/画质选择策略，不复制其实现、不安装新依赖。网站数据由扩展读取，动图复用已安装Pillow无损WebP，视频复用既有ffprobe验证；Cookie不导出。

1.5.0按用户要求移除X评论采集、展示和网络观察脚本；旧来源JSON仅保留兼容解析，通用日志继续使用。

X主作品元数据复用页面已有Redux store.getState，按当前作品ID关联作者，不订阅、不派发动作；分类背景使用原生CSS与sRGB相对亮度计算黑白前景，无新增依赖。

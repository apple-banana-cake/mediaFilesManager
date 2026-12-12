# 运行日志与采集诊断

修改日志、错误上报或排查运行问题时读取本页；正常网页布局、查询或命名任务不必加载。

网页中的请求、后台任务与 AI 错误会显示异常消息。服务端包装过异常时同时显示底层原因。AI 服务返回 HTTP 错误时保留状态码与上游说明，限制长度并遮盖已知密钥。错误内容在页面中按纯文本展示。

## 存储、限制与接口

`app/src/diagnostics.py` 使用标准库 [RotatingFileHandler](https://docs.python.org/3/library/logging.handlers.html#rotatingfilehandler)和有界后台队列，无新依赖。日志位于便携数据目录中，网页版写入 `logs/application.log`，桌面版写入 `logs/desktop/application.log`，每份2MiB、保留2份轮转备份；后台队列512条，溢出只增加丢弃计数。每事件最多16KiB，超限只保留事件标识；写盘失败保留最多500条内存事件，记录错误而不阻断业务。实例关闭时排空并关闭文件/线程；测试先由test_support隔离路径。

记录UTC时间、级别、事件名、任务/采集关联ID、阶段、错误类型和有界指标。启动、任务执行/失败、HTTP拒绝/异常、扩展连接、采集暂存/编辑/保存及网页异常接入同一日志。HTTP只记路径，不记录查询参数和请求正文；不记录Cookie、令牌、认证头、媒体内容或评论正文，已知本机密钥及URL查询参数会脱敏。错误堆栈不采集局部变量。

| 接口 | 约束 |
| --- | --- |
| `GET /api/logs?limit=200` | 继承普通API认证/来源规则，默认最近200行，最多500行、读取源日志最多256KiB；返回text/count/dropped/error |
| `POST /api/logs/clear` | 继承普通写入认证；清除当前文件和2份备份，不改变媒体或设置，后续记录仍可写入 |
| `POST /api/logs/event` | 网页异常上报。通用事件每批最多 30 个。打标和漫游使用固定阶段名，打标汇总仅接收非负计数和已知结束状态。 |
| `POST /bridge/diagnostics` | 仅已有认证Chrome扩展可写，沿用扩展Origin和桥接密钥校验，无公开文件读取入口 |

设置页提供“查看日志”“清除日志”，查看窗口可刷新，内容按纯文本展示。清除前确认；日志文件不可写时可查看本次内存记录。清除失败报错，不声称已完成。清除动作与日志写入按队列顺序执行，不要求等待媒体库任务完成。

## AI、漫游与 HTTP

| 事件 | 可以定位的情况 |
| --- | --- |
| `ai.test_succeeded`、`ai.protocol_fallback` | 测试图片得到回复，或服务拒绝 Responses 后尝试 Chat Completions。回退记录只表示开始尝试。 |
| `ai.effort_unavailable` | 模型目录可用，但读取思考档位失败。可按服务默认设置继续使用。 |
| `ai.batch` | 一次打标结束时的完成和失败件数。状态区分正常结束、停止和中断。读取组成员失败时会中断，未处理的成员不计入件数。 |
| `ai.review_failed` | 将建议加入草稿时遇到错误。count 是本次操作在出错前已经接受的建议数。 |
| `ai.usage` | 每轮打标的成功模型请求数、本地复用件数及服务商返回的用量合计。input、cached、uncached、written、output、reasoning 分别对应总输入、缓存读取、未命中输入、缓存写入、总输出及其中的推理；reports 标明各数字覆盖的成功请求数。 |
| `roam.list_failed`、`roam.detail_failed` | 漫游列表或阅读器的作品详情未能载入。 |
| `roam.poster_failed`、`roam.card_playback_failed`、`roam.preview_failed`、`roam.file_missing` | 分别对应卡片封面加载或解码失败、画廊卡片播放失败、阅读器媒体加载失败、已知原文件缺失。每个页面同类漫游提示 15 秒内最多上报一次。 |
| `http.rejected`、`http.failed` | 用本机状态码、操作路径和错误位置定位请求被拒或服务异常。包括扩展预检被拒（403）、资源不存在（404）、分段读取范围无效（416）。AI 请求因上游 HTTP 错误失败时，`metrics.provider_status` 是提供商状态码。 |

以上事件只记阶段、结果、代码位置或数量。媒体文件名、标签、提示词、连接密钥和服务回复不进入这些记录。漫游及批次汇总从网页上报，需要当时能连接本机服务。

## 采集排查

扩展1.5.0按一次采集的capture_id串联以下阶段，服务端确认保存后也记录相同ID。日志仅含计数、状态和短错误，不含媒体正文、认证资料或作者资料。

| 阶段 | 重点指标及含义 |
| --- | --- |
| capture.start | 类型、online；online=true不证明站点接口可达 |
| x.read | 当前作品的articles、react_mounts、stores_found、state_matches、metadata_matches，均用于获取主作品元数据 |
| x.syndication | 主作品公开数据回退的HTTP状态码 |
| capture.metadata → capture.prepared | 比较资源数、发布时间是否存在，确认读取与接收一致 |
| capture.finish → capture.editor → capture.saved | 比较暂存、草稿及确认保存的文件数、新媒体/重复数和时间信息 |
| capture.failed / task.failed / http.rejected | 定位网络、认证、尺寸、格式、输入或保存失败。HTTP 记录状态码和抛错位置，采集与任务错误提供脱敏说明。 |

先查bridge.connected中的扩展版本，再对照元数据、接收、编辑和保存阶段。更新后重启工具、在Chrome扩展页重新加载1.5.0并刷新作品页；未保存草稿可通过另一个工具标签页的设置查看日志。

## 验证边界

X评论功能已移除，不再拦截fetch/XHR、记录评论筛除指标或额外请求评论。原图、视频和发布时间采集仍按 [站点适配](capture-adapters.md)验证；合成测试不代表真实登录资源或特定网络环境验收。历史source_context仅由兼容代码在编辑、撤销、归档和配置导入时保留，不展示、不自动删除旧数据。

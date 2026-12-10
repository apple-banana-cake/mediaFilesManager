# Chrome 扩展与站点采集规则

适用本目录；Chrome Manifest V3，沿用现有适配器和认证本机桥接，不新增前端构建或原生宿主。

## 必守规则

- 只取当前活动作品，排除头像、广告、推荐和引用帖媒体；不得把缩略图、视频封面、截图或放大压缩图当原始资源。
- Pixiv 单/多图用 `urls.original`，标签只取 `tag` 原名。うごイラ取原始帧，按原尺寸/帧时序生成无损 WebP，不用较小预览 ZIP 降级替代。
- X 图片用 `name=orig`，动图/视频选最高分辨率、码率的可用 MP4；正文首句作别名、全文作简介。话题只取原帖 hashtags 原名，去掉 # 并保留拼写/下划线，不采评论、引用或推荐的话题。
- 浮球与作品页快捷键获取整份作品。扩展面板可选择项目，保持原顺序；一份动图的帧和一段视频的音画轨道须整体处理。结果先暂存进正式编辑页，确认才入库；新标签未分类，已有作者资料不覆盖。仅全新且无既有组归属的多项组成作品组，重复媒体保留原有关联。
- 不采集评论，不注入网络响应观察脚本；Cookie/登录凭据留在浏览器。
- 新站点先调查 DOM、JSON-LD、内嵌状态、正常网络请求及原图/srcset/picture；不能仅取页面最大图片。现有材料不能确定目标、原图步骤、登录限制或归属时再询问用户。
- 权限只覆盖必要站点与本机桥接，不放宽认证。影响采集/通信行为时更新 manifest 版本；新增执行脚本时检查服务的 BUILD_ID 文件清单及加载方式。
- 采集诊断只报阶段、状态码和数量，不输出请求头、凭据、媒体或评论正文；日志上报失败不能阻止采集。

## 按任务读取

| 触发条件 | 按需读取 |
| --- | --- |
| Pixiv 适配 | [Pixiv 字段和原始帧](../../docs/capture-adapters.md#pixiv单图多图与うごイラ) |
| X 媒体、标签、发布时间 | [X 字段](../../docs/capture-adapters.md#x单图多图动图与视频) |
| TikTok 视频或图集 | [活动作品和资源](../../docs/capture-adapters.md#tiktok-视频与图集) |
| 哔哩哔哩视频或图文 | [分 P、音画合并及正文原图](../../docs/capture-adapters.md#哔哩哔哩-bv-视频与图文) |
| Tenor 动图、详情页身份及 GIF 版本选择 | [Tenor 动图](../../docs/capture-adapters.md#tenor-动图详情页) |
| Rule34.xxx 单帖及原件链接 | [单帖、格式和边界](../../docs/capture-adapters.md#rule34xxx-单帖) |
| Danbooru 单帖及逐帧动画 | [原件、格式和时序](../../docs/capture-adapters.md#danbooru-单帖) |
| `background.js` / `discovery.js` / 连接开关 | [本机桥接](../../docs/capture-adapters.md#本机桥接)；改服务端时补读 [服务规则](../src/web/AGENTS.md) |
| 上传格式、限制、多图和动图暂存 | [临时区协议](../../docs/capture-adapters.md#临时区确认与限制)；服务实现改动适用服务规则 |
| 网络异常或诊断上报 | [采集日志](../../docs/diagnostics.md#采集排查) |
| 新站点或无法确认资源 | [调查方向](../../docs/capture-adapters.md#新站点的调研方向)及 [待确认信息](../../docs/capture-adapters.md#不确定时向用户询问) |
| 加载扩展、权限或版本验收 | [扩展操作](README.md)；验证按根导航读取测试规则，不将合成响应通过描述为登录站点实测 |

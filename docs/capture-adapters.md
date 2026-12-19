# 网站采集适配

## Pixiv：单图、多图与うごイラ

入口 `app/extension/pixiv.js`，同源 `/ajax/illust/<id>` 提供当前作品元数据与 `urls.original`；多图从 `/ajax/illust/<id>/pages` 逐项读取 `urls.original`，数量必须与 pageCount 一致。タグ只取 `tags.tags[].tag` 原名，不取翻译。作者头像尝试 `/ajax/user/<id>?full=1`。标题作别名，HTML简介转纯文本并保留换行/链接；个人备注独立。它们是站点内部接口，结构变化时须重新验证。

うごイラ读取 `/ajax/illust/<id>/ugoira_meta` 的frames顺序与delay，以作品 `urls.original` 的 `_ugoira0` 原始帧路径取得全部帧，每帧验证作品原始宽高，不使用600px预览ZIP。后台以已有Pillow生成原尺寸、原时序无损WebP，无新增依赖；原帧暂存直到保存/取消，正式媒体为动画WebP。最多1000帧，帧解码总量256MiB、动画总时长30分钟；超过会明确拒绝而非缩小。连续相同帧可能由WebP合并，但总时序保留。

## X：单图、多图、动图与视频

入口 `app/extension/x.js`，仅处理活动 `/账号/status/ID`（支持photo/video子页）的目标article。优先从该article的React数据取得相同帖子ID的extended_entities；不读推荐、引用帖子或广告的媒体。页面数据缺失时尝试站点自己的公开 `cdn.syndication.twimg.com/tweet-result` 数据，必须再次验证帖子ID与作者handle；受限、缺失或无法验证时明确报错。

图片只接受 `pbs.twimg.com/media/`，请求 `format=原格式&name=orig`，有original_info时校验宽高。视频与animated_gif从该媒体的video_info.variants选择最高分辨率、同分辨率最高码率的MP4，保留下载字节，不重新压缩；不能把封面、blob播放器地址当资源。仅提供HLS、无法读取完整variants或站点限制访问时报告失败，不承诺获取站点未提供的原始上传文件。

别名为正文首句（缺句末标点时取首行），作品简介为完整正文；采集原帖结构化entities.hashtags及长正文note_tweet的entity_set.hashtags；必要时从原帖tweetText内的 `/hashtag/` 链接读取原名，不从任意正文用正则猜测标签，也不采评论、引用/推荐帖子的话题。去掉#、保留原始拼写/大小写/下划线，精确去重，新项未分类，既有同类名称照常复用。采集作者显示名、作者头像、作者 `https://x.com/handle` 主页、帖子展示页与原始资源链接。已有作者资料不覆盖，头像失败使用原有封面。Cookie和登录凭据不传回本机。

## Tenor 动图详情页

入口 `app/extension/tenor.js`。Tenor 支持 `tenor.com/view/…` 和带语言前缀的详情页。页面缓存可能同时包含先前浏览的作品和推荐作品。须用当前详情页的数字 ID 核对作品记录，兼容 `legacy_info.post_id` 和新版长整型字符串 ID。

候选来自同一作品的 `media_formats.gif`、`media_formats.mediumgif`，以及当前详情页 JSON-LD 或主图结构化字段中的 `contentUrl`。页面切换后，即使缓存仍是上一作品，也可通过主面板和主图的作品 ID 核对归属。按像素数选择 GIF，同尺寸优先已知文件较大的一份。`htmlfromtenor` 样页的当前作品在另一条记录的相关推荐内，两个 GIF 分别为 498×373 和 640×480。扩展下载所选 GIF，服务端校验多帧 GIF、结束标记和尺寸，按原文件暂存到编辑页。标题、简介、标签、发布时间和可用的作者资料随动图进入草稿。浮球与快捷键可直接获取，扩展图标按作品收录状态决定是否显示列表。

## TikTok 视频与图集

入口 `app/extension/tiktok.js`。从桌面详情、推荐流当前卡或搜索中唯一可识别的播放项确定作品；作者与作品编号须匹配。从当前作品的数据取得完整 MP4，图集按 `imagePost.images` 顺序读取各项的 `imageURL`。原序导入图片，未收录配乐及动态照片的动作；由服务端按文件内容识别 JPEG、PNG、WebP 或 GIF。浮球自动识别视频和图集。推荐流预加载的下一条、搜索缩略图、播放器封面均不作为作品。

两个存档是推荐页和搜索页，包含多张卡及播放器；它们用于核对页面结构。直播、限时动态、文字作品、完整列表及仅有流播放清单的资源未接入；作品数据缺失或过期时，请打开单条详情重试。

## 哔哩哔哩 BV 视频与图文

入口 `app/extension/bilibili.js`。普通 BV 投稿按当前分 P 核对视频及页面的内容编号。单文件 MP4 直接暂存。播放器分别提供画面和音频时，从当前内容可用的轨道中按画质及大小选取配对资源，下载后使用 FFmpeg 复制音视频流并封装为一个 MP4，再由 ffprobe 核验。选到哪个分 P，就保存哪个分 P。

Opus 图文限定当前正文，按正文顺序取原图。样页有 56 张图，页面展示缩图带有哔哩哔哩 CDN 的缩放参数。扩展排除页头封面、推荐卡片和评论图片。直播、番剧或影视播放页、互动剧情分支、旧版专栏及整套合集不在本次范围内。

这两个站点的临时 CDN 下载地址只用于浏览器本次传输。视频的来源记录使用稳定作品页，图文可额外保留公开原图路径；桥接接收媒体时不需要站点 Cookie 或带签名的完整播放地址。

## Rule34.xxx 单帖

入口 `app/extension/rule34.js`。匹配 `index.php?page=post&s=view&id=…`，以详情页 Options 中的 Original image 链接为原件来源。一帖只含一份文件，允许 Rule34.xxx 站点及其媒体子域的 `/images/` 原件路径。桥接保存帖子的规范地址及原件路径，下载所用的查询参数留在扩展。采集由打开的页面触发，无需设置 API 密钥。[站点帖子帮助](https://rule34.xxx/index.php?page=help&topic=post)

支持 JPEG、静态 PNG、GIF、WebP、MP4 和 WebM。APNG 未接入。扩展检查 WebP 文件头来区分图片与动图，服务端独立校验文件格式；视频需要 ffprobe。读取 Artists 行的原始画师标签，按顺序去重。新扩展发送 authors 列表，旧 author 对象仍兼容。原标签保留，未署名或征求画师的标签不生成作者。重新获取并确认可为重复媒体追加署名。缩略图、评论、推荐及外站嵌入媒体不会进入采集结果，搜索与合集需先打开单帖。

样式与字段依据站点帮助及已公开的页面适配代码；没有保存页或在线作品下载验收。测试使用合成 HTML、图片及视频。[详情页原件与标签选择器](https://sleazyfork.org/en/scripts/585502-rule34-xxx-search-download-ui-enhancements/code)

## Danbooru 单帖

入口 `app/extension/danbooru.js`。以当前 `/posts/编号` 的同源 JSON 核对编号，原件使用 `file_url`，并校验原件路径中的哈希和文件后缀。资源权限覆盖 Danbooru 主站和 `cdn.donmai.us`。站点按当前浏览器的访问权限提供原件，作品链接和原件链接进入草稿，媒体地址的查询参数留在扩展。标签从 `tag_string` 取得。可核实的单个画师标签作为作者，发布时间取帖子 `created_at`。[Danbooru 的原件字段](https://github.com/danbooru/danbooru/blob/master/app/models/post.rb) [Danbooru 的可见性规则](https://github.com/danbooru/danbooru/blob/master/app/policies/post_policy.rb)

支持 JPEG、PNG、WebP、AVIF、GIF、MP4 和 WebM。扩展根据 PNG 与 WebP 文件头识别动画，服务端校验类型和原尺寸。视频使用 ffprobe 验证。逐帧动图（Ugoira）读取原始 ZIP 中的 `animation.json`。旧包可使用同帖返回的帧时序。服务端验证帧名、尺寸、数量和时序，按对应顺序生成无损动画 WebP。原始帧解码总量限 256 MiB，动画总时长限 30 分钟。[Danbooru 的逐帧动画格式](https://github.com/danbooru/danbooru/blob/master/app/logical/media_file/ugoira.rb)

Flash、搜索、收藏或合集的批量采集、第三方镜像站尚未接入。验证使用合成帖子数据与媒体。

## 临时区、确认与限制

`web/capture.py` 实现独立校验。`/bridge/prepare`返回有序files，`/bridge/image?id=...&index=...`只能写对应资源，`/bridge/finish`检查完整性；索引越界、缺页、非法来源、较小图像均拒绝。图片单项64MiB、视频512MiB、作品总量1GiB、最多1000项。视频通过已有ffprobe验证，无工具会明确报错。动图转换和视频验证进入串行后台任务，失败保留临时文件并在采集状态显示原因，处理中不可删除临时区。

完成后各次采集分别排队。状态接口返回待领取草稿列表并兼容单个 upload_id；领取与续期按页面隔离，同一页面可续期多批。普通编辑退出后进入导入页，导入页可直接选择批次，确认才入库。多项待导入媒体可选择“作为独立媒体”或“组成一个组”；网站采集默认成组，本地文件导入默认独立，选择在切换成员时保留并在确认框展示。成组时可填写组名，按左侧全部媒体的顺序创建组，采集组保存简介/上传时间/来源链接并继承标签与作者；独立保存时每项仍保留各自的来源资料。同一内容只占一页。默认只对本批新增媒体自动建组，审核者可在确认框勾选复用已有独立媒体。已有组成员保留原归属，组归属冲突时整批跳过建组。失败/重试保留草稿。新标签未分类，已设同类名称自动复用。

`/bridge/finish` 在锁内依据未处理批次判断 `open_editor`。首批准备好后扩展激活工具页。已有待处理批次时，扩展保留当前网页，在右下角提示获取完成，工具页保留待处理入口。动图和视频先用同一桥接认证查询 `/bridge/capture-result`，原件完成验证后才给出完成提示。确认导入后才写入库。

`/api/editor/upload`返回`group_mode`（`group`或`individual`）与建议`group_name`；`/api/editor/save`的导入请求接受这两个字段。省略时维持原行为：网站多项采集成组，本地文件独立。显式成组至少两项，组名可留空，空白标题保存为空字符串，仅在创建磁盘目录时使用「未命名组」作为基础名称，自定义名称最多 300 字符；参数在导入前验证。单项和已入库媒体的编辑页不展示该选择，选择独立不会拆分既有组。组模式下可提交布尔字段 `include_existing_ungrouped`，默认为 false。任务结果的 `group_message` 说明建组结果，`group_id` 表示新建的组，`existing_group_id` 表示沿用的原组。组资料保存失败会移除刚建的组，保留已导入媒体及临时草稿。

原图由扩展下载，Pixiv临时DNR规则仅对本扩展的pximg请求增加Referer。X新增权限仅为x.com页面、pbs/video.twimg.com媒体及syndication数据；头像上限1MiB。扩展1.2.0更新后需在Chrome扩展页重新加载，并接受Chrome显示的站点权限变化。

适配策略参考成熟实现的原始资源字段与最高码率选择：[gallery-dl Pixiv](https://github.com/mikf/gallery-dl/blob/master/gallery_dl/extractor/pixiv.py)、[gallery-dl X](https://github.com/mikf/gallery-dl/blob/master/gallery_dl/extractor/twitter.py)、[yt-dlp X](https://github.com/yt-dlp/yt-dlp/blob/master/yt_dlp/extractor/twitter.py)。未复制其实现或引入依赖。提供的六种作品链接已记录在合成测试场景中；未成功访问用户登录Chrome，不将合成验证描述为真实站点验收。

## 本机桥接

1.16.0 增加 Android 主动分享或粘贴完整作品链接。已配对设备用 `POST /api/phone/link` 提交。电脑只把校验过的站点、作品路径和必要参数经目标端桥接发给扩展。扩展打开临时标签页，核对当前活动页和适配器给出的作品身份，再查询重复状态。服务端在 `/bridge/prepare` 用一次性编号复核作品标识。完成后只放入待导入列表，手机从 `/api/phone/drafts` 查看结果。扩展不会把手机的请求转给另一套库，也不需要把站点登录状态带出浏览器。

扩展 1.14.0 启动、打开作品面板或重新检测时，同时查找网页版和桌面版。内置扩展的 manifest 公钥提供固定 ID；只有该扩展 Origin 向实际服务的 `POST /bridge/discover` 发送空请求，才能取得该端凭据。正常端口为 8765、8766。使用自定义或临时端口时，相应服务尝试在 18765 或 18766 发布实际端口，该监听器只返回端口提示，随服务退出。已有连接地址和已打开的管理器标签也参与发现。两套便携库占用相同发现端口时，仍可从目标库的连接页或「手动指定桌面端口」连接。

两端都运行时，右键点击扩展图标，打开「选择媒体和接收端」可切换采集目标。左键点击图标和快捷键沿用该目标，浮球按发出命令的连接路由。从准备上传到完成通知均固定使用同一端。扩展通过认证的 `POST /bridge/show-desktop` 在对应桌面窗口打开草稿或已保存作品。网页采集在对应网页中审核。已处理完成的草稿由接收端保留，重启该端后可继续审核。未完成处理的作品需重新获取。

Chrome 116+ Manifest V3。工具网页继续通过禁止缓存的 `mfm-connection` 标记兼容既有安装。已知地址、固定本机地址和网页发现并行，一个端仍在等待时，另一个端可以立即采集。手动指定桌面端口的兼容流程保留原生窗口确认。

浏览器先开、服务后启动时，扩展后台在启动和断线后的短时重试之外，每 2.5 秒检查尚未连接一端的默认端口和自定义端口提示。仅在后台脚本运行、完整检测空闲时发起轻量检查，跳过标签页遍历，复用同一地址正在进行的发现请求。两端连齐后停止定时探测，断线后恢复。浏览器切回前台、手动重试及扩展定时唤醒仍可触发完整检测，覆盖旧地址、已打开的连接页和后台休眠恢复。
扩展会给已经打开的工具页补充注入幂等发现脚本，支持工具页的重连按钮。消息校验扩展ID、sender.tab的loopback origin与所报origin一致。桥接仍要求 `chrome-extension://<id>` Origin及有效连接凭据；普通API不放宽。
工具设置通过`/api/bridge/report`和实际WebSocket状态显示错误及扩展版本；扩展状态页只显示连接状态和重试按钮，无需任何用户配置。
WebSocket以20秒心跳保持连接；重启/断线后重连，alarm作休眠后的补偿。浮球右键发送 show、左键发送 capture；作品页快捷键使用 auto 模式。扩展图标左键先检查作品状态，右键菜单可主动打开面板。连接建立及设置变化时服务向扩展发送 capture_shortcut，扩展同步已打开站点页的组合键。旧的分类型命令仍可接收。收到 show 时，扩展查找本工具现有标签并聚焦，获取目标为最后聚焦Chrome窗口的当前活动标签。浮球额外检查前台程序为Chrome，避免读取陈旧标签。
发现方式依据：[Chrome内容脚本网络边界](https://developer.chrome.com/docs/extensions/develop/concepts/network-requests)、[已打开页面的脚本注入示例](https://github.com/GoogleChrome/chrome-extensions-samples/tree/main/api-samples/scripting)。
文档依据：[Chrome WebSocket示例](https://developer.chrome.com/docs/extensions/how-to/web-platform/websockets)、[DNR](https://developer.chrome.com/docs/extensions/reference/api/declarativeNetRequest)。

## 新站点的调研方向

1. 用用户提供的作品详情页确认目标图片范围，检查DOM、JSON-LD、页面内嵌状态和用户正常操作触发的网络请求。
2. 优先站点给出的原始资源链接/作品数据；再研究srcset、picture/source、放大图链接或正常查看原图接口。比较尺寸与来源，不把CSS放大或截图当成高清资源。
3. 把主作品与头像、推荐作品、广告、预加载图片区分；作品列表、画廊、多页和动图都需要明确规则。
4. 元数据优先结构化字段，保留简介链接但不执行HTML；作者身份用稳定主页/ID，不只靠显示名。失败项保留可编辑草稿并说明缺失，不编造信息。
5. 为站点单独增加适配器和限定host权限，更新本页、根AGENTS与用户手册，并以脱敏/合成响应覆盖字段与错误路径。

## 不确定时向用户询问

- 具体网址和正常打开高清图的操作；是否需要登录，是否有访问限制。
- 只取当前可见图、所选图还是整份作品；多图顺序、动图保存格式及分组方式。
- 哪些是作者名字/主页、作品简介/标签原名；翻译、别名、外链和来源网址各取哪些。
- 无法取得原图时是否允许用户手动选择替代资源。未经确认不静默降级到缩略图。

健康接口提供 `bridge_protocol`、`build`、`library_id`、`runtime_mode` 和 `demo`。普通启动复用协议、版本、库位置及运行方式均匹配的服务。库标识按本地数据库规范路径计算，接口不传输本机路径。旧页面缺少连接标记或 Chrome 拒绝注入时，扩展提供对应诊断。

## 类型选择

selectCapture按image/animation/video选择资源。Pixivうごイラ整体为animation，X animated_gif为animation且保留MP4，普通video为video；浮球和作品页快捷键使用 auto，保留完整作品及顺序。扩展 1.15.0 移除了固定弹窗。左键点击图标时读取当前作品，按作品来源和媒体项数向接收端发送认证请求 POST /bridge/work-status。接口按站点作品编号查询已入库项目和待确认草稿，老库回查来源链接。仅当 state 为 none 且 drafts 为空时自动获取整份作品。saved、partial、linked 或已有草稿时打开 work.html，用户选择前不下载原件。状态查询失败则提示重试。右键菜单可手动打开同一面板。prepare 可携带 work_total 和严格递增的 work_positions（从 1 起），每份成品对应一个序号。按项提交时扩展重新读取当前作品并核对来源和资源顺序。旧设置中的 floating_actions 已停用。

采集的播放类型贯穿草稿和正式保存。Tenor GIF 和 Pixiv 的原始 GIF 直接保留字节。Pixiv 提供原帧时按时序生成无损动画 WebP。X 返回 `animated_gif` 的 MP4 播放版本时保留 MP4，普通视频按视频保存。以上三种动图在库内均为 `animation`。站点定义见 [Pixiv うごイラ说明](https://www.pixiv.help/hc/en-us/articles/235584628-What-are-Ugoira) 和 [X 媒体对象](https://docs.x.com/x-api/fundamentals/data-dictionary#media)。

## X话题标签（扩展1.3.2）

恢复X原帖话题采集。优先结构化hashtags原名，兼容长正文实体和原帖话题链接；保留话题在正文中的原始文字，标签名本身不带#。同一媒体再次采集时，只追加编辑页中确认保留的X标签，不移除既有标签、不覆盖个人备注和分组；已有同类名称复用主标签，追加操作接入标注撤销。对应测试使用示例“東方Project、Touhou_Project、touhou、art、東方”，排除评论/引用话题和普通链接。

## 发布时间与采集诊断（扩展1.5.0）

Pixiv优先createDate，其次uploadDate；X优先原帖created_at，其次原帖自身time[datetime]。无有效数据则published_at=null，不从雪花ID、文件修改时间或当前采集时间猜发布时间。服务统一验证/规范为UTC秒精度，与本地imported_at独立；全部新成员和作品组保存同一来源时间，同源重复仅填空缺值，确认编辑后入库。

采集日志只记录媒体元数据读取、资源数量、下载/暂存/保存阶段和错误，见 [诊断说明](diagnostics.md#采集排查)。

## 已移除的评论功能

1.5.0移除X评论获取开关、评论展示、fetch/XHR响应观察和相关内容脚本。旧扩展提交的source_context在采集入口忽略，新媒体不保存评论；旧库字段与历史备份仅作兼容，不自动清理。/bridge/options为旧扩展保留空响应。升级后重启工具、重新加载扩展并刷新作品页。

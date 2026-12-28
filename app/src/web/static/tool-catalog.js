// The controls and help on a tool page use the same settings as its card.
const num = (key, label, value, min, max, step=1) => ({key, label, value, min, max, step});
const choice = (key, label, choices) => ({key, label, choices});
const range = [num('start','起点（秒）',0,0,864000,.01), num('seconds','截取时长（秒）',5,.1,600,.01)];
const grid = [num('columns','列数',3,1,6), num('rows','行数',3,1,6)];
const image = 'image/*', video = 'video/*,.mkv,.mov,.avi,.webm', media = image+','+video+',audio/*,.flac,.m4a';
const section = (group, accept) => (name, icon, description, help, submit, fields=[], min=1, max=min, types=accept) =>
  ({group, name, icon, description, help, submit, fields, min, max, accept:types});

const find = section('查找与核对', image);
const photo = section('图片处理', image);
const moving = section('音视频与动图', video);
const library = section('媒体库', '');

export const catalog = {
  visual: find('视觉检索与主题展','search','用色调、构图、氛围或库中标签找图，按季节与主题看展。','选一张参考图或输入描述。电脑用缩略图、标签和库内样例找近似画面。描述可用空格组合，如“海边 明亮 冷色”。','开始查找',[
    {key:'query',label:'画面描述',text:true,value:''},
    choice('focus','比较重点',{mix:'综合',style:'风格与氛围',layout:'明暗构图',color:'色调'}),
    choice('exhibit','主题展览',{none:'自由检索',season:'本季回顾',tag:'今日话题',author:'今日发布者',color:'今日色彩'})],0,1),
  lookup: find('以图搜库','search','拿一张图片，在本地找相同或相似的画面。','差异上限越小越严格。库内选图会排除自身，文件指纹和画面相似分开标注。','搜索媒体库',[
    num('distance','画面指纹最多相差几位',8,0,24)]),
  compare: find('图片对比','compare','并排、滑动或查看两张图的差异。','按选择顺序将两张静图居中对齐，差异图越亮的地方变化越大。可同步缩放。','对比两张图',[],2),
  colors: find('按颜色找图','colors','按主色和颜色占比寻找库内图片。','用现有缩略图估算接近目标色的面积。容差越大，接受的颜色越多。缺少缩略图时跳过。','查找图片',[
    {key:'color',label:'目标颜色',color:'#579dc9'},num('tolerance','颜色容差',65,10,160),num('area','至少占画面（%）',10,1,100)],0),
  gaps: find('组图查缺','missing','检查采集缺项、文件名跳号、重号和顺序。','采集记录按原序号和已知总数核对。文件名只核对同组相同前缀的末尾数字，不推断首尾缺页。','检查组图',[
    choice('basis','检查依据',{both:'两种依据',capture:'仅采集记录',series:'仅组内文件名'})],0),
  videoMatch: find('视频查重','video','在选中的视频中找出画面相似的版本。','选 2 至 24 份视频。时长接近、5 个采样点至少 4 处画面和颜色相似的列为候选。差异值越小越严格。','比较视频',[
    num('distance','画面指纹最多相差几位',8,0,20)],2,24,video),
  convertPictures: photo('批量转图','refresh','转换格式、缩小尺寸或调整图片质量。','静图最多 60 张。最长边填 0 保留尺寸。JPEG 的透明处填白，PNG 忽略质量设置。多张打包为 ZIP。','开始转换',[
    choice('format','输出格式',{webp:'WebP',jpg:'JPEG',png:'PNG'}),num('edge','最长边（像素）',0,0,12000),num('quality','质量',90,1,100)],1,60),
  crop: photo('图片裁剪','crop','按像素裁剪，也可自动去掉白边或黑边。','先去边，再按左上角起点和宽高裁剪。宽或高填 0 表示延伸到边缘。单位为像素。','裁剪图片',[
    choice('trim','自动去边',{none:'保留原边',white:'去白边',black:'去黑边'}),
    num('x','起点 X',0,0,1000000),num('y','起点 Y',0,0,1000000),num('width','宽度',0,0,1000000),num('height','高度',0,0,1000000)]),
  collage: photo('图片拼接','gallery','把多张图排成网格、长图或横幅。','按所选顺序拼接 2 至 36 张图。网格设方格边长，竖排设宽度，横排设高度。等比缩放，空隙填白。','生成拼图',[
    choice('layout','排列',{grid:'网格',vertical:'纵向长图',horizontal:'横向拼接'}),num('columns','网格列数',3,1,12),num('edge','单格尺寸（像素）',600,64,3000),num('gap','间隔（像素）',8,0,120)],2,36),
  split: photo('图片分割','split','将长图或跨页图分成多张 PNG。','按行列等分 2 至 200 块，余下像素分配到相邻图块。压缩包内按先行后列的顺序编号。','分割并打包',[
    num('columns','列数',1,1,20),num('rows','行数',2,1,100)]),
  wallpaper: photo('壁纸制作','image','适配屏幕比例，选择模糊背景或居中裁满。','输入目标屏幕的像素尺寸。模糊背景保留完整画面，居中裁满会剪掉超出屏幕的部分。','生成壁纸',[
    num('width','宽度（像素）',1920,32,7680),num('height','高度（像素）',1080,32,7680),
    choice('fit','画面适配',{blur:'模糊背景',fill:'居中裁满'})]),
  palette: photo('图片取色','colors','提取主色、点击取色，下载色卡。','从缩小的白底预览取色。点色卡复制十六进制色值，也可以下载色值和大致占比。','提取颜色',[
    num('amount','最多提取几种颜色',6,3,12)]),
  sheet: moving('视频缩略图集','library','等间隔截取画面，生成带时间的预览图。','将视频按格数均分，每段取中间的画面，组成一张带采样时间的 JPEG。','生成图集',grid),
  videoClip: moving('视频截取','video','导出 MP4 片段，可选择去掉声音。','从指定位置截取最长 10 分钟的片段，结尾自动截短。输出 H.264，最长边 1920 像素。','截取视频',[
    ...range,choice('audio','声音',{keep:'保留首条音轨',mute:'静音'})]),
  soundClip: moving('音频剪辑','audio','从音视频裁出声音，调节音量和淡入淡出。','导出双声道 WAV，最长 10 分钟。淡入和淡出各不超过片段一半，音量过高可能失真。','导出声音',[
    ...range,num('volume','音量（%）',100,0,200),num('fade','淡入和淡出（秒）',0,0,10,.01)],1,1,'audio/*,.flac,.m4a,'+video),
  makeGif: moving('制作 GIF','animation','从视频截取循环播放的 GIF 动图。','片段最长 30 秒。画面越大、帧率越高，文件越大。总像素预算按最长边的平方乘帧数估算。','生成 GIF',[
    range[0],num('seconds','截取时长（秒）',3,.1,30,.01),num('width','最长边（像素）',480,96,960),num('fps','每秒帧数',10,1,24)]),
  frames: moving('动图拆帧','split','将 GIF、动画 WebP 或 APNG 拆成 PNG。','从第 1 帧起编号。压缩包包含逐帧图片及每帧时长，最多提取 200 帧。','提取画面',[
    num('first','起始帧',1,1,1000),num('amount','最多提取帧数',30,1,200)],1,1,'image/gif,image/webp,image/png,.apng'),
  inspect: moving('媒体信息','list','查看图片参数、视频编码、帧率和音轨。','读取可用的图片文件头、常见拍摄和生成参数，或音视频容器、码率、轨道信息。由电脑处理。','读取信息',[],1,1,media),
  statistics: library('媒体库统计','stats','浏览导入趋势、文件大小和热门标签。','每个文件统计一次，包含组内成员和失效记录。文件大小取登记值。发布者、标签和来源网站分别计数。','生成统计',[],0),
  audit: library('媒体库体检','tasks','列出资料缺失、小尺寸图片和大文件。','依据已登记的文件状态和单个文件资料筛查。组上的标注不算作成员标注。不会扫描磁盘或自动修改作品。','开始体检',[
    choice('focus','列出哪些文件',{all:'全部问题',missing:'文件失效',no_source:'无来源',no_tag:'无标签',no_author:'无发布者',small:'图片短边过小',large:'大文件'}),
    num('small','短边小于（像素）',480,1,8000),num('large','文件至少（MiB）',100,1,8192)],0),
  packageMedia: library('自定义导出','folder','按发布者或组打包，可附带标签和来源。','最多 120 个库内文件，共 4 GiB。多位发布者按名称排序取第一位。编号遵循选择顺序，同名自动避让。','生成压缩包',[
    choice('folder','文件夹',{author:'按发布者',group:'按组',type:'按类型',flat:'不分文件夹'}),
    choice('naming','命名方式',{number:'按顺序编号',original:'原文件名',alias:'优先使用别名'}),
    choice('metadata','整理资料',{no:'仅媒体',yes:'附带 JSON 资料'})],1,120)
};

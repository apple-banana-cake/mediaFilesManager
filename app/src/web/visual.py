"""Local thumbnail features and text-to-example retrieval. No model or network calls."""
import colorsys
import datetime
import itertools
import heapq
import json
import math
import re

from PIL import Image, ImageOps, ImageStat

from ..tag_search import matches_spelling, spelling_query
from .thumb_index import Scan
from .tool_images import FORMATS, check_image

# Hue buckets, two grayscale buckets, luminance, saturation and local contrasts.
COLORS = ("红色","橙色","黄色","黄绿","绿色","青绿","青色","天蓝","蓝色","靛蓝","紫色","粉色")
STYLE = ("明亮","暗调","鲜艳","柔和","高对比","低对比","细腻","简洁","暖色","冷色","黑白")
SYNONYMS = {"清新":"明亮","黑暗":"暗调","昏暗":"暗调","明快":"明亮","低饱和":"柔和","浓烈":"鲜艳",
            "冷调":"冷色","暖调":"暖色","暖色调":"暖色","冷色调":"冷色","极简":"简洁","宁静":"柔和",
            "安静":"柔和","单色":"黑白","复杂":"细腻","高饱和":"鲜艳","暗色":"暗调","蓝调":"蓝色"}


def features(image):
    sample = image.convert("RGB").resize((20, 20), Image.Resampling.BILINEAR)
    values = sample.get_flattened_data() if hasattr(sample, "get_flattened_data") else sample.getdata()
    hist = [0.] * 14
    saturation = heat = 0.
    for red, green, blue in values:
        h, s, v = colorsys.rgb_to_hsv(red, green, blue)
        saturation += s
        heat += (red-blue)/255
        if s < .13 or v < 24:
            hist[12 + int(v >= 128)] += 1
        else:
            tip = h*12
            index = int(tip)
            hist[index % 12] += 1 - (tip-index)
            hist[(index+1) % 12] += tip-index
    gray = sample.convert("L")
    stats = ImageStat.Stat(gray)
    light = stats.mean[0]/255
    deviation = min(1.,stats.stddev[0]/78)
    cells = gray.resize((5,5),Image.Resampling.BOX).tobytes()
    layout = tuple((n/255-light)/max(.25,deviation) for n in cells)
    pixels = gray.tobytes()
    edges = sum(abs(pixels[i]-pixels[i-1])+abs(pixels[i]-pixels[i-20])
                for i in range(21,400) if i%20)/722
    detail = min(1.,edges/36)
    vivid = saturation/400
    warm = max(0.,min(1.,.5+heat/400))
    style = (light,1-light,vivid,1-vivid,deviation,1-deviation,detail,1-detail,warm,1-warm,1-vivid)
    return tuple(n/400 for n in hist),layout,style


def weights(focus):
    return {"layout": (.1, .8, .1), "style": (.3, .1, .6), "color": (.85, .05, .1)}.get(focus, (.4, .3, .3))


def match(left,right,focus):
    palette=sum(min(a,b) for a,b in zip(left[0],right[0]))
    composition=max(0.,1-math.sqrt(sum((a-b)**2 for a,b in zip(left[1],right[1]))/25)*1.8)
    mood=max(0.,1-sum(abs(a-b) for a,b in zip(left[2],right[2]))/len(STYLE)*1.6)
    return sum(a*b for a,b in zip(weights(focus),(palette,composition,mood)))


def nearest(batch, examples, focus):
    """Pick the closest example in bounded blocks. Score the winner with the original arithmetic."""
    if not examples:
        return [None] * len(batch)
    if len(examples) == 1:
        return examples * len(batch)
    try:
        import numpy as np
    except ImportError:
        return [max(examples, key=lambda e: match(e, row, focus)) for row in batch]
    left = np.asarray([h + l + s for h, l, s in batch])[:, None, :]
    right = np.asarray([h + l + s for h, l, s in examples])
    palette = np.minimum(left[:, :, :14], right[:, :14]).sum(axis=2)
    diff = left[:, :, 14:] - right[:, 14:]
    layout = np.maximum(0., 1 - np.sqrt((diff[:, :, :25]**2).sum(axis=2)/25)*1.8)
    style = np.maximum(0., 1 - np.abs(diff[:, :, 25:]).sum(axis=2)/len(STYLE)*1.6)
    a, b, c = weights(focus)
    scores = a*palette + b*layout + c*style
    return [examples[i] for i in scores.argmax(axis=1)]


def candidates(scan, rows, examples, focus):
    for page, data in scan.batches(rows):
        valid = [item for item in data if item is not None]
        winners = iter(nearest(valid, examples, focus) if valid else ())
        for row, item in zip(page, data):
            yield row, item, next(winners) if item is not None else None


def parse(text):
    cues=[]
    for name in sorted((*SYNONYMS,*COLORS,*STYLE),key=len,reverse=True):
        if name in text:
            cues.append(SYNONYMS.get(name,name))
            text=text.replace(name," ")
    terms=[part for word in re.split(r"[\s,，、]+",text.casefold()) if (part:=word.strip("的"))]
    return list(dict.fromkeys(cues)),terms[:8]


def cue_score(data,cue):
    if cue in STYLE:
        return data[2][STYLE.index(cue)]
    i=COLORS.index(cue)
    return min(1.,2*data[0][i]+.65*(data[0][(i+1)%12]+data[0][(i-1)%12]))


def describe(data):
    color=max(range(14),key=data[0].__getitem__)
    tone="明亮" if data[2][0]>.58 else "暗调" if data[2][0]<.4 else "中间调"
    return (COLORS[color] if color<12 else "中性色")+" · "+tone


def concepts(row):
    return set(json.loads(row["tags"] or "[]"))


def contains(row,terms):
    words=" ".join(str(row[k] or "") for k in ("name","tags","aliases","authors")).casefold()
    names = None
    for term in terms:
        if term in words:
            continue
        query = spelling_query(term)
        if not query:
            return False
        if names is None:
            names = json.loads(row["tags"]) + json.loads(row["aliases"])
        if not any(matches_spelling(name, query) for name in names):
            return False
    return True


def search(job,report):
    query=job.options.get("query","")
    if not isinstance(query,str) or len(query)>160:
        raise ValueError("请把检索描述限制在 160 字内。")
    focus=job.choice("focus",["mix","style","layout","color"])
    theme=job.choice("exhibit",["none","season","color","tag","author"])
    with Scan(job.db, job.check) as scan:
        _search(job, report, scan, query, focus, theme)


def _search(job, report, scan, query, focus, theme):
    today=datetime.date.today()
    seed=today.toordinal()
    cues,terms=parse(query)
    anchor=job.sources[0][0] if job.sources else None
    tags=set()
    reference=None
    title=""
    subject=None
    if theme!="none":
        if job.sources or query.strip():
            raise ValueError("生成主题展览前请清空参考图和描述。要按图文查找，请选择自由检索。")
        if theme=="season":
            season=today.month%12//3
            title="冬春夏秋"[season]+"季 · 历年同期入库"
        elif theme=="color":
            tones=set()
            for data in scan.page(list(itertools.islice(job.db.tool_scan("colors"), 96))):
                if data is None:
                    continue
                hist = data[0]
                index=max(range(14),key=hist.__getitem__)
                if index<12 and hist[index]>=.11:
                    tones.add(COLORS[index])
            choices=sorted(tones) or ["黑白"]
            cue=choices[seed%len(choices)]
            title="今日色彩 · "+cue
            cues=[cue]
        else:
            subject=job.db.exhibit_subject(theme,seed)
            if not subject:
                raise ValueError("没有可展示的图片，请先为图片添加标签或发布者。")
            title=("今日发布者" if theme=="author" else "今日话题")+" · "+subject["name"]
    elif job.sources:
        try:
            with Image.open(job.files[0],formats=FORMATS) as im:
                check_image(im,job.files[0])
                reference=features(ImageOps.exif_transpose(im))
        except (OSError,Image.DecompressionBombError):
            raise ValueError("请提供可读取的参考图。") from None
        if anchor:
            tags={t["name"] for t in job.db.get_tags_for_media(anchor)}
    elif not (terms or cues):
        raise ValueError("请提供参考图、填写描述或选择主题展览。")

    # Text retrieves examples from this library. Pool a bounded set of prototypes, including their
    # co-occurring tags, to retrieve visually related pictures with no literal text match.
    examples=[]
    related=set()
    if terms:
        for row in job.db.tool_scan("visual"):
            job.check()
            if not contains(row,terms):
                continue
            example = scan.page([row])[0]
            if example is None:
                continue
            examples.append(example)
            related.update(sorted(concepts(row))[:128])
            if len(examples)>=24:
                break
        if not examples:
            report(job,[],lambda n:"库内没有匹配描述的样例。请尝试已有标签、别名、发布者，或使用冷色、明亮等画面词。")
            return
    best=[]
    skipped = 0

    def eligible():
        full = terms or subject or theme == "season" or anchor
        for checked, row in enumerate(job.db.tool_scan("visual" if full else "colors"), 1):
            job.check()
            if checked % 100 == 0:
                job.progress(0, 1, f"已比对 {checked} 张图")
            if row["id"] == anchor:
                continue
            if theme == "season":
                try:
                    if int(row["imported_at"][5:7]) % 12 // 3 != season:
                        continue
                except (ValueError, TypeError):
                    continue
            if subject and subject["id"] not in json.loads(row["author_ids" if theme=="author" else "tag_ids"]):
                continue
            yield row

    for row, data, winner in candidates(scan, eligible(), examples, focus):
        mid = row["id"]
        if data is None:
            skipped += 1
            continue
        reasons=[]
        scores=[]
        if cues:
            strengths=[cue_score(data,cue) for cue in cues]
            if any(score < (.21 if cue in COLORS else .42) for score,cue in zip(strengths,cues)):
                continue
            scores.append(sum(strengths)/len(strengths))
            reasons.append("匹配 "+"、".join(cues[:3]))
        if reference:
            similarity=match(reference,data,focus)
            common=tags.intersection(concepts(row)) if tags else set()
            scores.append(similarity if not common else .85*similarity+.15)
            reasons.append({"style":"风格","layout":"构图","color":"色调","mix":"画面"}[focus]+f"接近度 {similarity:.0%}")
            if common:
                reasons.append("共同标签 "+"、".join(sorted(common)[:2]))
        if terms:
            if contains(row,terms):
                scores.append(1.)
                reasons.append("资料匹配")
            else:
                affinity=match(winner,data,focus)
                common=related.intersection(concepts(row))
                if affinity<.62 and not common:
                    continue
                scores.append(.72*affinity+(.18 if common else 0))
                reasons.append("关联标签 "+"、".join(sorted(common)[:2]) if common else "接近库内样例")
        score=sum(scores)/len(scores) if scores else 1.
        if not reasons:
            reasons.append(title)
        # Rotate ties daily while keeping a stable order for every page of a result.
        rank=(score,((mid+seed)*2654435761)%2**32,mid," · ".join([*reasons,describe(data)]))
        if len(best)<(180 if theme=="none" else 36):
            heapq.heappush(best,rank)
        elif rank>best[0]:
            heapq.heapreplace(best,rank)
    best.sort(reverse=True)
    if title:
        job.result["exhibit"]=title
    report(job,((mid,why) for _,_,mid,why in best),
           lambda count:f"{title or '本地检索'} · 展示 {count} 张，跳过 {skipped} 张无可用缩略图的图片。")

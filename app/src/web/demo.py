"""Disposable generated fixtures for the explicit --demo preview."""

import math
import tempfile
from pathlib import Path


def prepare_demo():
    # Redirect every path before opening any application data.
    from .. import paths, settings
    sandbox = tempfile.TemporaryDirectory(prefix="mfm_demo_")
    paths.DATA_DIR = Path(sandbox.name)
    paths.MEDIA_DIR = paths.DATA_DIR / "media"
    paths.THUMBS_DIR = paths.DATA_DIR / "thumbs"
    paths.DB_PATH = paths.DATA_DIR / "library.db"
    paths.SETTINGS_PATH = paths.DATA_DIR / "settings.json"
    settings._cache = None
    paths.MEDIA_DIR.mkdir()
    image_dir = paths.MEDIA_DIR / "image"
    image_dir.mkdir()
    paths.THUMBS_DIR.mkdir()
    from PIL import Image, ImageDraw
    from ..db import Database
    from ..importer import generate_thumbnail
    db = Database()
    titles = ["暮色山脊", "潮汐之间", "旷野来信", "湖面微光", "落日余温", "蓝色时刻", "远山有雾", "沙丘之上", "温柔轨迹", "夜航星河", "海岸漫步", "林间回声", "慢慢入秋", "光的形状", "日落之前", "山海之间", "云的旅程", "静谧午后"]
    palettes = [("#e7d0b7", "#a88c70", "#5c716a"), ("#bfd1d3", "#76979d", "#38535d"),
                ("#ddd6b8", "#93947a", "#566155"), ("#d2c9be", "#938397", "#57566e"),
                ("#ecc5a7", "#c98268", "#805a53"), ("#b1c6d6", "#7a99ad", "#3a596c")]
    cat = db.get_or_create_category("主题")
    tags = [db.get_or_create_tag(v, cat) for v in ("自然", "旅行", "灵感", "风景")]
    authors = [db.get_or_create_author(v) for v in ("林间", "陈屿", "Mori Studio")]
    for index, title in enumerate(titles):
        width, height = 800, (600 if index % 3 else 1000)
        colors = palettes[index % len(palettes)]
        image = Image.new("RGB", (width, height), colors[0])
        draw = ImageDraw.Draw(image)
        draw.ellipse((500, height * .12, 610, height * .12 + 110), fill="#f9edcc")
        for layer in range(3):
            points = [(x, height * (.42 + layer * .15) + math.sin(x / (140 + layer * 20) + index + layer) * (60 + layer * 15)) for x in range(-10, width + 11, 10)]
            draw.polygon([(-10, height), *points, (width + 10, height)], fill=colors[min(layer, 2)])
        target = image_dir / f"demo-{index}.jpg"
        image.save(target)
        mid = db.insert_media(target.name, paths.to_rel(target), title + ".jpg", "image", target.stat().st_size, width, height)
        generate_thumbnail(target, "image", mid)
        db.add_tags_to_medias([mid], [tags[index % len(tags)]])
        db.add_authors_to_medias([mid], [authors[index % len(authors)]])
        if index % 4 == 0:
            snap = db.annotation_snapshot([mid])
            snap[mid]["favorite"] = 1
            db.restore_annotations(snap)
    for aid in authors:
        db.set_author_profile(aid, "演示发布者，作品为临时生成的合成媒体。", ["个人创作"])
    for section in range(6):
        cid = db.get_or_create_category(f"演示分类 {section + 1}")
        for index in range(30):
            db.get_or_create_tag(f"标签 {section * 30 + index + 1:03}", cid)
    db.create_group("图片组 · 阅读演示", [1, 2, 3, 4, 5])
    db.close()
    return sandbox

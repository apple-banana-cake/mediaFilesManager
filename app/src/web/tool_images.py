"""Bounded still-image and animated-image operations for tool jobs."""
import math
import zipfile

from PIL import Image, ImageChops, ImageFilter, ImageOps, UnidentifiedImageError

FORMATS = ("PNG", "JPEG", "WEBP", "GIF", "BMP", "TIFF", "ICO")
if "AVIF" in Image.registered_extensions().values():
    FORMATS += ("AVIF",)
PIXELS = 24_000_000
LANCZOS = Image.Resampling.LANCZOS


def check_image(image, path):
    if image.format not in FORMATS or image.width * image.height > PIXELS or path.stat().st_size > 96 * 1024**2:
        raise ValueError("请使用常见图片格式，单张不超过 2400 万像素和 96 MiB。")


def read(path, edge=None):
    with Image.open(path, formats=FORMATS) as im:
        check_image(im, path)
        if getattr(im, "is_animated", False):
            raise ValueError("此工具仅处理静态图片。要导出动图的单帧，请使用「动图拆帧」。")
        if edge:
            im.thumbnail((edge, edge), LANCZOS)
        return ImageOps.exif_transpose(im).convert("RGBA")


def flat(image, color="white"):
    dest = Image.new("RGB", image.size, color)
    dest.paste(image, mask=image.getchannel("A"))
    return dest


def inspect(job):
    path = job.files[0]
    try:
        im = Image.open(path, formats=FORMATS)
    except UnidentifiedImageError:
        return False
    with im:
        check_image(im, path)
        exif = im.getexif()
        facts = [["格式", im.format], ["原始像素", f"{im.width} × {im.height}"], ["颜色模式", im.mode],
                 ["透明通道或透明色", "有" if "A" in im.mode or "transparency" in im.info else "无"],
                 ["内嵌色彩配置", "有" if im.info.get("icc_profile") else "无"],
                 ["文件字节数", path.stat().st_size]]
        for tag, label in [(271, "厂商"), (272, "相机"), (274, "方向编号"), (305, "软件"), (306, "修改日期")]:
            if exif.get(tag):
                facts.append([label, str(exif[tag])[:200]])
        for key in ("parameters", "prompt", "Software", "Description", "Comment"):
            if im.info.get(key):
                facts.append([key, str(im.info[key])[:4000]])
        job.result.update(facts=facts, message="读取文件头中的信息，未写入或修改文件。")
    return True


def compare(job):
    images = [read(path, 1920) for path in job.files]
    w, h = max(im.width for im in images), max(im.height for im in images)
    fitted = [ImageOps.pad(im, (w, h), LANCZOS, color=(0, 0, 0, 0)) for im in images]
    diff = ImageChops.difference(*fitted)
    # Include transparency changes, even for two white pixels on the preview background.
    delta = ImageChops.lighter(diff.convert("RGB"), diff.getchannel("A").convert("RGB"))
    delta = delta.point(lambda value: min(value * 4, 255))
    urls = []
    for index, image in enumerate([*fitted, delta]):
        output = job.out / f"view-{index}.png"
        image.save(output)
        urls.append(job.url(output))
    job.result.update(views=urls, download=urls[-1], message="等比居中对齐，最长边 1920 像素。差异图将颜色和透明度差放大 4 倍，越亮差别越大。")


def palette(job):
    im = read(job.files[0], 1600)
    preview = job.out / "palette.png"
    im.save(preview)
    im.thumbnail((240, 240))
    colors = flat(im).quantize(colors=job.number("amount", 6, 3, 12))
    rgb = colors.getpalette()
    swatches = []
    for count, index in sorted(colors.getcolors(), reverse=True):
        swatches.append(["#%02X%02X%02X" % tuple(rgb[index*3:index*3+3]), round(100*count/(im.width*im.height), 1)])
    job.result.update(preview=job.url(preview), swatches=swatches, message="点击画面取色，或点色卡复制色值。透明区域按白底计算。")
    target = job.out / "色卡.txt"
    target.write_text("\n".join(f"{hex_value}  {share}%" for hex_value, share in swatches), encoding="utf-8")
    job.output(target, job.result["message"])


def collage(job):
    layout = job.choice("layout", ["grid", "vertical", "horizontal"])
    count = len(job.files)
    gap = job.number("gap", 8, 0, 120)
    edge = job.number("edge", 600, 64, 3000)
    cols = min(count, job.number("columns", 3, 1, 12)) if layout == "grid" else (count if layout == "horizontal" else 1)
    rows = math.ceil(count / cols)
    boxes = []
    for file in job.files:
        job.check()
        with Image.open(file, formats=FORMATS) as im:
            check_image(im, file)
            w, h = im.size
            if im.getexif().get(274) in (5, 6, 7, 8):
                w, h = h, w
            boxes.append((edge, max(1, round(edge*h/w))) if layout == "vertical" else
                         (max(1, round(edge*w/h)), edge) if layout == "horizontal" else (edge, edge))
    width = sum(w for w, h in boxes[:cols]) + gap*(cols-1)
    height = sum(h for w, h in boxes[::cols]) + gap*(rows-1)
    if width*height > PIXELS or max(width, height) > 32000:
        raise ValueError("拼接结果过大，请减小单格尺寸或图片数量。")
    canvas = Image.new("RGB", (width, height), "white")
    x = y = 0
    for index, (file, box) in enumerate(zip(job.files, boxes)):
        job.check()
        tile = ImageOps.contain(read(file), box, LANCZOS)
        canvas.paste(tile, (x+(box[0]-tile.width)//2, y+(box[1]-tile.height)//2), tile)
        x += box[0] + gap
        if (index+1) % cols == 0:
            x, y = 0, y + box[1] + gap
        job.progress(index+1, count, "正在拼接")
    save_png(job, canvas, "拼图")


def save_png(job, image, name):
    target = job.out / (name + ".png")
    image.save(target)
    job.output(target, f"{name} · {image.width} × {image.height} 像素", True)


def crop(job):
    im = read(job.files[0])
    if job.choice("trim", ["none", "white", "black"]) != "none":
        rgb = flat(im)
        bounds = ImageChops.difference(rgb, Image.new("RGB", im.size, job.options["trim"])).point(
            lambda c: 255 if c > 12 else 0).getbbox()
        if bounds:
            im = im.crop(bounds)
    x, y = [job.number(k, 0, 0, 1000000) for k in ("x", "y")]
    w, h = [job.number(k, 0, 0, 1000000) for k in ("width", "height")]
    w, h = w or im.width-x, h or im.height-y
    if min(w, h) < 1 or x+w > im.width or y+h > im.height:
        raise ValueError(f"裁剪区域超出了当前画面（{im.width} × {im.height}）。")
    save_png(job, im.crop((x, y, x+w, y+h)), "裁剪")


def wallpaper(job):
    size = job.number("width", 1920, 32, 7680), job.number("height", 1080, 32, 7680)
    if size[0]*size[1] > PIXELS:
        raise ValueError("壁纸不能超过 2400 万像素。")
    im = read(job.files[0])
    bg = ImageOps.fit(flat(im), size, LANCZOS)
    if job.choice("fit", ["blur", "fill"]) == "blur":
        bg = bg.filter(ImageFilter.GaussianBlur(max(size)/48))
        tile = ImageOps.contain(im, size, LANCZOS)
        bg.paste(tile, ((bg.width-tile.width)//2, (bg.height-tile.height)//2), tile)
    save_png(job, bg, "壁纸")


def convert(job):
    fmt = job.choice("format", ["webp", "jpg", "png"])
    quality = job.number("quality", 90, 1, 100)
    edge = job.number("edge", 0, 0, 12000)
    count = len(job.files)
    target = job.out / ("转换.zip" if count > 1 else "转换." + fmt)
    archive = zipfile.ZipFile(target, "w") if count > 1 else None
    try:
        for i, path in enumerate(job.files, 1):
            job.check()
            im = read(path, edge or None)
            if fmt == "jpg":
                im = flat(im)
            im.info.clear()
            if archive:
                with archive.open(f"{i:03}.{fmt}", "w") as dest:
                    im.save(dest, format="JPEG" if fmt == "jpg" else fmt.upper(), quality=quality)
                if target.stat().st_size > 512 * 1024**2:
                    raise ValueError("结果超过 512 MiB，请分批处理。")
            else:
                im.save(target, quality=quality)
            job.progress(i, count, "正在转换")
    finally:
        if archive:
            archive.close()
    job.output(target, f"已转换 {count} 张图片 · {fmt.upper()}", count == 1)


def split(job):
    im = read(job.files[0])
    cols = job.number("columns", 1, 1, 20)
    rows = job.number("rows", 2, 1, 100)
    if cols > im.width or rows > im.height or not 2 <= cols*rows <= 200:
        raise ValueError("请切分为 2 到 200 块，每块至少 1 像素。")
    target = job.out / "分割.zip"
    with zipfile.ZipFile(target, "w") as archive:
        for i in range(cols*rows):
            job.check()
            y, x = divmod(i, cols)
            part = im.crop((im.width*x//cols, im.height*y//rows, im.width*(x+1)//cols, im.height*(y+1)//rows))
            with archive.open(f"{i+1:03}.png", "w") as dest:
                part.save(dest, format="PNG")
    job.output(target, f"已按从左到右、从上到下的顺序切成 {cols*rows} 块。")


def frames(job):
    first = job.number("first", 1, 1, 1000)
    amount = job.number("amount", 30, 1, 200)
    with Image.open(job.files[0], formats=("GIF", "PNG", "WEBP")) as im:
        check_image(im, job.files[0])
        if not getattr(im, "is_animated", False):
            raise ValueError("请使用 GIF、动画 WebP 或 APNG 动图。")
        target = job.out / "动图拆帧.zip"
        times = []
        with zipfile.ZipFile(target, "w") as archive:
            for i in range(1, first + amount):
                job.check()
                if i*im.width*im.height > 150_000_000:
                    raise ValueError("累计解码像素过多，请减小起始帧或提取数量。")
                try:
                    im.seek(i-1 + int(bool(im.info.get("default_image"))))
                except EOFError:
                    break
                if i < first:
                    continue
                frame = im.convert("RGBA")
                times.append(f"{i:04}.png\t{im.info.get('duration', '未知')}")
                with archive.open(f"{i:04}.png", "w") as dest:
                    frame.save(dest, format="PNG")
                if i == first:
                    frame.thumbnail((900, 900))
                    frame.save(job.out / "frame.png")
                job.progress(len(times), amount, "正在拆帧")
            archive.writestr("时长.txt", "文件名\t毫秒\n" + "\n".join(times))
        if not times:
            raise ValueError("起始帧超过动图长度。")
        job.result["preview"] = job.url(job.out / "frame.png")
        job.output(target, f"从第 {first} 帧起提取了 {len(times)} 帧。预览为第一张。")


def run(job):
    try:
        {"compare": compare, "palette": palette, "collage": collage, "crop": crop, "wallpaper": wallpaper,
         "convertPictures": convert, "split": split, "frames": frames}[job.tool](job)
    except UnidentifiedImageError:
        raise ValueError("无法读取该图片，请检查格式。") from None

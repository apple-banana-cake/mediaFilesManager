"""FFmpeg tools using the same local-file input restrictions as desktop playback."""
import io
import itertools
import json
import math
import subprocess
import time

from PIL import Image, ImageDraw, ImageOps, ImageStat

from .. import paths
from .playback import INPUT_OPTIONS, _run


def binary(name):
    path = paths.find_tool(name)
    if not path:
        raise ValueError(f"未找到 {name}，请在程序的 bin 目录配置后重试。")
    return path


def probe(job, path):
    data = _run([binary("ffprobe"), *INPUT_OPTIONS, "-of", "json", "-show_entries",
                 "format=duration,format_name,bit_rate:stream=codec_name,codec_type,width,height,channels,sample_rate,avg_frame_rate,duration",
                 str(path)], job.cancel.is_set)
    info = json.loads(data)
    streams = info.get("streams", [])
    metadata = info.get("format", {})
    duration = float(metadata.get("duration") or next((s["duration"] for s in streams if s.get("duration")), 0))
    if not math.isfinite(duration) or duration < 0:
        raise ValueError("无法确定时长。")
    if any(s.get("width", 0)*s.get("height", 0) > 36_000_000 for s in streams):
        raise ValueError("视频分辨率过高。")
    if job.tool == "inspect":
        facts = [["容器格式", metadata.get("format_name", "未知")], ["时长", f"{duration:.3f} 秒" if duration else "未知"],
                 ["文件字节数", path.stat().st_size], ["总码率", f"{int(metadata.get('bit_rate', 0))//1000} kb/s"]]
        for index, track in enumerate(streams[:32], 1):
            parts = [track.get("codec_name", "未知")]
            if track.get("codec_type") == "video":
                parts.append(f"{track.get('width')} × {track.get('height')}")
                a, _, b = track.get("avg_frame_rate", "0/0").partition("/")
                if b and int(b):
                    parts.append(f"{int(a)/int(b):.2f} 帧/秒")
            if track.get("codec_type") == "audio":
                parts.append(f"{track.get('sample_rate')} Hz · {track.get('channels')} 声道")
            facts.append([f"轨道 {index}", " · ".join(parts)])
        job.result.update(facts=facts, message="已读取容器及轨道信息。")
    elif not duration:
        raise ValueError("无法确定片段时长，请更换文件。")
    return duration


def frame(job, path, seconds):
    data = _run([binary("ffmpeg"), "-nostdin", *INPUT_OPTIONS, "-ss", f"{seconds:.6f}", "-threads", "2",
                 "-i", str(path), "-map", "0:V:0", "-frames:v", "1", "-an",
                 "-vf", "scale=384:216:force_original_aspect_ratio=decrease", "-f", "image2pipe",
                 "-vcodec", "png", "pipe:1"], job.cancel.is_set)
    with Image.open(io.BytesIO(data)) as im:
        return im.convert("RGB")


def sheet(job, duration):
    cols = job.number("columns", 3, 1, 6)
    rows = job.number("rows", 3, 1, 6)
    count = rows * cols
    canvas = Image.new("RGB", (cols*392+8, rows*248+8), "#14202a")
    draw = ImageDraw.Draw(canvas)
    for i in range(count):
        job.check()
        t = duration * (i + .5) / count
        picture = frame(job, job.files[0], t)
        x, y = 8+i%cols*392, 8+i//cols*248
        canvas.paste(ImageOps.pad(picture, (384, 216), color="black"), (x, y))
        draw.text((x+6, y+221), f"{int(t//3600):02}:{int(t//60%60):02}:{t%60:06.3f}", fill="white")
        job.progress(i+1, count, "正在提取画面")
    output = job.out / "视频图集.jpg"
    canvas.save(output, quality=92)
    job.output(output, f"共 {count} 帧 · 标注的是采样时间", True)


def matches(job):
    import imagehash
    threshold = job.number("distance", 8, 0, 20)
    samples = []
    for i, path in enumerate(job.files, 1):
        duration = probe(job, path)
        samples.append((duration, []))
        for k, ratio in enumerate((.1, .3, .5, .7, .9)):
            job.check()
            picture = frame(job, path, duration * ratio)
            samples[-1][1].append((imagehash.phash(picture), ImageStat.Stat(picture).mean))
            job.progress((i-1)*5+k+1, len(job.files)*5, f"正在核对第 {i} 份视频")
    pairs = []
    for a, b in itertools.combinations(range(len(samples)), 2):
        length, left = samples[a]
        other, right = samples[b]
        if abs(length-other) > max(.4, min(length, other)*.04):
            continue
        hits = [p-q for (p, c), (q, d) in zip(left, right) if p-q <= threshold and math.dist(c, d) <= 54]
        if len(hits) >= 4:
            pairs.append([a+1, b+1, len(hits)])
    job.result.update(pairs=pairs, refs=[mid for mid, _ in job.sources],
                      message=f"核对 {len(samples)} 份视频，找到 {len(pairs)} 对候选。仅比较画面和时长，声音可能不同。")


def encode(job, duration):
    start = job.number("start", 0, 0, 864000, decimal=True)
    length = job.number("seconds", 5, .1, 600, decimal=True)
    if start >= duration:
        raise ValueError(f"起点超出文件时长（{duration:.2f} 秒）。")
    length = min(length, duration-start)
    cmd = [binary("ffmpeg"), "-nostdin", *INPUT_OPTIONS, "-ss", str(start), "-threads", "2",
           "-i", str(job.files[0]), "-t", str(length), "-map_metadata", "-1", "-map_chapters", "-1"]
    if job.tool == "soundClip":
        output = job.out / "音频片段.wav"
        volume = job.number("volume", 100, 0, 200)
        fade = min(job.number("fade", 0, 0, 10, decimal=True), length/2)
        audio_filter = f"volume={volume/100}"
        if fade:
            audio_filter += f",afade=t=in:d={fade},afade=t=out:st={length-fade}:d={fade}"
        cmd += ["-map", "0:a:0", "-vn", "-af", audio_filter, "-ac", "2", "-ar", "44100", "-c:a", "pcm_s16le"]
    elif job.tool == "videoClip":
        output = job.out / "视频片段.mp4"
        cmd += ["-map", "0:V:0"]
        if job.choice("audio", ["keep", "mute"]) == "keep":
            cmd += ["-map", "0:a:0?", "-c:a", "aac", "-ac", "2"]
        cmd += ["-vf", "scale='min(1920,iw)':'min(1920,ih)':force_original_aspect_ratio=decrease:force_divisible_by=2",
                "-c:v", "libx264", "-threads", "2", "-pix_fmt", "yuv420p", "-crf", "19",
                "-preset", "veryfast", "-fpsmax", "60", "-movflags", "+faststart"]
    else:
        output = job.out / "片段.gif"
        width = job.number("width", 480, 96, 960)
        fps = job.number("fps", 10, 1, 24)
        if length > 30 or length*fps*width*width > 120_000_000:
            raise ValueError("GIF 最长 30 秒，请缩短片段或调低帧率和尺寸。")
        cmd += ["-map", "0:V:0", "-an", "-vf",
                f"fps={fps},scale={width}:{width}:force_original_aspect_ratio=decrease:flags=lanczos,"
                "split[a][b];[a]palettegen=stats_mode=single[p];[b][p]paletteuse=new=1", "-loop", "0"]
    job.progress(10, 100, "正在生成片段")
    with subprocess.Popen([*cmd, str(output)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
        try:
            deadline = time.monotonic() + 300
            while process.poll() is None:
                if job.cancel.wait(.2):
                    job.check()
                if time.monotonic() >= deadline or (output.exists() and output.stat().st_size > 512*1024**2):
                    raise ValueError("片段处理超时或超过 512 MiB，请缩短片段。")
            if process.returncode or not output.exists() or output.stat().st_size < 44:
                raise ValueError("片段生成失败，请检查格式、音轨和起止位置。")
            if output.stat().st_size > 512*1024**2:
                raise ValueError("片段超过 512 MiB，请缩短片段。")
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
    job.output(output, f"截取范围 {start:.2f} – {start+length:.2f} 秒 · {output.suffix[1:].upper()}", True)
    if job.tool == "videoClip" and job.options.get("sample") is True:
        # Qt WebEngine builds without H.264 can still preview the exported clip.
        try:
            data = _run([binary("ffmpeg"), "-nostdin", *INPUT_OPTIONS, "-i", str(output), "-t", str(min(15, length)),
                         "-vf", "scale='min(720,iw)':-2", "-c:v", "libvpx", "-threads", "2",
                         "-deadline", "realtime", "-cpu-used", "6", "-b:v", "1M", "-c:a", "libvorbis",
                         "-fs", str(8*1024**2), "-f", "webm", "pipe:1"], job.cancel.is_set)
            sample = job.out / "preview.webm"
            sample.write_bytes(data)
            job.result["sample"] = job.url(sample)
        except ValueError:
            pass  # The full MP4 is still available even if the optional codec is absent.


def run(job):
    if job.tool == "videoMatch":
        return matches(job)
    duration = probe(job, job.files[0])
    if job.tool == "sheet":
        sheet(job, duration)
    elif job.tool != "inspect":
        encode(job, duration)

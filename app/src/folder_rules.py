"""Pure folder-name parser; it never opens a media file or enumerates a directory."""

import re
from pathlib import Path

KEYS = {"发布者": "authors", "作者": "authors", "publisher": "authors", "author": "authors", "平台": "platforms",
        "platform": "platforms", "标签": "tags", "tag": "tags"}
TOKEN = re.compile(r"\[([^\[\]=]+)=([^\[\]]*)\]")


def parse_folder_name(name):
    result = {"authors": [], "platforms": [], "tags": []}
    matches = list(TOKEN.finditer(name))
    valid_starts = {match.start() for match in matches}
    for start in re.finditer(r"\[\s*(发布者|作者|平台|标签|publisher|author|platform|tag)\s*=", name, re.IGNORECASE):
        if start.start() not in valid_starts:
            raise ValueError(f"文件夹标记格式不完整：{name}")
    for match in matches:
        key = KEYS.get(match[1].strip().casefold())
        if not key:
            continue
        values = [v.strip() for v in re.split(r"[,，]", match[2]) if v.strip()]
        if not values:
            raise ValueError(f"文件夹标记不能为空：{match[0]}")
        if "=" in match[2]:
            raise ValueError(f"标记值不能包含等号：{match[0]}")
        result[key].extend(values)
    return result


def metadata_for_file(source, roots=None):
    source = Path(source).absolute()
    matches = [Path(root).absolute() for root in (roots or [])
               if source.is_relative_to(Path(root).absolute())]
    root = min(matches, key=lambda p: len(p.parts)) if matches else source.parent
    folders = [root]
    current = root
    for part in source.parent.relative_to(root).parts:
        current = current / part
        folders.append(current)
    result = {"authors": [], "platforms": [], "tags": []}
    for folder in folders:
        parsed = parse_folder_name(folder.name)
        if parsed["authors"]:
            result["authors"] = parsed["authors"]
        result["platforms"].extend(parsed["platforms"])
        result["tags"].extend(parsed["tags"])
    for key, values in result.items():
        seen = set()
        result[key] = []
        for value in values:
            if value.casefold() not in seen:
                result[key].append(value)
                seen.add(value.casefold())
    return result


def apply_metadata(database, media_id, metadata):
    tags = [database.get_or_create_tag(name) for name in metadata["tags"]]
    database.add_tags_to_medias([media_id], tags)
    authors = [database.get_or_create_author(name) for name in metadata["authors"]]
    for author_id in authors:
        database.set_author_profile(author_id, None, metadata["platforms"], append=True)
    database.add_authors_to_medias([media_id], authors)

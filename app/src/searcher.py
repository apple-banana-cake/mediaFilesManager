"""搜索逻辑：名称 + 标签（AND）+ 类型组合查询。"""

from dataclasses import dataclass, field, fields
from typing import List, Optional

PAGE_SIZE = 60


@dataclass
class SearchSpec:
    keyword: str = ""
    media_type: Optional[str] = None
    tag_ids: List[int] = field(default_factory=list)
    exclude_tag_ids: List[int] = field(default_factory=list)
    author_id: Optional[int] = None
    platform_id: Optional[int] = None
    collection: str = ""
    tag_mode: str = "all"
    orientation: str = ""
    min_size: int = 0
    max_size: int = 0
    min_width: int = 0
    min_height: int = 0
    min_duration: float = 0
    max_duration: float = 0

    @classmethod
    def from_dict(cls, value):
        if not isinstance(value, dict):
            raise ValueError("筛选条件必须是对象")
        defaults = cls()
        result = {}
        for definition in fields(cls):
            key = definition.name
            item = value.get(key, getattr(defaults, key))
            if key in ("tag_ids", "exclude_tag_ids"):
                if not isinstance(item, list) or any(type(v) is not int for v in item):
                    raise ValueError("标签筛选必须使用整数 ID 列表")
            elif key in ("author_id", "platform_id"):
                if item is not None and type(item) is not int:
                    raise ValueError("发布者和平台筛选 ID 无效")
            elif key.startswith(("min_", "max_")):
                if type(item) not in (int, float) or item < 0:
                    raise ValueError("数值筛选必须大于或等于零")
            elif not isinstance(item, str) and not (key == "media_type" and item is None):
                raise ValueError("文本筛选格式无效")
            result[key] = item
        return cls(**result)

    def is_empty(self) -> bool:
        return not (self.keyword or self.media_type or self.tag_ids or self.exclude_tag_ids
                    or self.author_id or self.platform_id or self.collection or self.orientation
                    or self.min_size or self.max_size or self.min_width or self.min_height
                    or self.min_duration or self.max_duration)

    def extra_filters(self):
        return dict(exclude_tag_ids=self.exclude_tag_ids or None, author_id=self.author_id,
                    platform_id=self.platform_id, collection=self.collection, tag_mode=self.tag_mode,
                    orientation=self.orientation, min_size=self.min_size, max_size=self.max_size,
                    min_width=self.min_width, min_height=self.min_height,
                    min_duration=self.min_duration, max_duration=self.max_duration)


def search(database, spec: SearchSpec, offset: int = 0, limit: int = PAGE_SIZE):
    return database.list_media(
        media_type=spec.media_type,
        keyword=spec.keyword or None,
        tag_ids=spec.tag_ids or None,
        offset=offset,
        limit=limit,
        **spec.extra_filters(),
    )


def count(database, spec: SearchSpec) -> int:
    return database.count_media(
        media_type=spec.media_type,
        keyword=spec.keyword or None,
        tag_ids=spec.tag_ids or None,
        **spec.extra_filters(),
    )


def tag_tree(database):
    """返回 [(category_id, category_name, [tag_row, ...]), ...]，未分类在末尾。"""
    categories = database.list_categories()
    tags = database.list_tags_with_category()
    groups = []
    for cat in categories:
        cat_tags = [t for t in tags if t["category_id"] == cat["id"]]
        groups.append((cat["id"], cat["name"], cat_tags))
    uncategorized = [t for t in tags if t["category_id"] is None]
    if uncategorized:
        groups.append((None, "未分类", uncategorized))
    return groups

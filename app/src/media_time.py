"""Original publication time, independent of the local import timestamp."""
from datetime import datetime, timezone


def normalize_published_at(value):
    if value is None or value == "":
        return None
    if not isinstance(value, str) or len(value) > 80:
        raise ValueError("上传时间无效")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError
        return parsed.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    except (ValueError, OverflowError):
        raise ValueError("上传时间必须是包含时区的有效日期") from None

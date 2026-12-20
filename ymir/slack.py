"""Reduce Slack notifications to text and a fixed set of host display rows."""
import re
from urllib.parse import urlsplit


def _text(value):
    if isinstance(value, dict):
        value = value.get("text")
    return value.strip() if isinstance(value, str) else ""


def _items(value):
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    return []


def _url(value):
    url = _text(value)
    try:
        parsed = urlsplit(url)
        if (parsed.scheme in ("http", "https") and parsed.hostname and parsed.username is None
                and not re.search(r"[\s\\\x00-\x1f]", url)):
            return url
    except ValueError:
        pass
    return ""


def _fallback(block):
    # Rich text and future containers can wrap several levels of display elements.
    stack = [block]
    parts = []
    while stack:
        node = stack.pop()
        value = _text(node) or _text(node.get("fallback")) or _text(node.get("alt_text"))
        if value:
            parts.append(value)
        else:
            stack.extend(reversed(_items(node.get("elements"))))
    return " ".join(parts)


def _rows(data):
    rows = []

    def add(kind, text, url=None):
        if text:
            rows.append({"kind": kind, "text": text, "url": url or ""})

    def element(item):
        url = _url(item.get("image_url") or item.get("url"))
        label = _text(item.get("text")) or _text(item.get("alt_text")) or url
        add("button" if url else "text", label, url)

    add("context", _text(data.get("pretext")))
    add("context", _text(data.get("author_name")))
    add("header", _text(data.get("title")), _url(data.get("title_link")))
    add("text", _text(data.get("text")))
    for field in _items(data.get("fields")):
        add("field", "\n".join(filter(None, (_text(field.get("title")), _text(field.get("value"))))))
    for block in _items(data.get("blocks")):
        kind = block.get("type")
        if kind == "divider":
            add("divider", "---")
        elif kind == "image":
            element(block)
        elif kind in ("context", "actions"):
            for item in _items(block.get("elements")):
                element(item)
        elif kind == "section":
            add("text", _text(block.get("text")))
            for field in _items(block.get("fields")):
                add("field", _text(field))
            if isinstance(block.get("accessory"), dict):
                element(block["accessory"])
        elif kind == "header":
            add("header", _text(block.get("text")))
        else:
            add("text", _fallback(block))
    for key in ("image_url", "thumb_url"):
        add("button", _url(data.get(key)), _url(data.get(key)))
    for action in _items(data.get("actions")):
        element(action)
    add("context", _text(data.get("footer")))
    if not rows:
        add("text", _text(data.get("fallback")))
    return rows


def normalize(payload: dict) -> tuple[str, dict]:
    if not isinstance(payload, dict):
        raise ValueError("Expected a Slack object")
    groups = []
    root = {key: payload.get(key) for key in ("text", "blocks")}
    for data in [root, *_items(payload.get("attachments"))]:
        rows = _rows(data)
        if not rows:
            continue
        color = _text(data.get("color"))
        color = {"good": "#278557", "warning": "#d99d29", "danger": "#d44848"}.get(color, color)
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            color = ""
        groups.append({"color": color, "rows": rows})
    summary = _text(payload.get("text")) or "\n".join(
        row["text"] for group in groups for row in group["rows"] if row["kind"] != "divider"
    )
    if not summary:
        raise ValueError("No notification text")
    return summary, {"groups": groups}

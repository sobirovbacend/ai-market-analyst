"""A stored report (Telegram HTML) as structured data: the page never inserts HTML."""

from __future__ import annotations

import html
import re
from typing import Any

from ..reports import AI_TITLE, FACTS_TITLE

_TAG_RE = re.compile(r"</?[bi]>")
_SYMBOLS_RE = re.compile(r"^[^\w«\[]+")
_LINK_RE = re.compile(r"https://t\.me/\S+")


def _plain(text: str) -> str:
    return html.unescape(_TAG_RE.sub("", text)).strip()


def parse_report(text: str) -> list[dict[str, Any]]:
    """[{kind: facts|ai|unconfirmed, title, blocks: [{type: heading|item|text, text, note?, url?}]}]"""
    sections: list[dict[str, Any]] = []
    for raw in text.split("\n"):
        line = raw.strip()
        if not line or set(line) == {"━"}:
            continue
        plain = _plain(line)
        if line == f"<b>{FACTS_TITLE}</b>":
            sections.append({"kind": "facts", "title": "Faktlar", "blocks": []})
        elif line == f"<b>{AI_TITLE}</b>":
            sections.append({"kind": "ai", "title": "AI xulosalari va tavsiyalar", "blocks": []})
        elif plain.startswith("Tasdiqlanmagan mosliklar"):
            sections.append({"kind": "unconfirmed", "title": "Tasdiqlanmagan mosliklar", "blocks": []})
        elif not sections:
            continue  # title and dates are stored separately
        else:
            blocks = sections[-1]["blocks"]
            if line.startswith("<b>") and line.endswith("</b>"):
                blocks.append({"type": "heading", "text": plain})
            elif line.startswith("•"):
                blocks.append({"type": "item", "text": plain.lstrip("• ")})
            elif _LINK_RE.fullmatch(plain) and blocks and blocks[-1]["type"] == "item":
                blocks[-1]["url"] = plain
            elif line.startswith("<i>") and blocks and blocks[-1]["type"] == "item":
                blocks[-1]["note"] = plain
            else:
                found = _LINK_RE.search(plain)
                block = {"type": "item" if found else "text", "text": plain}
                if found:
                    block["url"] = found[0]
                    block["text"] = _SYMBOLS_RE.sub("", plain[: found.start()].rstrip(" —"))
                blocks.append(block)
    return sections

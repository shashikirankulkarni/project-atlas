"""Telegram formatting. Everything Atlas sends goes out as Telegram HTML, which, unlike Telegram's legacy Markdown,
doesn't break on underscores such as /delete_me. Model output and our own templates use light Markdown
(**bold**, *bold*, `code`, - bullets, # headings, [text](url)); this turns it into safe HTML. Portable Python."""

import html
import re

_LINK = re.compile(r"\[([^\]\n]{1,80})\]\((https?://[^)\s]{1,300})\)")


def to_html(text: str) -> str:
    out = []
    for line in (text or "").split("\n"):
        stripped = line.strip()
        if re.fullmatch(r"[-*_]{3,}", stripped):  # horizontal rules: drop
            continue
        heading = re.match(r"#{1,6}\s+(.*)", stripped)
        if heading:
            line = f"**{heading.group(1).strip()}**"
        line = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", lambda m: "• " if not m.group(0).strip()[0].isdigit() else m.group(0).strip() + " ", line)
        out.append(line)
    t = "\n".join(out)
    links: list[tuple[str, str]] = []

    def keep_link(m):
        links.append((m.group(1), m.group(2)))
        return f"\x00{len(links) - 1}\x00"
    t = _LINK.sub(keep_link, t)
    t = html.escape(t, quote=False)
    t = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", t)
    t = re.sub(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", r"<b>\1</b>", t)
    t = re.sub(r"(?<![\w*])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![\w*])", r"<b>\1</b>", t)
    t = re.sub(r"(?<![\w_/])_(?=\S)([^_\n]+?)(?<=\S)_(?![\w_])", r"<i>\1</i>", t)
    t = re.sub(r"\x00(\d+)\x00", lambda m: f'<a href="{html.escape(links[int(m.group(1))][1])}">{html.escape(links[int(m.group(1))][0], quote=False)}</a>', t)
    t = re.sub(r"\n{3,}", "\n\n", t).strip()
    return t


def to_plain(text: str) -> str:
    """The same text without any markup, for the fallback when Telegram rejects the HTML."""
    t = re.sub(r"<[^>]+>", "", to_html(text))
    return html.unescape(t)

"""Splitting replies into Telegram-sized messages.

Telegram limits a message to 4096 characters, counted in UTF-16 code units (an emoji outside the BMP counts
as 2). We split at the most natural boundary that fits: paragraph, then line, then sentence, then word, and
only hard-cut as a last resort, never inside a surrogate pair."""
from __future__ import annotations

TELEGRAM_MAX = 4096


def utf16_len(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


def _prefix_fitting(s: str, limit: int) -> int:
    """Largest index i such that utf16_len(s[:i]) <= limit."""
    units = 0
    for i, ch in enumerate(s):
        units += 2 if ord(ch) > 0xFFFF else 1
        if units > limit:
            return i
    return len(s)


def split_message(text: str, limit: int = TELEGRAM_MAX, max_chunks: int | None = None) -> list[str]:
    text = text.strip()
    if not text:
        return []
    chunks: list[str] = []
    rest = text
    while rest:
        if utf16_len(rest) <= limit:
            chunks.append(rest)
            break
        cut = _prefix_fitting(rest, limit)
        window = rest[:cut]
        split_at = -1
        for sep in ("\n\n", "\n", ". ", " "):
            pos = window.rfind(sep)
            if pos >= limit // 4:          # avoid tiny fragments
                split_at = pos + (len(sep) if sep == ". " else 0)
                break
        if split_at <= 0:
            split_at = cut
        chunks.append(rest[:split_at].rstrip())
        rest = rest[split_at:].lstrip()
    if max_chunks is not None and len(chunks) > max_chunks:
        notice = "\n\n[Reply truncated: too long for Telegram. See the dashboard for the full text.]"
        last = chunks[max_chunks - 1]
        room = limit - utf16_len(notice)
        chunks = chunks[:max_chunks - 1] + [last[:_prefix_fitting(last, room)].rstrip() + notice]
    return chunks

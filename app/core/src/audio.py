"""Audio helpers for text-to-speech. Portable Python, no platform code."""

import re
import struct


def chunks(text: str, limit: int = 200) -> list[str]:
    """Split text at sentence (then comma, then word) boundaries into pieces of at most `limit` characters."""
    out: list[str] = []
    for sentence in re.split(r"(?<=[.!?])\s+", text.strip()):
        while len(sentence) > limit:
            cut = max(sentence.rfind(", ", 0, limit), sentence.rfind(" ", 0, limit))
            cut = cut if cut > 0 else limit
            out.append(sentence[:cut].strip(" ,"))
            sentence = sentence[cut:].strip(" ,")
        if out and len(out[-1]) + 1 + len(sentence) <= limit:
            out[-1] = f"{out[-1]} {sentence}"
        elif sentence:
            out.append(sentence)
    return out


def _parse(wav: bytes) -> tuple[bytes, bytes]:
    """Returns (fmt chunk body, PCM data) from a RIFF/WAVE file."""
    if wav[:4] != b"RIFF" or wav[8:12] != b"WAVE":
        raise ValueError("not a WAV file")
    pos, fmt, data = 12, b"", b""
    while pos + 8 <= len(wav):
        cid, size = wav[pos:pos + 4], struct.unpack("<I", wav[pos + 4:pos + 8])[0]
        body = wav[pos + 8:pos + 8 + size]
        if size == 0xFFFFFFFF or (cid == b"data" and pos + 8 + size > len(wav)):  # streamed WAV: data runs to the end
            body = wav[pos + 8:]
        if cid == b"fmt ":
            fmt = body
        elif cid == b"data":
            data = body
            break
        pos += 8 + size + (size & 1)
    if not fmt:
        raise ValueError("WAV has no fmt chunk")
    return fmt, data


def join_wavs(parts: list[bytes]) -> bytes:
    """Concatenate WAV files that share one format into a single WAV."""
    fmt, data = _parse(parts[0])
    pcm = [data] + [_parse(p)[1] for p in parts[1:]]
    body = b"".join(pcm)
    return (b"RIFF" + struct.pack("<I", 4 + 8 + len(fmt) + 8 + len(body)) + b"WAVE"
            + b"fmt " + struct.pack("<I", len(fmt)) + fmt + b"data" + struct.pack("<I", len(body)) + body)


_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200D]")


def speakable(text: str, limit: int = 400) -> str:
    """Turn a chat reply into something to read aloud: no markdown, emoji, links or commands; at most `limit` characters,
    cut at a sentence end where possible."""
    t = re.sub(r"https?://\S+", "", text)
    t = re.sub(r"(^|\s)/[a-z_]+", r"\1", t)          # /today and other commands
    t = _EMOJI.sub("", t)
    t = re.sub(r"[*_`#>~|]", "", t)
    t = re.sub(r"^\s*[-•·]\s*", "", t, flags=re.M)  # list bullets
    t = re.sub(r"\s*\n+\s*", ". ", t)
    t = re.sub(r"\s*·\s*", ", ", t)
    t = re.sub(r"\.(\s*\.)+", ".", t)
    t = re.sub(r"([:;,])\.", r"\1", t)
    t = re.sub(r"\s{2,}", " ", t).strip(" .,")
    if len(t) > limit:
        cut = max(t.rfind(". ", 0, limit), t.rfind("? ", 0, limit), t.rfind("! ", 0, limit))
        t = t[:cut + 1] if cut > limit // 3 else t[:t.rfind(" ", 0, limit)]
    return t if re.search(r"[A-Za-z]", t) else ""

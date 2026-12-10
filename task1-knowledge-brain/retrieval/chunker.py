"""Split an article into chunks that can be found (and cited) on their own.

Rules (from the brief): split at headings first; keep small neighbouring
sections together so instructions stay with their prerequisites; use a little
overlap when one section is too long; remember which screenshots belong where.
All sizes are parameters so we can test several strategies in the evals.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class ChunkConfig:
    max_chars: int = 1500
    min_chars: int = 300
    overlap_chars: int = 200


@dataclass
class Chunk:
    idx: int
    heading: str
    text: str
    images: list[dict] = field(default_factory=list)  # [{"url":..., "alt":...}]


def _split_long(text: str, cfg: ChunkConfig) -> list[str]:
    """Cut one long section into pieces <= max_chars, repeating a short overlap."""
    lines: list[str] = []
    for line in text.split("\n"):
        while len(line) > cfg.max_chars:  # a single huge line: cut on a space
            cut = line.rfind(" ", 0, cfg.max_chars)
            cut = cut if cut > 0 else cfg.max_chars
            lines.append(line[:cut])
            line = line[cut:].lstrip()
        lines.append(line)

    pieces: list[str] = []
    current: list[str] = []
    size = 0
    for line in lines:
        if current and size + len(line) + 1 > cfg.max_chars:
            pieces.append("\n".join(current))
            tail: list[str] = []  # carry the last lines over as overlap
            carried = 0
            for prev in reversed(current):
                if carried + len(prev) > cfg.overlap_chars:
                    break
                tail.insert(0, prev)
                carried += len(prev) + 1
            current, size = tail, carried
        current.append(line)
        size += len(line) + 1
    if current:
        pieces.append("\n".join(current))
    return pieces


def chunk_article(title: str, sections: list[dict], images: list[dict],
                  cfg: ChunkConfig | None = None) -> list[Chunk]:
    cfg = cfg or ChunkConfig()

    # 1. one unit per section piece
    units: list[tuple[str, str]] = []  # (heading, text)
    for sec in sections:
        body = (sec.get("text") or "").strip()
        if not body:
            continue
        heading = sec.get("heading") or title
        for piece in (_split_long(body, cfg) if len(body) > cfg.max_chars else [body]):
            units.append((heading, piece))

    # 2. merge neighbours while the chunk is still small
    merged: list[tuple[str, str]] = []
    for heading, text in units:
        if merged and len(merged[-1][1]) < cfg.min_chars \
                and len(merged[-1][1]) + len(text) + len(heading) + 2 <= cfg.max_chars:
            prev_heading, prev_text = merged[-1]
            joiner = f"\n{heading}\n" if heading != prev_heading else "\n"
            merged[-1] = (prev_heading, prev_text + joiner + text)
        else:
            merged.append((heading, text))

    chunks = [Chunk(idx=i, heading=h, text=t) for i, (h, t) in enumerate(merged)]
    if not chunks:
        return chunks

    # 3. attach every screenshot to the chunk it sits in
    for img in images:
        target = None
        before = (img.get("before") or "")[:80]
        if before:
            target = next((c for c in chunks if before in c.text), None)
        if target is None:
            target = next((c for c in chunks if c.heading == img.get("section")), chunks[0])
        target.images.append({"url": img["url"], "alt": img.get("alt", "")})
    return chunks

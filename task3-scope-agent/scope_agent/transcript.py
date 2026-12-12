"""Read a meeting transcript and cut a long one into pieces a model can read well."""
from __future__ import annotations

import re
from dataclasses import dataclass

TURN = re.compile(r"^\[(\d\d:\d\d:\d\d)\]\s*([^:]{1,60}):\s*(.+)$")


@dataclass
class Turn:
    at: str
    speaker: str
    text: str

    def line(self) -> str:
        return f"[{self.at}] {self.speaker}: {self.text}"


@dataclass
class Transcript:
    meeting_id: str
    title: str
    date: str
    attendees: list[str]
    turns: list[Turn]

    def full_text(self) -> str:
        return "\n".join(t.line() for t in self.turns)


def parse(raw: str, meeting_id: str) -> Transcript:
    title = date = ""
    attendees: list[str] = []
    turns: list[Turn] = []
    for line in raw.splitlines():
        line = line.rstrip()
        if not line.strip():
            continue
        m = TURN.match(line.strip())
        if m:
            turns.append(Turn(m.group(1), m.group(2).strip(), m.group(3).strip()))
        elif line.startswith("Meeting:"):
            title = line.split(":", 1)[1].strip()
        elif line.startswith("Date:"):
            date = line.split(":", 1)[1].strip()
        elif line.startswith("Attendees:"):
            attendees = [a.strip() for a in line.split(":", 1)[1].split("),") if a.strip()]
            attendees = [a if a.endswith(")") else a + ")" for a in attendees]
        elif turns:
            turns[-1].text += " " + line.strip()      # a wrapped line belongs to the previous turn
    if not turns:
        raise ValueError("no spoken lines found; expected lines like '[00:01:02] Name: text'")
    return Transcript(meeting_id, title or meeting_id, date, attendees, turns)


def chunk(t: Transcript, max_chars: int, overlap_turns: int = 2) -> list[list[Turn]]:
    """Split on turn boundaries (never mid-sentence). Each piece repeats the last few turns of
    the previous one so a request that spans the cut is still seen whole."""
    chunks: list[list[Turn]] = []
    cur: list[Turn] = []
    size = 0
    for turn in t.turns:
        n = len(turn.line()) + 1
        if cur and size + n > max_chars:
            chunks.append(cur)
            cur = cur[-overlap_turns:] if overlap_turns else []
            size = sum(len(x.line()) + 1 for x in cur)
        cur.append(turn)
        size += n
    if cur:
        chunks.append(cur)
    return chunks


def norm(s: str) -> str:
    return re.sub(r"[^a-z0-9$%]+", " ", s.lower()).strip()


def find_quote(t: Transcript, quote: str) -> Turn | None:
    """Return the turn that contains this quote (ignoring case and punctuation), or None."""
    q = norm(quote)
    if len(q) < 8:
        return None
    for turn in t.turns:
        if q in norm(turn.text):
            return turn
    return None

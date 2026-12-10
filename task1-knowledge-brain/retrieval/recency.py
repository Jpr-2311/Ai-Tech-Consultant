"""Questions like "what are the latest updates?" are about WHEN, not about a topic.

Plain search matches topics, so it can return an old update next to a new one
and the answer can call the wrong one "most recent". The help center publishes
dated articles ("10/30/2026 - Software Updates", "Changelog - November 2016").
For recency questions we read the date from the title and put the newest
articles first.
"""
from __future__ import annotations

import re
from datetime import date

RECENCY_WORD = re.compile(r"\b(latest|most recent|newest|recent|recently|what'?s new|new release|last (?:update|release))\b", re.I)
TOPIC_WORD = re.compile(r"\b(update|updates|release|releases|changelog|changes?|features?|version|fix(?:es)?|new)\b", re.I)

SLASH_DATE = re.compile(r"^\s*(\d{1,2})/(\d{1,2})/(\d{2}|\d{4})\b")
MONTH_YEAR = re.compile(r"\bChangelog\s*-\s*([A-Za-z]+)\s+(\d{4})", re.I)
MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august",
     "september", "october", "november", "december"], 1)}


def is_recency_question(question: str) -> bool:
    return bool(RECENCY_WORD.search(question) and TOPIC_WORD.search(question))


def parse_title_date(title: str) -> date | None:
    """'03/27/20 - Software Updates' -> 2020-03-27; 'Changelog - November 2016' -> 2016-11-01."""
    m = SLASH_DATE.match(title)
    if m:
        mo, d, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        y = y + 2000 if y < 100 else y
        try:
            return date(y, mo, d)
        except ValueError:
            return None
    m = MONTH_YEAR.search(title)
    if m and m.group(1).lower() in MONTHS:
        return date(int(m.group(2)), MONTHS[m.group(1).lower()], 1)
    return None

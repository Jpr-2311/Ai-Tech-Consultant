"""Compare a new scope with the approved baseline: added / modified / removed / newly out of scope. Plain code, no model."""
from __future__ import annotations

import re

from .models import Change, Diff, Estimate, Scope, ScopeItem


def _n(s: str) -> str:
    return re.sub(r"\s+", " ", s.strip().lower())


def _same(a: ScopeItem, b: ScopeItem) -> bool:
    return (_n(a.title) == _n(b.title) and _n(a.description) == _n(b.description)
            and [_n(x) for x in a.acceptance] == [_n(x) for x in b.acceptance]
            and sorted(a.requirement_ids) == sorted(b.requirement_ids))


def item_changed(old: ScopeItem, new: ScopeItem) -> bool:
    return not _same(old, new)


def diff(old: Scope | None, new: Scope, *, old_version: int | None = None, old_est: list[Estimate] | None = None,
         new_est: list[Estimate] | None = None, old_price: int | None = None, new_price: int | None = None) -> Diff:
    d = Diff(baseline_version=old_version)
    if old is None:
        d.added = [Change(item_id=i.id, title=i.title, because=i.requirement_ids) for i in new.items]
        d.out_of_scope_added = [o.title for o in new.out_of_scope]
    else:
        old_by = {i.id: i for i in old.items}
        new_by = {i.id: i for i in new.items}
        for i in new.items:
            if i.id not in old_by:
                d.added.append(Change(item_id=i.id, title=i.title, detail=i.description, because=i.requirement_ids))
        for i in new.items:
            o = old_by.get(i.id)
            if o is not None and item_changed(o, i):
                fresh = [r for r in i.requirement_ids if r not in o.requirement_ids]
                detail = []
                if _n(o.title) != _n(i.title):
                    detail.append(f"title: '{o.title}' -> '{i.title}'")
                if _n(o.description) != _n(i.description):
                    detail.append(f"description: '{o.description}' -> '{i.description}'")
                if [_n(x) for x in o.acceptance] != [_n(x) for x in i.acceptance]:
                    detail.append("acceptance checks changed")
                d.modified.append(Change(item_id=i.id, title=i.title, detail="; ".join(detail), because=fresh))
        for o in old.items:
            if o.id not in new_by:
                d.removed.append(Change(item_id=o.id, title=o.title, detail=o.description, because=o.requirement_ids))
        known = {_n(x.title) for x in old.out_of_scope}
        d.out_of_scope_added = [o.title for o in new.out_of_scope if _n(o.title) not in known]
    if old_est is not None:
        d.hours_before = round(sum(e.expected for e in old_est), 1)
    if new_est is not None:
        d.hours_after = round(sum(e.expected for e in new_est), 1)
    d.price_before, d.price_after = old_price, new_price
    return d

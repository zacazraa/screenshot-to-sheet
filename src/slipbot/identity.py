from __future__ import annotations

import re

_UUID_SHAPED = re.compile(r"\A[0-9a-f]{6,10}(?:-[0-9a-f]{2,14}){3,5}\Z", re.IGNORECASE)


def canonical_selection(selection: str | None) -> str:
    """Return the conservative identity key shared by parser reconciliation."""
    value = " ".join((selection or "").strip().casefold().split())
    total = re.fullmatch(r"([ou]\d+(?:\.\d+)?)\s+([^/]+)/([^/]+)", value)
    if not total:
        return value
    teams = sorted((total.group(2).strip(), total.group(3).strip()))
    return f"{total.group(1)} {'/'.join(teams)}"


def _edit_distance_within(left: str, right: str, limit: int) -> bool:
    if abs(len(left) - len(right)) > limit:
        return False
    previous = list(range(len(right) + 1))
    for index_left, char_left in enumerate(left, start=1):
        current = [index_left]
        for index_right, char_right in enumerate(right, start=1):
            current.append(
                min(
                    previous[index_right] + 1,
                    current[index_right - 1] + 1,
                    previous[index_right - 1] + (char_left != char_right),
                )
            )
        if min(current) > limit:
            return False
        previous = current
    return previous[-1] <= limit


def reference_ids_compatible(
    left: str | None,
    right: str | None,
    *,
    allow_ocr_drift: bool,
) -> bool:
    """Match exact IDs, or tightly constrained UUID OCR drift within one source."""
    if left is None or right is None or left == right:
        return True
    if not allow_ocr_drift:
        return False
    if not (_UUID_SHAPED.match(left) and _UUID_SHAPED.match(right)):
        return False
    if left.split("-", 1)[0].casefold() != right.split("-", 1)[0].casefold():
        return False
    return _edit_distance_within(left, right, 3)

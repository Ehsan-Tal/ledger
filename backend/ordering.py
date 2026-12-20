"""Place numbers in item names and where a new entry slots into a series' ordered list."""
import re

_T = r"(?:\s*:.*)?\s*$"  # an optional ": subtitle" after the number is irrelevant for ordering
RX = {"parts": re.compile(r"\bParts?\s+(\d+)" + _T, re.I),      # Part 2 / Parts 2   (every subtype)
      "season": re.compile(r"\bSeason\s+(\d+)" + _T, re.I),     # Season 2
      "vol": re.compile(r"\bVol(?:ume|\.)?\s*(\d+)" + _T, re.I)}  # Vol. 2 / VOL. 2 / Volume 2
BY_SUBTYPE = {"anime": ["season"], "cartoons": ["season"], "tv series": ["season"], "comics": ["vol"], "manga": ["vol"]}

def number(name, subtype=None):
    for kind in BY_SUBTYPE.get((subtype or "").lower(), []) + ["parts"]:
        m = RX[kind].search(name or "")
        if m: return int(m.group(1))

def position(numbers, n):
    """Index for an entry numbered n in a list whose entries have these numbers (None = unnumbered).
    Numbered entries go before the first higher number (else last); anything else goes to the front."""
    if n is None: return 0
    return next((i for i, m in enumerate(numbers) if m is not None and m > n), len(numbers))

def shift(name, subtype, delta):
    """The name with its place number moved by delta ("Vol. 2: Subtitle" -> "Vol. 3"); None if it has no number or would go below 0."""
    for kind in BY_SUBTYPE.get((subtype or "").lower(), []) + ["parts"]:
        m = RX[kind].search(name or "")
        if m:
            n = int(m.group(1)) + delta
            return f"{name[:m.start(1)]}{n}" if n >= 0 else None

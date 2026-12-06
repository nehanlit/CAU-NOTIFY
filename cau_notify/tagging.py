"""Interest keyword matching and deadline-line extraction."""

from __future__ import annotations

import re


def _compile(keyword: str) -> re.Pattern:
    if keyword.isascii():
        # English keywords: whole-word only, so "IR" doesn't fire on "AIR".
        flags = 0 if len(keyword) <= 3 else re.I
        return re.compile(r"(?<![A-Za-z])" + re.escape(keyword) + r"(?![A-Za-z])", flags)
    return re.compile(re.escape(keyword))


class Interests:
    def __init__(self, cfg: dict):
        self.groups: list[tuple[str, list[re.Pattern], list[str]]] = []
        for name, g in (cfg or {}).items():
            kws = [_compile(k) for k in g.get("keywords", []) if k]
            self.groups.append((name, kws, list(g.get("exclude", []))))

    def match(self, text: str) -> list[str]:
        hits = []
        for name, kws, excludes in self.groups:
            t = text
            for ex in excludes:
                t = t.replace(ex, " ")
            if any(k.search(t) for k in kws):
                hits.append(name)
        return hits


_DATE = re.compile(r"\d{1,2}\s*[./월]\s*\d{1,2}|\d{4}\s*[.년]\s*\d{1,2}")
# application period/deadline: shown first
_STRONG = re.compile(r"(신청|접수|모집|지원|제출|응모|참가|등록)\s*(기간|기한|마감|일정|일시)|마감")
# event date / activity period
_WEAK = re.compile(r"일\s*시|기\s*간|행사\s*일|일\s*정")
_BULLET = re.compile(r"^(?:\d{1,2}[.)]|[가-하][.)]|[□■○●◦▶▷※*\-•·]+)\s*")


def deadline_lines(body: str, limit: int = 2, width: int = 90) -> list[str]:
    """Pick the lines that state when to apply / when the event is."""
    lines = [_BULLET.sub("", line.strip()).strip() for line in body.splitlines()]
    lines = [line for line in lines if line]
    cands: list[tuple[int, int, str]] = []
    for i, line in enumerate(lines):
        if len(line) > 120:
            continue
        strong = _STRONG.search(line)
        if not (strong or _WEAK.search(line)):
            continue
        text = line
        if not _DATE.search(line):
            # a heading such as "가. 신청기간" whose dates sit on the next line
            nxt = lines[i + 1] if i + 1 < len(lines) else ""
            if len(line) <= 20 and _DATE.search(nxt) and len(nxt) <= 120:
                text = f"{line.rstrip(':： ')}: {nxt}"
            else:
                continue
        cands.append((0 if strong else 1, i, text))

    out: list[str] = []
    for _, _, text in sorted(cands):
        if len(text) > width:
            text = text[: width - 1] + "…"
        if not any(text in o or o in text for o in out):
            out.append(text)
        if len(out) >= limit:
            break
    return out

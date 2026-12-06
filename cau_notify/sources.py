"""Notice sources.

cau_main   : www.cau.ac.kr CAU Notice board, via the JSON endpoint the page itself uses.
link_board : any server-rendered board. Finds post links by a regex on the href
             (e.g. articleNo=123, uid=45) and treats unseen numbers as new posts.
"""

from __future__ import annotations

import html
import json
import re
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser

from .http import FetchError, decode, request

KST = timezone(timedelta(hours=9))


@dataclass
class Item:
    source_id: str
    source_name: str
    item_id: str
    title: str
    url: str
    categories: list[str] = field(default_factory=list)
    writer: str = ""
    date: str = ""
    posted_at: datetime | None = None
    tags: list[str] = field(default_factory=list)
    body: str | None = None

    def sort_key(self):
        try:
            return (0, int(self.item_id))
        except ValueError:
            return (1, self.item_id)


def html_to_text(fragment: str) -> str:
    s = re.sub(r"<(script|style)\b[^>]*>.*?</\1>", "", fragment, flags=re.S | re.I)
    s = re.sub(r"<br\s*/?>|</p>|</div>|</li>|</tr>|</h\d>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s).replace("\xa0", " ")
    lines = (" ".join(line.split()) for line in s.splitlines())
    return "\n".join(line for line in lines if line)


# ───────────────────────── www.cau.ac.kr 메인 공지 ─────────────────────────


class CauMainSource:
    BASE = "https://www.cau.ac.kr"
    LIST_URL = BASE + "/ajax/FR_SVC/BBSViewList2.do"
    VIEW_URL = BASE + "/cms/FR_CON/BoardView.do?MENU_ID=100&SITE_NO=2&BOARD_SEQ=4&BBS_SEQ={}"
    # The board always lists every pinned post (~90+) before regular posts, so a
    # small page would never show new non-pinned posts. Fetch big pages.
    PAGE_SIZE = 200
    MIN_REGULAR = 30
    MAX_PAGES = 3

    def __init__(self, cfg: dict):
        self.id = cfg["id"]
        self.name = cfg.get("name", "중앙대 공지")
        self.exclude_campus = set(cfg.get("exclude_campus", []))
        self.include_categories = set(cfg.get("include_categories", []))
        self.always_tags = list(cfg.get("always_tags", []))

    def _page(self, page_no: int) -> list[dict]:
        raw = request(
            self.LIST_URL,
            data={
                "pageNo": page_no,
                "pagePerCnt": self.PAGE_SIZE,
                "MENU_ID": 100,
                "SITE_NO": 2,
                "BOARD_SEQ": 4,
                "BOARD_TYPE": "C0301",
                "S_CATE_SEQ": "",
                "SEARCH_FLD": "SUBJECT",
                "SEARCH": "",
            },
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        try:
            return json.loads(decode(raw))["data"]["list"] or []
        except (ValueError, KeyError, TypeError) as e:
            raise FetchError(f"unexpected list response: {decode(raw)[:200]}") from e

    def fetch(self) -> list[Item]:
        rows: list[dict] = []
        for page in range(1, self.MAX_PAGES + 1):
            batch = self._page(page)
            rows.extend(batch)
            regular = sum(1 for r in rows if r.get("NOTICE_YN") != "Y")
            if len(batch) < self.PAGE_SIZE or regular >= self.MIN_REGULAR:
                break

        items: dict[str, Item] = {}
        for r in rows:
            if r.get("SECRET_YN") == "Y":
                continue
            cat1 = (r.get("CATEGORY_NM1") or "").strip()
            cat2 = (r.get("CATEGORY_NM2") or "").strip()
            if cat2 in self.exclude_campus:
                continue
            if self.include_categories and cat1 not in self.include_categories:
                continue
            bbs = str(r["BBS_SEQ"])
            url = r.get("LINK_URL") if r.get("LINK_URL_YN") == "Y" and r.get("LINK_URL") else self.VIEW_URL.format(bbs)
            posted = None
            if r.get("WRITE_DT"):
                try:
                    posted = datetime.strptime(r["WRITE_DT"][:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=KST)
                except ValueError:
                    pass
            items[bbs] = Item(
                source_id=self.id,
                source_name=self.name,
                item_id=bbs,
                title=" ".join(html.unescape(r.get("SUBJECT") or "").split()),
                url=url,
                categories=[c for c in (cat1, cat2) if c],
                writer=(r.get("WRITER_NM") or "").strip(),
                date=r.get("WRITE_DATE") or "",
                posted_at=posted,
                tags=list(self.always_tags),
            )
        return sorted(items.values(), key=Item.sort_key)

    def fetch_body(self, item: Item) -> str:
        if not item.url.startswith(self.BASE):
            return ""
        page = decode(request(self.VIEW_URL.format(item.item_id)))
        start = page.find('class="view_txt"')
        if start < 0:
            return ""
        start = page.find(">", start) + 1
        end = page.find("</dd>", start)
        return html_to_text(page[start : end if end > 0 else start + 50000])


# ───────────────────────── 일반 게시판 (링크 패턴) ─────────────────────────


class _AnchorCollector(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.anchors: list[tuple[str, str, str]] = []  # (href, text, title attr)
        self._stack: list[list] = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            a = dict(attrs)
            self._stack.append([a.get("href") or "", [], a.get("title") or ""])

    def handle_data(self, data):
        if self._stack:
            self._stack[-1][1].append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._stack:
            href, parts, title = self._stack.pop()
            self.anchors.append((href, " ".join("".join(parts).split()), title))


_NOISE = re.compile(r"^(N|new|NEW|공지|\d+)$")


class LinkBoardSource:
    def __init__(self, cfg: dict):
        self.id = cfg["id"]
        self.name = cfg.get("name", cfg["id"])
        self.url = cfg["url"]
        self.pattern = re.compile(cfg["id_pattern"])
        self.title_param = cfg.get("title_param")
        self.always_tags = list(cfg.get("always_tags", []))

    def fetch(self) -> list[Item]:
        page = decode(request(self.url))
        parser = _AnchorCollector()
        parser.feed(page)

        found: dict[str, Item] = {}
        for href, text, title_attr in parser.anchors:
            m = self.pattern.search(href)
            if not m:
                continue
            pid = m.group(1)
            title = text if text and not _NOISE.match(text) else ""
            if not title and title_attr:
                title = title_attr.strip()
            if not title and self.title_param:
                q = urllib.parse.parse_qs(urllib.parse.urlsplit(href).query)
                title = (q.get(self.title_param) or [""])[0].strip()
            prev = found.get(pid)
            if prev is None:
                found[pid] = Item(
                    source_id=self.id,
                    source_name=self.name,
                    item_id=pid,
                    title=title,
                    url=urllib.parse.urljoin(self.url, href),
                    tags=list(self.always_tags),
                )
            elif len(title) > len(prev.title):
                prev.title = title
        for it in found.values():
            if not it.title:
                it.title = f"새 글 #{it.item_id}"
        return sorted(found.values(), key=Item.sort_key)

    def fetch_body(self, item: Item) -> str:
        return ""


def build_sources(cfgs: list[dict]):
    out = []
    for c in cfgs:
        if c.get("enabled", True) is False:
            continue
        t = c.get("type")
        if t == "cau_main":
            out.append(CauMainSource(c))
        elif t == "link_board":
            out.append(LinkBoardSource(c))
        else:
            raise ValueError(f"unknown source type {t!r} in {c.get('id')}")
    return out

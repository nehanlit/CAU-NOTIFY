"""Offline tests: python -m unittest -v"""

import os
import tempfile
import unittest
from datetime import datetime
from unittest import mock

from cau_notify import sources as S
from cau_notify.__main__ import App, format_item
from cau_notify.state import State
from cau_notify.tagging import Interests, deadline_lines

# Shape of the K2-style board the 국제처 site uses (?mode=view&articleNo=N)
OIA_HTML = """
<ul class="gnb"><a href="/cauoia/overseas/exchange.do">교환학생</a></ul>
<table class="board-table"><tbody>
<tr class="b-top-box"><td>공지</td><td><div class="b-title-box">
 <a href="?mode=view&amp;articleNo=49578&amp;article.offset=0&amp;articleLimit=30"
    title="[중요] 2027학년도 1학기 파견 교환학생 모집 선발 일정 안내 자세히 보기">
  [중요] 2027학년도 1학기 파견 교환학생 모집 선발 일정 안내</a><span class="b-new">N</span></div></td></tr>
<tr><td>120</td><td><a href="?mode=view&amp;articleNo=49601&amp;articleLimit=30"><span>University of Wisconsin-Stout 2027 Winter 프로그램</span></a></td></tr>
<tr><td>119</td><td><a href="?mode=view&amp;articleNo=49590&amp;title=DAAD+%EC%84%9C%EB%A8%B8%EC%BD%94%EC%8A%A4">N</a></td></tr>
</tbody></table>
<div class="b-paging"><a href="?mode=list&amp;article.offset=30&amp;articleLimit=30">2</a></div>
"""

# Shape of a WordPress KBoard list (econ.cau.ac.kr/news/notice/?mod=document&uid=N)
KBOARD_HTML = """
<tr class="kboard-list-notice"><td class="kboard-list-uid">공지사항</td>
<td class="kboard-list-title"><a href="/news/notice/?pageid=1&amp;mod=document&amp;uid=177">
<div class="kboard-default-cut-strings">2027년 2월 졸업예정자 졸업논문 제출 안내 <span class="kboard-comments-count"></span></div></a></td>
<td class="kboard-list-date">2026.11.03</td></tr>
<tr><td>176</td><td><a href="/news/notice/?pageid=1&amp;mod=document&amp;uid=176">
<div class="kboard-default-cut-strings">2026-2학기 수강신청 여석 증원 안내</div></a></td></tr>
<a href="/news/notice/?pageid=2&amp;mod=list">2</a>
"""


class LinkBoardTest(unittest.TestCase):
    def _fetch(self, cfg, page):
        with mock.patch.object(S, "request", return_value=page.encode()):
            return S.LinkBoardSource(cfg).fetch()

    def test_oia(self):
        items = self._fetch(
            {"id": "oia", "url": "https://oia.cau.ac.kr/cauoia/overseas/notice.do?mode=list",
             "id_pattern": r"mode=view&(?:amp;)?articleNo=(\d+)", "title_param": "title"},
            OIA_HTML,
        )
        by_id = {i.item_id: i for i in items}
        self.assertEqual(set(by_id), {"49578", "49590", "49601"})
        self.assertEqual(by_id["49578"].title, "[중요] 2027학년도 1학기 파견 교환학생 모집 선발 일정 안내")
        self.assertEqual(by_id["49590"].title, "DAAD 서머코스")  # from the title= URL param
        self.assertTrue(by_id["49601"].url.startswith("https://oia.cau.ac.kr/cauoia/overseas/notice.do?mode=view&articleNo=49601"))

    def test_kboard(self):
        items = self._fetch(
            {"id": "econ", "url": "https://econ.cau.ac.kr/news/notice/",
             "id_pattern": r"mod=document&(?:amp;)?uid=(\d+)"},
            KBOARD_HTML,
        )
        self.assertEqual([i.item_id for i in items], ["176", "177"])
        self.assertEqual(items[1].title, "2027년 2월 졸업예정자 졸업논문 제출 안내")
        self.assertEqual(items[1].url, "https://econ.cau.ac.kr/news/notice/?pageid=1&mod=document&uid=177")


class TaggingTest(unittest.TestCase):
    def setUp(self):
        self.i = Interests({
            "강연학회": {"keywords": ["학회", "특강"], "exclude": ["장학회"]},
            "금융경제": {"keywords": ["증권", "IR"]},
        })

    def test_exclude(self):
        self.assertEqual(self.i.match("양천장학회 특별장학금"), [])
        self.assertEqual(self.i.match("한국경제학회 학술대회"), ["강연학회"])

    def test_ascii_word_boundary(self):
        self.assertEqual(self.i.match("AIR 프로그램"), [])
        self.assertEqual(self.i.match("IR 실무 특강"), ["강연학회", "금융경제"])

    def test_deadline_heading_merge(self):
        body = "1. 개요\n가. 신청기간\n2027. 1. 4.(월) ~ 2027. 1. 8.(금)\n나. 기타"
        self.assertEqual(deadline_lines(body), ["신청기간: 2027. 1. 4.(월) ~ 2027. 1. 8.(금)"])

    def test_deadline_prefers_application_period(self):
        body = "일 시: 2026. 12. 13.(일)\n신청기한: 2026. 12. 9.(수) 18:00까지"
        self.assertEqual(deadline_lines(body)[0], "신청기한: 2026. 12. 9.(수) 18:00까지")


class FakeTG:
    def __init__(self):
        self.sent = []

    def send(self, text, silent=False):
        self.sent.append(text)


class FakeSource:
    def __init__(self, items, sid="fake"):
        self.id, self.name, self.items, self.fail = sid, "테스트", items, False

    def fetch(self):
        if self.fail:
            raise RuntimeError("down")
        return list(self.items)

    def fetch_body(self, item):
        return "신청기간: 2026. 12. 20.(일)까지"


def item(n, title="글", day=5):
    return S.Item("fake", "테스트", str(n), f"{title} {n}", f"https://x/{n}",
                  categories=["모집", "통합"], posted_at=datetime(2026, 12, day, 9, tzinfo=S.KST))


class RunFlowTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "seen.json")
        self.cfg = {"general": {"first_run_preview": 1, "max_age_days": 100000, "max_messages_per_run": 2},
                    "interests": {"금융경제": {"keywords": ["증권"]}}}

    def tearDown(self):
        self.dir.cleanup()

    def app(self, src):
        tg = FakeTG()
        a = App(self.cfg, State(self.path), tg)
        a.sources = [src]
        return a, tg

    def test_first_run_then_new_posts(self):
        src = FakeSource([item(1), item(2)])
        a, tg = self.app(src)
        a.run()
        self.assertIn("알림 시작", tg.sent[0])
        self.assertIn("[미리보기]", tg.sent[-1])

        src.items.append(item(3, "증권사 특강"))
        a, tg = self.app(src)
        a.run()
        self.assertEqual(len(tg.sent), 1)
        self.assertIn("⭐", tg.sent[0])
        self.assertIn("#금융경제", tg.sent[0])
        self.assertIn("⏰ 신청기간: 2026. 12. 20.(일)까지", tg.sent[0])

        a, tg = self.app(src)  # nothing new → nothing sent
        a.run()
        self.assertEqual(tg.sent, [])

    def test_overflow_is_batched(self):
        src = FakeSource([item(1)])
        self.app(src)[0].run()
        src.items += [item(n) for n in range(2, 7)]
        a, tg = self.app(src)
        a.run()
        self.assertEqual(len(tg.sent), 3)  # 2 single + 1 list of the remaining 3
        self.assertIn("나머지 3개", tg.sent[-1])

    def test_failure_warning_and_recovery(self):
        src = FakeSource([item(1)])
        self.app(src)[0].run()
        src.fail = True
        for _ in range(2):
            a, tg = self.app(src)
            a.run()
            self.assertEqual(tg.sent, [])
        a, tg = self.app(src)
        a.run()
        self.assertIn("⚠️", tg.sent[0])
        src.fail = False
        a, tg = self.app(src)
        a.run()
        self.assertIn("다시 정상", tg.sent[0])

    def test_format_escapes_html(self):
        msg = format_item(item(9, "<b>&"), [], [])
        self.assertIn("&lt;b&gt;&amp;", msg)


if __name__ == "__main__":
    unittest.main()

"""CLI.

  python -m cau_notify run       새 글 확인 후 알림 (GitHub Actions가 주기적으로 실행)
  python -m cau_notify test      텔레그램 연결 테스트 메시지 1개 전송
  python -m cau_notify preview   각 게시판 최신 글을 알림 형식으로 미리보기 (상태 변경 없음)

  --dry-run      텔레그램으로 보내지 않고 화면에 출력
"""

from __future__ import annotations

import argparse
import html
import os
import sys
import tomllib
import traceback
from datetime import datetime, timedelta, timezone

from .sources import KST, Item, build_sources
from .state import State
from .tagging import Interests, deadline_lines
from .telegram import Telegram, TelegramError

FAIL_WARN_AFTER = 3  # consecutive failed runs before warning on Telegram


def esc(s: str) -> str:
    return html.escape(s or "", quote=False)


def hashtag(s: str) -> str:
    return "#" + "".join(ch for ch in s if ch.isalnum() or ch == "_")


def format_item(item: Item, hits: list[str], deadlines: list[str], prefix: str = "") -> str:
    icon = "⭐" if hits else "🆕"
    head = f"{prefix}{icon} <b>{esc(item.source_name)}</b>"
    if item.categories:
        head += " · " + esc(" / ".join(item.categories))
    lines = [head, f"<b>{esc(item.title)}</b>"]
    lines += [f"⏰ {esc(d)}" for d in deadlines]
    meta = " · ".join(x for x in (item.writer, item.date) if x)
    if meta:
        lines.append(f"✍️ {esc(meta)}")
    tags = list(dict.fromkeys(([item.categories[0]] if item.categories else []) + hits))
    link = f'<a href="{html.escape(item.url, quote=True)}">🔗 공지 보기</a>'
    lines.append(link + ("   " + " ".join(hashtag(t) for t in tags) if tags else ""))
    return "\n".join(lines)


class App:
    def __init__(self, cfg: dict, state: State | None, tg: Telegram):
        self.cfg = cfg
        self.general = cfg.get("general", {})
        self.state = state
        self.tg = tg
        self.interests = Interests(cfg.get("interests", {}))
        self.sources = build_sources(cfg.get("sources", []))

    # ── helpers ──
    def enrich(self, src, item: Item) -> tuple[list[str], list[str]]:
        text = " ".join([item.title, item.writer, *item.categories])
        hits = list(dict.fromkeys(item.tags + self.interests.match(text)))
        deadlines: list[str] = []
        try:
            body = src.fetch_body(item)
            if body:
                item.body = body
                deadlines = deadline_lines(body)
        except Exception as e:  # body is a bonus; never block the alert on it
            print(f"  (본문 가져오기 실패: {e})", file=sys.stderr)
        return hits, deadlines

    def send_item(self, src, item: Item, prefix: str = "") -> None:
        hits, deadlines = self.enrich(src, item)
        silent = bool(self.general.get("silent_when_not_interesting")) and not hits
        self.tg.send(format_item(item, hits, deadlines, prefix), silent=silent)

    # ── commands ──
    def run(self) -> int:
        st = self.state
        assert st is not None
        max_age = timedelta(days=int(self.general.get("max_age_days", 14)))
        now = datetime.now(KST)
        pending: list[tuple[object, Item]] = []
        started: list[tuple[object, list[Item]]] = []
        errors = 0

        for src in self.sources:
            s = st.src(src.id)
            try:
                items = src.fetch()
                if not items:
                    raise RuntimeError("게시글 링크를 하나도 찾지 못했어요 (사이트 구조가 바뀌었을 수 있음)")
            except Exception as e:
                errors += 1
                s["failures"] += 1
                print(f"[{src.id}] 실패 {s['failures']}회 연속: {e}", file=sys.stderr)
                if s["failures"] >= FAIL_WARN_AFTER and not s["warned"]:
                    self.tg.send(
                        f"⚠️ <b>{esc(src.name)}</b> 게시판을 {s['failures']}번 연속 못 읽었어요.\n"
                        f"<code>{esc(str(e))[:300]}</code>\n"
                        "사이트 점검 중이거나 구조가 바뀌었을 수 있어요. 복구되면 다시 알려드릴게요."
                    )
                    s["warned"] = True
                continue

            if s["warned"]:
                self.tg.send(f"✅ <b>{esc(src.name)}</b> 게시판 다시 정상적으로 읽히고 있어요.")
            s["failures"], s["warned"] = 0, False
            print(f"[{src.id}] {len(items)}개 글 확인")

            if not s["initialized"]:
                for it in items:
                    st.mark_seen(src.id, it.item_id)
                s["initialized"] = True
                started.append((src, items))
                continue

            for it in items:
                if st.is_seen(src.id, it.item_id):
                    continue
                if it.posted_at and now - it.posted_at > max_age:
                    st.mark_seen(src.id, it.item_id)  # old post newly pinned; skip
                    continue
                pending.append((src, it))

        if started:
            self._announce_start(started)
        st.save()

        # oldest first, so the chat reads chronologically
        pending.sort(key=lambda p: (p[1].posted_at or now, p[1].sort_key()))
        limit = int(self.general.get("max_messages_per_run", 25))
        for src, it in pending[:limit]:
            print(f"  → 알림: [{src.id}] {it.title}")
            self.send_item(src, it)
            st.mark_seen(src.id, it.item_id)
            st.save()  # persist after every send so a crash never re-sends

        rest = pending[limit:]
        if rest:
            lines = [f"📚 새 글이 많아서 나머지 {len(rest)}개는 목록으로 보내요"]
            for src, it in rest[:40]:
                lines.append(f'• <a href="{html.escape(it.url, quote=True)}">{esc(it.title)[:60]}</a>')
            self.tg.send("\n".join(lines))
            for src, it in rest:
                st.mark_seen(src.id, it.item_id)
            st.save()

        print(f"완료: 새 글 {len(pending)}개, 실패한 게시판 {errors}개")
        return 0

    def _announce_start(self, started) -> None:
        lines = ["✅ <b>중앙대 공지 알림 시작!</b>", "지금 올라와 있는 글은 건너뛰고, 이제부터 새 글만 알려드려요.", ""]
        for src, items in started:
            latest = max(items, key=Item.sort_key)
            lines.append(f"• <b>{esc(src.name)}</b>: {len(items)}개 확인 (최근: {esc(latest.title)[:40]})")
        self.tg.send("\n".join(lines))

        n = int(self.general.get("first_run_preview", 0))
        if n <= 0:
            return
        src, items = started[0]
        recent = sorted(items, key=Item.sort_key)[-n:]
        self.tg.send(f"👇 알림이 이런 모양으로 와요 (최근 글 {len(recent)}개 미리보기)")
        for it in recent:
            self.send_item(src, it, prefix="[미리보기] ")

    def preview(self, n: int) -> int:
        for src in self.sources:
            try:
                items = src.fetch()
            except Exception as e:
                self.tg.send(f"⚠️ {esc(src.name)}: 읽기 실패 <code>{esc(str(e))[:200]}</code>")
                continue
            if not items:
                self.tg.send(f"⚠️ {esc(src.name)}: 글을 하나도 못 찾았어요")
                continue
            for it in sorted(items, key=Item.sort_key)[-n:]:
                self.send_item(src, it, prefix="[미리보기] ")
        return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="cau_notify")
    p.add_argument("command", nargs="?", default="run", choices=["run", "test", "preview"])
    p.add_argument("--config", default="config.toml")
    p.add_argument("--state", default="state/seen.json")
    p.add_argument("--dry-run", action="store_true", help="텔레그램 대신 화면에 출력")
    p.add_argument("--write-state", action="store_true", help="--dry-run 이어도 상태 파일 저장")
    p.add_argument("-n", type=int, default=2, help="preview: 게시판별 글 수")
    a = p.parse_args(argv)

    with open(a.config, "rb") as f:
        cfg = tomllib.load(f)
    try:
        tg = Telegram(os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID"), a.dry_run)
    except TelegramError as e:
        print(f"오류: {e}", file=sys.stderr)
        return 2

    if a.command == "test":
        tg.send("✅ <b>연결 성공!</b>\n중앙대 공지 알림 봇이 이 채팅으로 메시지를 보낼 수 있어요.")
        return 0

    state = None
    if a.command == "run":
        state = State(a.state)
        if a.dry_run and not a.write_state:
            state.save = lambda: None  # type: ignore[method-assign]
    app = App(cfg, state, tg)
    try:
        return app.run() if a.command == "run" else app.preview(a.n)
    except TelegramError as e:
        print(f"텔레그램 전송 실패: {e}", file=sys.stderr)
        return 1
    except Exception:
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())

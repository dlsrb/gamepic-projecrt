"""
C19 실제 서비스 게임 확장 + 검색 개선 (docs/C19_지시.md).
- C19-a 게임 목록 캐시: 바뀌면(트리거로 버전) 바로 반영, 다른 연결·프로세스가 바꿔도
- C19-b 수집: 한국어 지원·품질 조건, 장르별 차트는 주 1회, 숫자 갱신 하루 상한, 아이콘 96px WebP
- C19-c 검색: 설명·개발사·별칭, 콜라보 배지·원작 종류, 순서(이름 > 별칭 > 태그 > 설명), 비선호 규칙, 자동완성·MCP
실행: python -m unittest discover tests   (프로젝트 최상위에서)
"""
import json
import sqlite3
import sys
from datetime import date, timedelta
from io import BytesIO
from pathlib import Path
from unittest import mock

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from PIL import Image  # noqa: E402

from app import config, icons, services  # noqa: E402
from app.reco import reco_config as cfg  # noqa: E402
from app.reco import survey_map  # noqa: E402
from app.routers import search as search_router  # noqa: E402
from scripts import init_db, tag_review  # noqa: E402
from scripts import sync_store as sync  # noqa: E402
from tests.test_api import ApiTestCase  # noqa: E402
from tests.test_sync_store import IOS, PLAY, PNG, FakeStore, SyncTestCase, ios_app  # noqa: E402

TODAY = date.today()


# ---------- C19-a 캐시 ----------
class CatalogCacheTest(ApiTestCase):
    def catalog(self):
        return services.Catalog(self.db())

    def test_same_data_while_unchanged(self):
        self.assertIs(self.catalog().data, self.catalog().data)

    def test_tag_change_shows_at_once(self):
        before = self.catalog()
        self.assertNotIn("싱글", services.tag_names(before.get("odin")))
        conn = self.db()
        conn.execute("INSERT INTO game_tags (game_id, tag_id, auto) SELECT 'odin', id, 0 FROM tags "
                     "WHERE category = 'play' AND name = '싱글'")
        conn.commit()
        after = self.catalog()
        self.assertIsNot(after.data, before.data)
        self.assertIn("싱글", services.tag_names(after.get("odin")))

    def test_review_and_numbers_change(self):
        self.client.post("/api/users")
        conn = self.db()
        conn.execute("UPDATE games SET review_status = 'pending' WHERE id = 'dq8'")
        conn.commit()
        self.assertIsNone(self.catalog().get("dq8"))                        # 검수 대기로 → 바로 안 보임
        self.assertEqual(self.client.get("/api/games/dq8").status_code, 404)
        conn.execute("UPDATE games SET review_status = 'ok', installs = 123 WHERE id = 'dq8'")
        conn.commit()
        self.assertEqual(self.catalog().rows["dq8"]["installs"], 123)

    def test_other_connection_write(self):
        self.catalog()
        other = sqlite3.connect(self.db_path)                               # 다른 프로세스(수집·CLI)처럼 따로 연결
        other.execute("UPDATE games SET name = '이름 바뀜' WHERE id = 'ff6'")
        other.commit()
        other.close()
        self.assertEqual(self.catalog().get("ff6")["name"], "이름 바뀜")

    def test_tag_import_shows_in_search(self):
        self.client.post("/api/users")
        path = Path(self.tmp.name) / "t.csv"
        path.write_text("id,suggested_tags,checked\nodin,\"RPG, MMORPG, 싱글, 판타지\",1\n", encoding="utf-8")
        before = self.client.get("/api/search", params={"q": "싱글 MMORPG"}).json()
        self.assertTrue(before["partial"] or "odin" not in {g["id"] for g in before["games"]})
        with mock.patch.object(tag_review, "DB_PATH", self.db_path):
            tag_review.main(["--import", "--source", "ai", "--file", str(path)])
        after = self.client.get("/api/search", params={"q": "싱글 MMORPG"}).json()
        self.assertFalse(after["partial"])                                   # 이제 두 단어 다 맞음 (바로 반영)
        self.assertIn("odin", {g["id"] for g in after["games"]})

    def test_old_db_without_meta_still_works(self):
        conn = self.db()
        conn.execute("DROP TABLE catalog_meta")
        conn.commit()
        self.assertIsNone(services.catalog_key(conn))
        self.assertTrue(self.catalog().games)                               # 캐시 없이 그대로 읽음

    def test_survey_engine_cache_follows_tags(self):
        self.use_real_survey()
        conn = self.db()
        before = survey_map.engine_questions(conn)
        self.assertIsNotNone(before)
        self.assertIs(survey_map.engine_questions(conn), before)
        conn.execute("UPDATE games SET tag_source = 'ai' WHERE id = 'dq8'")  # 게임이 바뀌면 다시 만듦
        conn.commit()
        self.assertIsNot(survey_map.engine_questions(conn), before)

    def test_meta_triggers_in_schema(self):
        names = {r[0] for r in self.db().execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")}
        for table in ("games", "game_tags", "tags"):
            for op in ("insert", "update", "delete"):
                self.assertIn(f"catalog_bump_{table}_{op}", names)


# ---------- C19-b 수집 ----------
KO_TEXT = "한국어 설명입니다"


def play(title="새 게임", summary=KO_TEXT, score=4.2, ratings=50, installs=50_000, genre="GAME_PUZZLE"):
    return {"title": title, "developer": "Dev", "genreId": genre, "minInstalls": installs, "score": score,
            "ratings": ratings, "summary": summary, "description": summary, "released": "2025. 1. 1.",
            "free": True, "price": 0, "icon": None}


class AdmitTest(SyncTestCase):
    def sync(self):
        conn = self.db()
        return sync.Sync(conn, FakeStore(), 50, TODAY)

    def test_korean_ios_and_play(self):
        s = self.sync()
        self.assertIsNone(s.admit(sync.from_ios(ios_app("9", "게임", "D", "b.c", ["퍼즐"])), "chart"))
        no_ko = sync.from_ios(ios_app("9", "Game", "D", "b.c", ["퍼즐"], languages=("EN", "JA")))
        self.assertEqual(s.admit(no_ko, "chart"), "no_korean")
        self.assertIsNone(s.admit(sync.from_play("p", play()), "chart"))
        english = sync.from_play("p", play(title="Game", summary="English only"))
        self.assertEqual(s.admit(english, "chart"), "no_korean")             # Play는 한글로 근사

    def test_combined_uses_ios_languages(self):
        s = self.sync()
        both = sync.combine(sync.from_play("p", play()),
                            sync.from_ios(ios_app("9", "게임", "D", "p", ["퍼즐"], languages=("EN",))))
        self.assertEqual(s.admit(both, "chart"), "no_korean")               # 정확한 App Store 값이 이김

    def test_quality_only_for_new_feed(self):
        s = self.sync()
        low = sync.from_play("p", play(score=3.4))
        self.assertEqual(s.admit(low, "new"), "low_quality")
        self.assertIsNone(s.admit(low, "chart"))                            # 차트 게임은 그대로
        few = sync.from_play("p", play(ratings=sync.NEW_MIN_RATING_COUNT - 1, installs=sync.NEW_MIN_INSTALLS - 1))
        self.assertEqual(s.admit(few, "new"), "low_quality")
        for ok in (play(ratings=sync.NEW_MIN_RATING_COUNT, installs=0), play(ratings=0, installs=sync.NEW_MIN_INSTALLS)):
            self.assertIsNone(s.admit(sync.from_play("p", ok), "new"))

    def test_search_text_saved_and_refreshed(self):
        self.run_sync()
        hero = self.game(ios_id="1001")
        self.assertIn("자동 전투 방치형 판타지 RPG", hero["search_text"])     # Play 요약 + 전체 설명
        self.assertIn("두 번째 줄", hero["search_text"])                      # App Store 전체 설명 (화면엔 첫 줄만)

    def test_refresh_limit_oldest_first(self):
        conn = self.db()
        conn.execute("UPDATE games SET android_id = NULL, ios_id = NULL")
        conn.execute("UPDATE games SET android_id = 'com.hero.idle', updated_at = '2020-01-01 00:00:00' WHERE id = 'dq8'")
        conn.execute("UPDATE games SET android_id = 'com.new.puzzle', updated_at = '2026-01-01 00:00:00' WHERE id = 'ff6'")
        conn.commit()
        store = FakeStore(android_fail=())
        s = sync.Sync(conn, store, 50, TODAY, refresh_limit=1)
        s.refresh_existing({})
        self.assertEqual(store.calls, ["com.hero.idle"])                     # 오래된 것 하나만

    def test_new_feed_quality_in_run(self):
        from tests.test_sync_store import NewReleaseStore
        report = self.run_sync(NewReleaseStore())
        self.assertGreaterEqual(report["new_added"], 1)
        self.assertIn("low_quality", report)
        self.assertIn("no_korean", report)


class GenreScheduleTest(SyncTestCase):
    def setUp(self):
        super().setUp()
        from tests.test_c16 import GenreStore
        self.store_cls = GenreStore

    def run_with(self, genre, today=TODAY):
        store = self.store_cls()
        report = sync.run_sync(self.db_path, store, today=today, genre=genre)
        return store, report

    def test_default_daily_has_no_genre_charts(self):
        store, report = self.run_with(False)
        self.assertEqual(store.genre_calls, [])
        self.assertFalse(report["genre_charts"])

    def test_auto_weekly(self):
        store, report = self.run_with("auto")
        self.assertTrue(store.genre_calls)                                   # 처음엔 돌림
        self.assertTrue(report["genre_charts"])
        self.assertEqual(self.db().execute("SELECT genre_charts FROM sync_runs ORDER BY id DESC").fetchone()[0], 1)
        store, report = self.run_with("auto", TODAY)
        self.assertEqual(store.genre_calls, [])                              # 같은 주엔 안 돎
        later = TODAY + timedelta(days=sync.GENRE_EVERY_DAYS)
        store, report = self.run_with("auto", later)
        self.assertTrue(store.genre_calls)                                   # 7일 지나면 다시

    def test_force(self):
        self.run_with("auto")
        store, _ = self.run_with(True)
        self.assertTrue(store.genre_calls)

    def test_server_uses_auto(self):
        source = (BASE / "app" / "store_sync.py").read_text(encoding="utf-8")
        self.assertIn('run_sync(genre="auto")', source)


# ---------- C19-b 아이콘 ----------
class IconWebpTest(ApiTestCase):
    def test_to_webp_96(self):
        out = icons.to_webp(PNG)
        self.assertTrue(out.startswith(b"RIFF") and out[8:12] == b"WEBP")
        with Image.open(BytesIO(out)) as image:
            self.assertEqual(image.size, (icons.ICON_SIZE, icons.ICON_SIZE))
        self.assertLess(len(out), len(PNG))
        with self.assertRaises(ValueError):
            icons.to_webp(b"<html>")

    def test_convert_existing(self):
        folder = Path(self.tmp.name) / "games"
        folder.mkdir()
        (folder / "dq8.png").write_bytes(PNG)
        conn = self.db()
        conn.execute("UPDATE games SET thumbnail_url = '/static/img/games/dq8.png' WHERE id = 'dq8'")
        conn.commit()
        report = icons.convert_existing(conn, folder)
        self.assertEqual(report["converted"], 1)
        self.assertFalse((folder / "dq8.png").exists())
        self.assertTrue((folder / "dq8.webp").exists())
        self.assertEqual(conn.execute("SELECT thumbnail_url FROM games WHERE id = 'dq8'").fetchone()[0],
                         "/static/img/games/dq8.webp")


# ---------- C19-c 검색 ----------
class SearchC19Test(ApiTestCase):
    def setUp(self):
        super().setUp()
        conn = self.db()
        conn.execute("UPDATE games SET search_text = ? WHERE id = 'cookiekingdom'",
                     ("쿠키런 세계에 '치이카와' 콜라보 이벤트! 인기 웹툰 원작 캐릭터도 등장",))
        conn.execute("UPDATE games SET search_text = ? WHERE id = 'odin'", ("북유럽 신화를 바탕으로 한 소설 원작 MMORPG",))
        conn.execute("UPDATE games SET search_text = ? WHERE id = 'stardew'", ("만화풍 그래픽의 농장 게임",))
        conn.execute("UPDATE games SET search_text = ? WHERE id = 'gris'", ("A SHIP sails. tip: none here",))
        conn.execute("UPDATE games SET search_text = ? WHERE id = 'dq8'", ("원작의 감동을 그대로 옮긴 리마스터",))   # 단독 원작
        conn.execute("UPDATE games SET search_text = ? WHERE id = 'ff6'", ("주인공은 소설가 지망생. 콜라보 이벤트",))
        conn.commit()
        self.aliases = Path(self.tmp.name) / "aliases.json"
        self.aliases.write_text(json.dumps({"aliases": {"먼작귀": ["dq8"], "치이카와": ["dq8"]}}, ensure_ascii=False),
                                encoding="utf-8")
        patch = mock.patch.object(search_router, "ALIASES_PATH", self.aliases)
        patch.start()
        self.addCleanup(patch.stop)
        self.client.post("/api/users")

    def search(self, q):
        return self.client.get("/api/search", params={"q": q}).json()

    def ids(self, q):
        return [g["id"] for g in self.search(q)["games"]]

    def test_description_search(self):
        self.assertIn("cookiekingdom", self.ids("치이카와"))

    def test_alias_before_description(self):
        ids = self.ids("치이카와")
        self.assertEqual(ids[0], "dq8")                                      # 별칭 > 설명
        self.assertLess(ids.index("dq8"), ids.index("cookiekingdom"))
        card = next(g for g in self.search("치이카와")["games"] if g["id"] == "cookiekingdom")
        self.assertTrue(card.get("by_description"))

    def test_collab_badge(self):
        catalog = services.Catalog(self.db())
        self.assertTrue(catalog.badges.has("cookiekingdom", "콜라보"))
        self.assertTrue(catalog.badges.has("odin", "콜라보"))                # C19-e 마무리: 원작 종류(소설) + 원작
        self.assertFalse(catalog.badges.has("dq8", "콜라보"))                # 단독 "원작"은 아님
        self.assertFalse(catalog.badges.has("gris", "콜라보"))               # SHIP·tip의 ip는 아님
        self.assertIn("cookiekingdom", self.ids("콜라보"))
        self.assertIn("cookiekingdom", self.ids("협업"))
        self.assertIn("콜라보", self.client.get("/api/games/cookiekingdom").json()["badges"])

    def test_source_kind_and_collab(self):
        self.assertEqual(self.ids("소설 콜라보"), ["odin"])                  # 소설 원작 → 콜라보 배지 + 설명의 소설
        self.assertNotIn("ff6", self.ids("소설"))                            # 소설가 ≠ 소설 (아이러브커피 같은 오탐)
        self.assertIn("cookiekingdom", self.ids("웹툰 콜라보"))
        data = self.search("만화 콜라보")                                    # 만화풍(오탐)은 콜라보가 아니라 AND에서 빠짐
        self.assertNotIn("stardew", [g["id"] for g in data["games"]] if not data["partial"] else [])
        self.assertNotIn("stardew", self.ids("만화"))                         # 만화풍 ≠ 만화 (C19-e 마무리)

    def test_anime_keeps_tag(self):
        kinds = {k["word"]: k["kind"] for k in self.search("애니")["keywords"]}
        self.assertEqual(kinds["애니"], "desc")
        self.assertTrue(self.ids("애니"))                                      # 애니풍 태그 게임 그대로 나옴

    def test_dislike_rules(self):
        self.survey({"dislikes": ["genre:RPG"]})
        self.assertNotIn("cookiekingdom", self.ids("치이카와"))               # 설명으로 찾은 비선호(RPG)는 뺌
        ids = self.ids("치이카와")
        self.assertIn("dq8", ids)                                            # 별칭으로 찾은 건 남김
        card = next(g for g in self.search("치이카와")["games"] if g["id"] == "dq8")
        self.assertTrue(card.get("disliked"))
        self.assertNotIn("odin", self.ids("소설"))                           # 원작 종류로 찾은 비선호도 뺌

    def test_autocomplete_alias(self):
        items = self.client.get("/api/search/suggest", params={"q": "치이"}).json()["suggestions"]
        self.assertIn("dq8", [i.get("id") for i in items])

    def test_mcp_same_rules(self):
        from mcp_server import tools
        ro = sqlite3.connect(f"{self.db_path.as_uri()}?mode=ro", uri=True)
        ro.row_factory = sqlite3.Row
        self.addCleanup(ro.close)
        names = [g["id"] for g in tools.search_games(ro, "치이카와")["games"]]
        self.assertEqual(names[0], "dq8")
        self.assertIn("cookiekingdom", names)

    def test_collab_exclude_list(self):
        conn = self.db()
        conn.execute("INSERT INTO games (id, name, developer, source, review_status, search_text) VALUES "
                     "('NHNEnt-MSudda', '섯다', 'NHN', 'auto', 'ok', '홀덤과 섯다의 환상의 콜라보')")
        conn.execute("INSERT INTO game_tags (game_id, tag_id, auto) SELECT 'NHNEnt-MSudda', id, 1 FROM tags "
                     "WHERE category = 'genre' AND name = '캐주얼'")
        conn.commit()
        self.assertFalse(services.Catalog(self.db()).badges.has("NHNEnt-MSudda", "콜라보"))
        self.assertIn("NHNEnt-MSudda", cfg.COLLAB_EXCLUDE_IDS)

    def test_config(self):
        self.assertEqual(cfg.COLLAB_KEYWORDS, ("콜라보", "콜라보레이션", "collaboration"))   # C19-e
        self.assertEqual(cfg.COLLAB_WORDS_CASE, ())


# ---------- C19-e ----------
class C19eCollectTest(SyncTestCase):
    def add(self, gid, name, developer, status="pending", ios_id=None, text=None, tag_source="auto"):
        conn = self.db()
        conn.execute("INSERT INTO games (id, name, developer, source, review_status, ios_id, search_text, tag_source) "
                     "VALUES (?, ?, ?, 'auto', ?, ?, ?, ?)", (gid, name, developer, status, ios_id, text, tag_source))
        conn.commit()

    def test_rejudge_pending(self):
        self.add("base1", "용사 키우기", "Hero Games")
        conn = self.db()
        conn.execute("UPDATE games SET review_status = 'ok' WHERE id = 'base1'")
        conn.commit()
        self.add("series", "용사 키우기 2: 귀환", "Hero Games")              # 같은 개발사 시리즈 → 승인
        self.add("clone", "용사 키우기", "Copy Studio")                       # 다른 개발사·같은 이름 → 보류
        self.add("other", "전혀 다른 퍼즐", "Puzzle Co")                       # 비슷한 게임 없음 → 승인
        dry = {i["id"]: i for i in sync.rejudge_pending(self.db(), dry_run=True)}
        self.assertEqual(dry["series"]["status"], "ok")
        self.assertEqual(dry["clone"]["status"], "pending")
        self.assertEqual(dry["other"]["status"], "ok")
        self.assertEqual(self.game(id="series")["review_status"], "pending")   # dry-run은 안 바꿈
        conn = self.db()
        sync.rejudge_pending(conn)
        conn.commit()
        self.assertEqual(self.game(id="series")["review_status"], "ok")
        self.assertEqual(self.game(id="clone")["review_status"], "pending")

    def test_series_core(self):
        self.assertEqual(sync.series_core("용사 키우기 2: 귀환"), sync.series_core("용사 키우기"))
        self.assertEqual(sync.series_core("Legends II (Remastered)"), "legends")
        self.assertTrue(sync.near_same_name("Despotism 3k", "Despotism 3k (전제정치 3k)"))

    def test_ios_korean_needs_hangul_text(self):
        english = sync.from_ios({**ios_app("9", "Game", "D", "b.c", ["퍼즐"]), "description": "English only text"})
        self.assertFalse(english["korean"])                                   # KO 표시가 있어도 글에 한글이 없으면
        self.assertTrue(sync.from_ios(ios_app("9", "게임", "D", "b.c", ["퍼즐"]))["korean"])
        self.assertAlmostEqual(sync.hangul_ratio("가나 ab"), 0.5)

    def test_prune_non_korean(self):
        self.add("eng", "Some Game", "Dev", status="ok", ios_id="111", text="English description only")
        self.add("kor", "한국 게임", "Dev", status="ok", ios_id="112", text="한국어 설명이 있는 게임")
        self.add("checked", "Checked Game", "Dev", status="ok", ios_id="113", text="English", tag_source="ai")
        conn = self.db()
        hits = {h["id"] for h in sync.prune_non_korean(conn)}
        conn.commit()
        self.assertEqual(hits, {"eng"})
        self.assertEqual(self.game(id="eng")["review_status"], "rejected")     # 지우지 않고 숨김
        self.assertEqual(self.game(id="checked")["review_status"], "ok")       # 검수한 게임은 그대로

"""
C17 홈 "설문 맞춤 추천" 기준 + 세부 장르 장르 필터 고침 (docs/C17_지시.md, 11/30 결정).
- 맞춤 칸: 조건 통과 게임 중 취향 80% 이상이 3개 이상이면 80 기준, 아니면 60 기준. 60 미만은 어떤 경우에도 없음
  (탐색·대체 동작·미검수 채우기 없음). 조건 = 태그 검수(human·ai) 또는 설치 1만·별점 수 100 이상 + 태그 4개 이상 + 후보 거르기
- 새로 발견하기: 인디·신작, 취향 % 없음, 비선호(연관 포함) 제외, 맞춤 칸 게임과 안 겹침
- 세부 장르 → 장르 필터는 검수된 게임(human·ai)의 태그만 보고 정함
실행: python -m unittest discover tests   (프로젝트 최상위에서)
"""
import csv
import sys
from pathlib import Path
from unittest import mock

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from app import services  # noqa: E402
from app.reco import reco_config as cfg  # noqa: E402
from app.reco import survey_map  # noqa: E402
from app.reco.recommender import game_features  # noqa: E402
from scripts import tag_review  # noqa: E402
from tests.test_api import ApiTestCase  # noqa: E402
from tests.test_c12i import CUTE_RPG, RPG  # noqa: E402


class HomeCase(ApiTestCase):
    def setUp(self):
        super().setUp()
        self.percent = {}
        real = services.match_percent

        def fake(game, profile):   # 게임별 취향 %를 테스트가 정함 (나머지는 0)
            return self.percent.get(game["id"], 0) if profile is not None else real(game, profile)
        patch = mock.patch.object(services, "match_percent", side_effect=fake)
        patch.start()
        self.addCleanup(patch.stop)

    def start(self, group="survey", **survey):
        self.new_user(group)
        self.survey({"genres": ["RPG"], **survey})

    def home(self) -> dict:
        res = self.client.get("/api/feed", params={"section": "home"})
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()

    def rpg_with_tags(self, n=6) -> list[str]:
        """태그 4개 이상인 검수(human) RPG n개"""
        catalog = services.Catalog(self.db())
        ids = [g for g in RPG if g not in CUTE_RPG and len(game_features(catalog.get(g))) >= cfg.HOME_MIN_TAGS]
        self.assertGreaterEqual(len(ids), n)
        return ids[:n]


class HomeThresholdTest(HomeCase):
    def test_config(self):
        self.assertEqual((cfg.HOME_MIN_MATCH, cfg.HOME_LOW_MATCH, cfg.HOME_HIGH_MIN_COUNT), (80, 60, 3))

    def test_high_threshold_when_three_over_80(self):
        a, b, c, d, e, _ = self.rpg_with_tags()
        self.percent.update({a: 90, b: 85, c: 80, d: 75, e: 65})
        self.start()
        data = self.home()
        self.assertEqual((data["min_match"], data["high_match"]), (80, 80))
        self.assertEqual({g["id"] for g in data["games"]}, {a, b, c})      # 80 미만(75·65)은 안 나옴
        self.assertEqual(data["count"], 3)

    def test_low_threshold_when_fewer_than_three(self):
        a, b, c, d, e, f = self.rpg_with_tags()
        self.percent.update({a: 90, b: 85, c: 79, d: 60, e: 59, f: 30})
        self.start()
        data = self.home()
        self.assertEqual(data["min_match"], 60)
        self.assertEqual({g["id"] for g in data["games"]}, {a, b, c, d})   # 60 이상 전부, 59·30은 없음
        self.assertTrue(all(g["match"] >= 60 for g in data["games"]))

    def test_nothing_under_60_ever(self):
        for i, g in enumerate(self.rpg_with_tags()):
            self.percent[g] = 50 + i
        self.start()
        data = self.home()
        self.assertEqual(data["games"], [])                                 # 대체 동작·채우기 없음, 모자라면 0장
        self.assertEqual((data["min_match"], data["count"]), (60, 0))

    def test_no_explore_slot_in_home(self):
        for g in self.rpg_with_tags():
            self.percent[g] = 90
        self.start()
        games = self.home()["games"]
        self.assertTrue(games)
        self.assertTrue(all(g["slot"] == "추천" for g in games))

    def test_random_group_same_rule(self):
        a, b, c, d, e, f = self.rpg_with_tags()
        self.percent.update({a: 90, b: 70, c: 61, d: 59, e: 10})
        self.start(group="random")
        data = self.home()
        self.assertEqual(data["min_match"], 60)
        self.assertEqual({g["id"] for g in data["games"]}, {a, b, c})

    def test_at_most_limit(self):
        for g in RPG:
            self.percent[g] = 95
        self.start()
        self.assertLessEqual(len(self.home()["games"]), cfg.HOME_MATCH_LIMIT)

    def test_dislikes_excluded_even_at_high_percent(self):
        for g in RPG:
            self.percent[g] = 95
        self.start(dislikes=["genre:캐주얼"])                               # 캐주얼 → 귀여움 (연관 태그)
        data = self.home()
        self.assertFalse({g["id"] for g in data["games"]} & CUTE_RPG)
        self.assertFalse({g["id"] for g in data["discover"]} & CUTE_RPG)


class HomeTrustTest(HomeCase):
    def make_unchecked(self, game_id, installs=None, ratings=None, source="store"):
        conn = self.db()
        conn.execute("UPDATE games SET source = 'auto', tags_checked = 0, tag_source = ?, installs = ?, "
                     "store_rating_count = ? WHERE id = ?", (source, installs, ratings, game_id))
        conn.commit()

    def keep_tags(self, game_id, n):
        conn = self.db()
        keep = conn.execute("SELECT gt.rowid FROM game_tags gt JOIN tags t ON t.id = gt.tag_id WHERE gt.game_id = ? "
                            "ORDER BY t.category = 'genre' DESC, gt.rowid LIMIT ?", (game_id, n)).fetchall()
        conn.execute(f"DELETE FROM game_tags WHERE game_id = ? AND rowid NOT IN ({','.join('?' * len(keep))})",
                     (game_id, *[r[0] for r in keep]))
        conn.commit()

    def rpg_with_many_tags(self, n=2):
        """태그 HOME_MIN_TAGS개 이상인 RPG (미검수로 바꿔 씀)"""
        catalog = services.Catalog(self.db())
        ids = [g for g in RPG if g not in CUTE_RPG and len(game_features(catalog.get(g))) >= cfg.HOME_MIN_TAGS]
        self.assertGreaterEqual(len(ids), n)
        return ids[:n]

    def shown(self, game_id) -> bool:
        return game_id in {g["id"] for g in self.home()["games"]}

    def test_unchecked_obscure_excluded(self):
        a, *_ = self.rpg_with_tags()
        self.make_unchecked(a, installs=5000, ratings=20)
        self.percent[a] = 95
        self.start()
        self.assertFalse(self.shown(a))

    def test_unchecked_popular_allowed(self):
        a, b = self.rpg_with_many_tags()
        self.make_unchecked(a, installs=cfg.HOME_UNCHECKED_MIN_INSTALLS)
        self.make_unchecked(b, installs=10, ratings=cfg.HOME_UNCHECKED_MIN_RATINGS)
        self.percent.update({a: 95, b: 95})
        self.start()
        self.assertTrue(self.shown(a))                                     # 설치 1만 이상
        self.assertTrue(self.shown(b))                                     # 별점 수 100 이상

    def test_unchecked_auto_source_allowed(self):
        a, _ = self.rpg_with_many_tags()
        self.make_unchecked(a, installs=10_000_000, source="auto")          # C19-e에서 되돌림: 자동 태그 게임도 됨
        self.percent[a] = 99
        self.start()
        self.assertTrue(self.shown(a))

    def test_few_tags_excluded_even_if_popular(self):
        a, *_ = self.rpg_with_tags()
        self.make_unchecked(a, installs=10_000_000)
        self.keep_tags(a, cfg.HOME_MIN_TAGS - 1)
        self.percent[a] = 99
        self.start()
        self.assertFalse(self.shown(a))


class DiscoverTest(HomeCase):
    def test_discover_cards(self):
        for g in RPG:
            self.percent[g] = 95
        self.start()
        data = self.home()
        home_ids = {g["id"] for g in data["games"]}
        catalog = services.Catalog(self.db())
        for g in data["discover"]:
            self.assertEqual(g["slot"], "탐색")
            self.assertIsNone(g["match"])                                  # 취향 % 안 보냄
            self.assertNotIn(g["id"], home_ids)                            # 맞춤 칸과 안 겹침
            self.assertTrue(g["indie"] or {"신작", "인디"} & set(catalog.badges.of(g["id"])))
        self.assertLessEqual(len(data["discover"]), cfg.DISCOVER_LIMIT)

    def test_old_match_section_unchanged(self):
        self.start()
        data = self.client.get("/api/feed", params={"section": "match", "limit": 9, "min_match": 60}).json()
        self.assertIn("fallback", data)                                    # 시뮬레이션이 쓰는 예전 응답 그대로


class GenreFilterFixTest(ApiTestCase):
    """세부 장르 → 장르 필터는 검수(human·ai) 게임만 (C16 scale_notes 1번)"""
    def genres_for(self, subgenre):
        return survey_map._tag_genres(self.db()).get(("subgenre", subgenre), [])

    def tag_puzzle_game(self, source):
        conn = self.db()
        puzzle = conn.execute("SELECT gt.game_id FROM game_tags gt JOIN tags t ON t.id = gt.tag_id "
                              "WHERE t.category = 'genre' AND t.name = '퍼즐' LIMIT 1").fetchone()[0]
        tag = conn.execute("SELECT id FROM tags WHERE category = 'subgenre' AND name = '턴제RPG'").fetchone()[0]
        conn.execute("INSERT OR IGNORE INTO game_tags (game_id, tag_id, auto) VALUES (?, ?, 1)", (puzzle, tag))
        conn.execute("UPDATE games SET tag_source = ? WHERE id = ?", (source, puzzle))
        conn.commit()

    def test_auto_tag_does_not_widen_filter(self):
        self.assertEqual(self.genres_for("턴제RPG"), ["RPG"])
        self.tag_puzzle_game("auto")
        self.assertEqual(self.genres_for("턴제RPG"), ["RPG"])              # 자동 태그 게임은 장르 필터에 안 들어감
        self.tag_puzzle_game("store")
        self.assertEqual(self.genres_for("턴제RPG"), ["RPG"])

    def test_checked_tag_counts(self):
        self.tag_puzzle_game("ai")
        self.assertEqual(set(self.genres_for("턴제RPG")), {"RPG", "퍼즐"})  # 검수된 게임이면 그 장르도

    def test_survey_answer_uses_fixed_filter(self):
        self.tag_puzzle_game("auto")
        self.use_real_survey()
        self.assertEqual(self.client.post("/api/users").status_code, 200)
        res = self.answer({"q1": ["both"], "q2": ["any"], "q3": ["subgenre:턴제RPG", "mood:판타지"], "q4": ["none"], "q5": []})
        self.assertEqual(res.status_code, 200, res.text)
        from app.reco import repository as repo
        self.assertEqual(repo.load_survey(self.db(), self.uid())["genres"], ["RPG"])


class TagReviewFileTest(ApiTestCase):
    def test_import_other_file_ignores_extra_columns(self):
        path = Path(self.tmp.name) / "batch.csv"
        with path.open("w", encoding="utf-8-sig", newline="") as f:
            f.write("# 안내 줄\n")
            writer = csv.writer(f)
            writer.writerow(["id", "name", "suggested_tags", "checked", "확신", "메모"])
            writer.writerow(["dq8", "드퀘8", "RPG, 턴제RPG, 싱글, 판타지", "1", "높음", "메모"])
            writer.writerow(["ff6", "ff6", "RPG, 턴제RPG", "", "보류", "건너뜀"])
        with mock.patch.object(tag_review, "DB_PATH", self.db_path):
            tag_review.main(["--import", "--source", "ai", "--file", str(path)])
        rows = {r["id"]: r["tag_source"] for r in self.db().execute("SELECT id, tag_source FROM games "
                                                                   "WHERE id IN ('dq8', 'ff6')")}
        self.assertEqual(rows, {"dq8": "ai", "ff6": "human"})              # 보류(빈칸)는 그대로


class HomeScreenTest(ApiTestCase):
    def test_home_js(self):
        text = (BASE / "static" / "js" / "home.js").read_text(encoding="utf-8")
        self.assertIn("/api/feed?section=home", text)
        self.assertIn("따봉을 누를수록 더 잘 맞는 게임만 보여 드려요", text)
        self.assertIn("인기 랭킹 보기", text)
        self.assertIn("취향 ${match.minMatch}% 이상", text)                 # 제목 옆 지금 기준
        self.assertIn("discover.hidden = !fresh.length", text)             # 새로 발견하기는 있을 때만 보임
        self.assertNotIn("min_match=60", text)

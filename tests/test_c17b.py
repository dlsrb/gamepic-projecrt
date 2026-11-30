"""
C17-b "취향 아니에요" (홈 맞춤 추천·새로 발견하기 카드, 게임 상세). 서버의 관심 없음(dislike) 반응 그대로 +
되돌리기(DELETE /api/reactions/dislike/{id}, 따봉 취소처럼 점수 재계산). 실험 그룹 규칙(반응 점수는 feedback만) 그대로.
실행: python -m unittest discover tests   (프로젝트 최상위에서)
"""
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from app import services  # noqa: E402
from app.reco import repository as repo  # noqa: E402
from tests.test_api import ApiTestCase  # noqa: E402
from tests.test_c12i import RPG  # noqa: E402
from tests.test_c17 import HomeCase  # noqa: E402


class DislikeCase(ApiTestCase):
    def scores(self):
        return {(r["tag_id"], r["score"]) for r in self.db().execute(
            "SELECT tag_id, score FROM user_tag_scores WHERE user_id = ? ORDER BY tag_id", (self.uid(),))}

    def dislikes(self, game_id):
        return self.db().execute("SELECT COUNT(*) FROM reactions WHERE user_id = ? AND game_id = ? AND type = 'dislike'",
                                 (self.uid(), game_id)).fetchone()[0]

    def dislike(self, game_id):
        res = self.client.post("/api/reactions", json={"game_id": game_id, "type": "dislike"})
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()

    def undo(self, game_id):
        res = self.client.delete(f"/api/reactions/dislike/{game_id}")
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()


class UndoDislikeTest(DislikeCase):
    def setUp(self):
        super().setUp()
        self.new_user("feedback")
        self.survey({"genres": ["RPG"], "subgenres": ["턴제RPG"]})

    def test_undo_restores_scores(self):
        before = self.scores()
        self.assertTrue(self.dislike("dq8")["applied"])
        self.assertNotEqual(self.scores(), before)                      # 관심 없음 = 태그 점수 내려감
        result = self.undo("dq8")
        self.assertEqual(result, {"cancelled": True, "disliked": False})
        self.assertEqual(self.dislikes("dq8"), 0)
        self.assertEqual(self.scores(), before)                         # 점수도 그대로 되돌아옴

    def test_undo_twice(self):
        self.dislike("dq8")
        self.undo("dq8")
        self.assertEqual(self.undo("dq8")["cancelled"], False)          # 없으면 False (오류 아님)

    def test_undo_removes_only_latest(self):
        before = self.scores()
        self.dislike("dq8")
        once = self.scores()
        self.dislike("dq8")                                             # 관심 없음은 매번 반영 (기존 규칙)
        self.assertEqual(self.undo("dq8")["disliked"], True)            # 하나만 지움
        self.assertEqual(self.dislikes("dq8"), 1)
        self.assertEqual(self.scores(), once)
        self.undo("dq8")
        self.assertEqual(self.scores(), before)

    def test_other_reactions_untouched(self):
        self.client.post("/api/reactions", json={"game_id": "dq8", "type": "like"})
        self.dislike("dq8")
        self.undo("dq8")
        self.assertTrue(self.client.get("/api/games/dq8").json()["liked"])

    def test_unknown_game(self):
        self.assertEqual(self.client.delete("/api/reactions/dislike/no-such-game").status_code, 404)

    def test_detail_flag(self):
        self.assertFalse(self.client.get("/api/games/dq8").json()["disliked"])
        self.dislike("dq8")
        self.assertTrue(self.client.get("/api/games/dq8").json()["disliked"])
        self.undo("dq8")
        self.assertFalse(self.client.get("/api/games/dq8").json()["disliked"])


class ExperimentGroupTest(DislikeCase):
    """반응 점수는 feedback 그룹만 추천에 씀 (C4 규칙 그대로). 다시 안 보이는 건(seen) 세 그룹 모두"""
    def weights(self):
        catalog = services.Catalog(self.db())
        user = self.db().execute("SELECT * FROM users WHERE id = ?", (self.uid(),)).fetchone()
        return dict(services.profile_for(self.db(), user, catalog).weights)

    def check(self, group, changes):
        self.new_user(group)
        self.survey({"genres": ["RPG"], "subgenres": ["턴제RPG"]})
        before = self.weights()
        self.dislike("dq8")
        self.assertEqual(self.weights() != before, changes)
        self.undo("dq8")
        self.assertEqual(self.weights(), before)

    def test_feedback_uses_scores(self):
        self.check("feedback", True)

    def test_survey_and_random_ignore_scores(self):
        self.check("survey", False)
        self.check("random", False)


class HomeDismissTest(HomeCase, DislikeCase):
    def test_dismissed_game_leaves_home_and_returns_after_undo(self):
        for g in RPG:
            self.percent[g] = 90
        self.start()
        first = self.home()["games"][0]["id"]
        self.dislike(first)
        data = self.home()
        self.assertNotIn(first, {g["id"] for g in data["games"]})       # 다시 안 나옴 (본 게임)
        self.assertNotIn(first, {g["id"] for g in data["discover"]})
        self.undo(first)
        self.assertIn(first, {g["id"] for g in self.home()["games"]})   # 되돌리면 다시 나옴

    def test_discover_card_dismiss(self):
        self.start()
        found = [g["id"] for g in self.home()["discover"]]
        if not found:
            self.skipTest("새로 발견하기 후보가 없음")
        self.dislike(found[0])
        self.assertNotIn(found[0], {g["id"] for g in self.home()["discover"]})


class ScreenTextTest(ApiTestCase):
    def read(self, name):
        return (BASE / "static" / "js" / name).read_text(encoding="utf-8")

    def test_common(self):
        text = self.read("common.js")
        self.assertIn('export const NOT_FOR_ME = "취향 아니에요"', text)
        self.assertIn("export const UNDO_MS = 5000", text)
        self.assertIn("/api/reactions/dislike/", text)
        self.assertIn('label: "되돌리기"', text)

    def test_home_and_detail_use_it(self):
        self.assertIn("onDismiss: dismissFrom(games, renderMatch)", self.read("home.js"))
        self.assertIn("onDismiss: dismissFrom(fresh, renderDiscover)", self.read("home.js"))
        self.assertIn("notForMeButton(game)", self.read("game.js"))

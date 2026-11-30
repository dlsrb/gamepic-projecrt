"""
C18 페르소나 시뮬레이션 (docs/C18_페르소나시뮬_지시.md). 시뮬레이터 안의 가상 사용자 성격일 뿐 — 실제 DB·seed·zip·git엔 없음.
- 페르소나 규칙: 장르 겹침 없음, 개수 범위, 플레이 시간 분포·태그, 일부는 싫어하는 장르를 설문에 안 밝힘, id만(이름 없음)
- 시드 같으면 같은 결과, 실제 DB·seed 해시 그대로, 결과 파일은 git·zip 제외
- 홈은 section=home + 카드 "취향 아니에요" (C17-b)
실행: python -m unittest discover tests   (프로젝트 최상위에서)
"""
import csv
import hashlib
import json
import os
import random
import re
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from scripts import pack_for_replit, simulate_users as sim  # noqa: E402

REAL_DB = BASE / "data" / "gamepick.db"
SEED_DB = BASE / "data" / "seed.db"


def digest(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def people(n=3000, seed=1):
    rng = random.Random(seed)
    bases = [sim.PERSONAS[i % len(sim.PERSONAS)] for i in range(n)]
    return [sim.make_persona(i, base, rng) for i, base in enumerate(bases)]


class PersonaRuleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.people = people()

    def test_genres_no_overlap_and_counts(self):
        for p in self.people:
            self.assertTrue(1 <= len(p["likes_genres"]) <= 3, p)
            self.assertTrue(0 <= len(p["dislikes_genres"]) <= 2, p)
            self.assertFalse(set(p["likes_genres"]) & set(p["dislikes_genres"]), p)
            self.assertTrue(set(p["likes_genres"]) | set(p["dislikes_genres"]) <= set(sim.GENRES))
            self.assertFalse(p["hidden_like"] & p["hidden_dislike"], p)

    def test_play_time_and_tags(self):
        for p in self.people:
            self.assertIn(p["play_time"], sim.PLAY_TIMES)
            time_tags = set(p["time_tags"])
            if p["play_time"] <= 1:
                self.assertTrue(time_tags <= sim.SHORT_TAGS)
            elif p["play_time"] >= 3:
                self.assertTrue(time_tags <= sim.LONG_TAGS)
            else:
                self.assertEqual(time_tags, set())
            self.assertTrue(time_tags <= p["hidden_like"])
        short = [p["play_time"] for p in self.people if p["type"] in sim.SHORT_TYPES]
        long = [p["play_time"] for p in self.people if p["type"] in sim.LONG_TYPES]
        self.assertLess(sum(short) / len(short), sum(long) / len(long))       # 가벼운 유형이 더 짧게
        self.assertEqual(set(Counter(p["play_time"] for p in self.people)), set(sim.PLAY_TIMES))  # 다섯 구간 모두 나옴

    def test_survey_answers_follow_persona(self):
        for p in self.people:
            self.assertGreaterEqual(len(p["q3"]), 2)                            # 설문 3번 최소 2개
            self.assertTrue({f"genre:{g}" for g in p["likes_genres"]} <= set(p["q3"]))
            declared = {v.split(":", 1)[1] for v in p["q4"] if v.startswith("genre:")}
            self.assertEqual(declared, set(p["dislikes_genres"]) - set(p["concealed"]))
            self.assertTrue(set(p["concealed"]) <= set(p["dislikes_genres"]))

    def test_some_conceal(self):
        with_dislikes = [p for p in self.people if p["dislikes_genres"]]
        rate = sum(1 for p in with_dislikes if p["concealed"]) / len(with_dislikes)
        self.assertAlmostEqual(rate, sim.CONCEAL_P, delta=0.04)                 # 약 20%는 설문에 안 밝힘

    def test_ids_and_text(self):
        for p in self.people[:200]:
            self.assertRegex(p["pid"], r"^sim-\d{4}$")
            self.assertTrue(p["persona_text"].startswith("하루 "))
            for g in p["likes_genres"]:
                self.assertIn(g, p["persona_text"])

    def test_same_seed_same_people(self):
        a, b = people(300, seed=9), people(300, seed=9)
        self.assertEqual([sim.persona_row(x) for x in a], [sim.persona_row(x) for x in b])
        self.assertNotEqual([sim.persona_row(x) for x in a], [sim.persona_row(x) for x in people(300, seed=10)])


@unittest.skipUnless(REAL_DB.exists(), "data/gamepick.db가 없어 페르소나 시뮬 실행 확인을 건너뜀")
class PersonaRunTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.before = {p: digest(p) for p in (REAL_DB, SEED_DB)}
        cls.runs = [cls.run_sim(Path(cls.tmp.name) / f"run{i}") for i in (1, 2)]
        cls.after = {p: digest(p) for p in (REAL_DB, SEED_DB)}

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    @classmethod
    def run_sim(cls, folder: Path) -> dict:
        folder.mkdir(parents=True)
        env = {k: v for k, v in os.environ.items() if k not in ("DB_PATH", "RATE_LIMITS", "PYTHONHASHSEED")}
        subprocess.run([sys.executable, str(BASE / "scripts" / "simulate_users.py"), "--persona", "--users", "8",
                        "--days", "2", "--seed", "5", "--force", "--no-bench", "--out", str(folder / "s.db"),
                        "--metrics", str(folder / "m.json"), "--report", str(folder / "r.md"),
                        "--personas-csv", str(folder / "p.csv")], check=True, capture_output=True, env=env, timeout=900)
        with (folder / "p.csv").open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        return {"metrics": json.loads((folder / "m.json").read_text(encoding="utf-8")), "csv": rows}

    def test_real_db_untouched(self):
        self.assertEqual(self.before, self.after)

    def test_same_seed_same_result(self):
        volatile = {"elapsed_seconds", "speed", "first_day", "last_day"}
        a, b = ({k: v for k, v in r["metrics"].items() if k not in volatile} for r in self.runs)
        self.assertEqual(a, b)
        self.assertEqual(self.runs[0]["csv"], self.runs[1]["csv"])

    def test_metrics(self):
        m = self.runs[0]["metrics"]
        self.assertEqual(m["persona"]["people"], 8)
        self.assertEqual(m["violations"]["home"], 0)
        self.assertEqual(m["persona"]["declared_bad_genre_shown"], 0)          # 밝힌 싫어하는 장르는 홈 맞춤 칸에 없음
        self.assertIn("hidden_match2", m["home"]["by_group"][next(iter(m["home"]["by_group"]))])
        self.assertIn("buckets", m["home"]["cards"])

    def test_csv_has_ids_only(self):
        rows = self.runs[0]["csv"]
        self.assertEqual(len(rows), 8)
        self.assertEqual(list(rows[0]), sim.PERSONA_FIELDS + ["group"])
        self.assertTrue(all(re.fullmatch(r"sim-\d{4}", r["pid"]) for r in rows))


class SimulatorHomeTest(unittest.TestCase):
    def test_uses_home_section_and_card_dismiss(self):
        text = (BASE / "scripts" / "simulate_users.py").read_text(encoding="utf-8")
        self.assertIn('params={"section": "home"}', text)
        self.assertNotIn('"section": "match"', text)
        self.assertIn("def dismiss(self", text)

    def test_results_not_in_git_or_zip(self):
        files = ("data/sim_persona.db", "data/sim_persona_metrics.json", "data/sim_persona_report.md",
                 "data/big_persona.db", "data/big_persona_metrics.json", "data/sim_c18base_metrics.json")
        patterns = pack_for_replit.read_ignore(BASE) + pack_for_replit.ALWAYS_SKIP
        for rel in files:
            self.assertTrue(pack_for_replit.ignored(rel, patterns), rel)
        if (BASE / ".git").exists():
            for rel in files:
                ok = subprocess.run(["git", "check-ignore", "-q", rel], cwd=BASE).returncode == 0
                self.assertTrue(ok, f"{rel}가 .gitignore에 안 걸림")


if __name__ == "__main__":
    unittest.main()

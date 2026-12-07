"""
C17 확인용 (읽기만, 임시 사본에서). 결과 표를 출력하고 data/c17_check.json에 저장 (git 제외).

  python scripts/home_match_check.py genre   # 세부 장르 → 장르 필터 고치기 전/후: 시뮬 유형(페르소나)별 숨은 취향 일치
  python scripts/home_match_check.py dist    # 홈 맞춤 칸 바꾸기 전/후: 80/60 기준 결과, 낮은 %가 들어오던 길

genre: 실제 DB(+ 있으면 big.db) 사본에 유형마다 가상 사용자 1명을 설문 API로 만들고(설문 그룹, 비선호는 유형대로)
       "전" = 장르 필터를 모든 게임으로(GENRE_FILTER_SOURCES=None) + 예전 홈(match, 60%), "후" = 검수 게임만 + 예전 홈,
       "후+C17" = 검수 게임만 + 새 홈(80%)
dist:  sim.db 유형마다 대표 사용자 3명 + 실제 사용자 (사본). "전" = 예전 장르 필터·예전 홈, "후" = 고친 필터·새 홈
"""
import json
import os
import random
import sqlite3
import sys
import tempfile
from collections import Counter
from pathlib import Path
from unittest import mock

BASE_DIR = Path(__file__).resolve().parent.parent
DATA = BASE_DIR / "data"
OUT = DATA / "c17_check.json"
OLD_LIMIT, OLD_MIN = 9, 60          # C17 전 home.js 값
ANSWERS = {"q1": ["both"], "q2": ["any"], "q5": []}


def copy_db(src: Path, folder: Path, name: str) -> Path:
    dst = folder / name
    a, b = sqlite3.connect(f"{src.resolve().as_uri()}?mode=ro", uri=True), sqlite3.connect(dst)
    try:
        a.backup(b)
    finally:
        a.close()
        b.close()
    return dst


def boot(db: Path):
    """앱을 이 사본에 붙임 (프로세스마다 한 번)"""
    os.environ.update(DB_PATH=str(db), RATE_LIMITS="off", STORE_SYNC="false", ICON_FETCH="false", BACKUP="false")
    sys.path.insert(0, str(BASE_DIR))
    from app import config
    assert Path(config.DB_PATH).resolve() == db.resolve()


def personas():
    sys.path.insert(0, str(BASE_DIR / "scripts"))
    from simulate_users import PERSONAS
    return PERSONAS


def hidden(features: set[str], persona: dict) -> tuple[bool, bool]:
    return bool(features & persona["hidden_like"]), bool(features & persona["hidden_dislike"])


def old_home(conn, user, catalog):
    from app import services
    random.seed(0)
    return services.match_feed(conn, user, catalog, OLD_LIMIT, OLD_MIN)


def new_home(conn, user, catalog):
    from app import services
    random.seed(0)
    return services.home_match(conn, user, catalog, 9)


def describe(cards, catalog, persona, genres_chosen):
    from app.reco.recommender import game_features
    feats = [set(game_features(catalog.get(c["id"]))) for c in cards]
    hits = [hidden(f, persona) for f in feats]
    n = len(cards)
    return {"cards": n,
            "hidden_match": round(sum(1 for h, b in hits if h and not b) / n, 3) if n else None,
            "off_genre": sum(1 for c in cards if genres_chosen and c["genre"] not in genres_chosen),
            "under80": sum(1 for c in cards if (c.get("match") or 0) < 80)}


# ---------- genre ----------
def genre_check(src: Path) -> list[dict]:
    from fastapi.testclient import TestClient

    from app import services
    from app.main import app
    from app.reco import survey_map
    conn = sqlite3.connect(os.environ["DB_PATH"])
    conn.row_factory = sqlite3.Row
    rows = []
    users = {}
    for p in personas():
        client = TestClient(app)
        client.post("/api/users")
        uid = conn.execute("SELECT id FROM users ORDER BY rowid DESC LIMIT 1").fetchone()[0]
        q4 = p["q4"] or ["none"]
        extra = {"q6": [p["q6"]]} if p.get("q6") else {}   # C19-e: 유형의 과금 선호(광고·가챠 싫어요)도 시뮬처럼
        res = client.post("/api/survey/answers", json={"answers": {**ANSWERS, "q3": p["q3"], "q4": q4, **extra}})
        assert res.status_code == 200, res.text
        conn.execute("UPDATE users SET exp_group = 'survey' WHERE id = ?", (uid,))
        conn.commit()
        users[p["key"]] = uid
    for state, sources in (("전", None), ("후", ("human", "ai"))):
        with mock.patch.object(survey_map, "GENRE_FILTER_SOURCES", sources):
            catalog = services.Catalog(conn)
            for p in personas():
                user = conn.execute("SELECT * FROM users WHERE id = ?", (users[p["key"]],)).fetchone()
                profile = services.profile_for(conn, user, catalog)
                chosen = {v.split(":", 1)[1] for v in p["q3"] if v.startswith("genre:")}
                cards, fallback = old_home(conn, user, catalog)
                row = {"db": src.name, "state": state, "persona": p["label"], "key": p["key"],
                       "filter_genres": len(profile.genres), "fallback": fallback,
                       **describe(cards, catalog, p, chosen)}
                if state == "후":
                    new_cards, count, threshold = new_home(conn, user, catalog)
                    row["c17"] = {**describe(new_cards, catalog, p, chosen), "eligible": count, "threshold": threshold,
                                  "under60": sum(1 for c in new_cards if (c["match"] or 0) < 60),
                                  "eligible_at": eligible_at(conn, user, catalog),
                                  "top_match": top_match(catalog, profile)}
                rows.append(row)
    conn.close()
    return rows


# ---------- dist ----------
def classify_old(cards, fallback, catalog) -> Counter:
    """예전 홈 카드가 어느 길로 들어왔나 + 80% 미만인지"""
    c = Counter()
    for card in cards:
        low = (card.get("match") or 0) < 80
        if fallback:
            path = "대체 동작"
        elif card.get("slot") == "탐색":
            path = "탐색 칸"
        elif not catalog.checked(catalog.get(card["id"])):
            path = "미검수 채우기"
        else:
            path = "기준 통과(60%)"
        c[path] += 1
        if low:
            c[f"{path} <80"] += 1
    return c


THRESHOLDS = (60, 70, 80)


def eligible_at(conn, user, catalog) -> dict:
    """새 규칙(믿을 만한 태그·태그 4개 이상·채우기 없음)에서 기준 % 하나만 쓸 때 맞춤 칸 후보 수 — 참고용"""
    from app import services
    profile = services.profile_for(conn, user, catalog)
    return {t: sum(1 for g in catalog.games if services.home_eligible(catalog, g, profile, t)) for t in THRESHOLDS}


def top_match(catalog, profile) -> list[int]:
    """새 규칙 후보(믿을 만한 태그·태그 4개 이상·거르기 통과) 중 취향 % 상위 3개 — 80%에 얼마나 가까운지"""
    from app import services
    from app.reco.recommender import game_features
    from app.reco.reco_config import HOME_MIN_TAGS
    values = [services.match_percent(g, profile) for g in catalog.games
              if services.home_trusted(catalog.rows[g["id"]]) and len(game_features(g)) >= HOME_MIN_TAGS
              and services.passes_filter(g, profile)]
    return sorted(values, reverse=True)[:3]


def hidden_rate(cards, catalog, persona_key):
    """sim 유형의 숨은 취향 일치 (1개 기준, 숨은 비선호 없음). 실제 사용자(유형 없음)는 None"""
    if not persona_key or not cards:
        return None
    from app.reco.recommender import game_features
    p = next(x for x in personas() if x["key"] == persona_key)
    hits = [hidden(set(game_features(catalog.get(c["id"]))), p) for c in cards]
    return round(sum(1 for h, b in hits if h and not b) / len(cards), 3)


def bucket(n: int) -> str:
    return "0" if n == 0 else "1~2" if n <= 2 else "3~5" if n <= 5 else "6+"


def dist_check(label: str, user_ids: list[tuple[str, str | None]]) -> list[dict]:
    from app import services
    from app.reco import survey_map
    conn = sqlite3.connect(os.environ["DB_PATH"])
    conn.row_factory = sqlite3.Row
    rows = []
    for uid, persona in user_ids:
        user = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
        with mock.patch.object(survey_map, "GENRE_FILTER_SOURCES", None):
            catalog = services.Catalog(conn)
            cards, fallback = old_home(conn, user, catalog)
            before = classify_old(cards, fallback, catalog)
        catalog = services.Catalog(conn)
        new_cards, count, threshold = new_home(conn, user, catalog)
        profile = services.profile_for(conn, user, catalog)
        loose = sum(1 for g in catalog.games if services.passes_filter(g, profile)
                    and services.match_percent(g, profile) >= 80 and not services.home_eligible(catalog, g, profile))
        unchecked80 = [g["name"] for g in catalog.games
                       if catalog.rows[g["id"]]["tag_source"] in ("auto", "store") and services.passes_filter(g, profile)
                       and services.match_percent(g, profile) >= 80]
        rows.append({"set": label, "persona": persona or "실제 사용자", "group": user["exp_group"],
                     "before_cards": len(cards), "before_under80": sum(v for k, v in before.items() if k.endswith("<80")),
                     "before_paths": dict(before), "eligible": count, "threshold": threshold,
                     "bucket": bucket(len(new_cards)),
                     "after_cards": len(new_cards), "after_under80": sum(1 for c in new_cards if (c["match"] or 0) < 80),
                     "after_under60": sum(1 for c in new_cards if (c["match"] or 0) < 60),
                     "after_hidden": hidden_rate(new_cards, catalog, persona),
                     "excluded_80_unchecked_or_few_tags": loose, "eligible_at": eligible_at(conn, user, catalog), "unchecked_over80_examples": unchecked80[:5]})
    conn.close()
    return rows


def transplant(sim: Path, target: Path, user_ids: list[str]) -> Path:
    """sim.db의 사용자(설문·반응·태그 점수)를 target 사본으로 옮김 (C19-d: 확장한 게임 목록에서 같은 사람을 다시 보려고)"""
    conn = sqlite3.connect(target.resolve().as_uri(), uri=True)   # URI로 열어야 읽기 전용 ATTACH가 됨
    try:
        conn.execute("ATTACH DATABASE ? AS s", (f"{sim.resolve().as_uri()}?mode=ro",))
        marks = ",".join("?" * len(user_ids))
        for table, key in (("users", "id"), ("survey_answers", "user_id"), ("user_tag_scores", "user_id"),
                           ("reactions", "user_id")):
            cols = [r[1] for r in conn.execute(f"PRAGMA main.table_info({table})")
                    if not (table == "reactions" and r[1] == "id")]
            src = {r[1] for r in conn.execute(f"PRAGMA s.table_info({table})")}
            cols = [c for c in cols if c in src]
            conn.execute(f"INSERT OR IGNORE INTO main.{table} ({','.join(cols)}) "
                         f"SELECT {','.join(cols)} FROM s.{table} WHERE {key} IN ({marks})", user_ids)
        conn.commit()
        conn.execute("DETACH DATABASE s")
    finally:
        conn.close()
    return target


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    step = sys.argv[1] if len(sys.argv) > 1 else "genre"
    if step in ("genre-one", "dist-one"):   # 자식 프로세스: 앱은 DB 하나에만 붙일 수 있어서
        db = Path(sys.argv[2])
        boot(db)
        if step == "genre-one":
            result = genre_check(Path(sys.argv[3]))
        else:
            ids = json.loads(sys.argv[3])
            result = dist_check(sys.argv[4], [tuple(x) for x in ids])
        print(json.dumps(result, ensure_ascii=False))
        return
    import subprocess
    env = {k: v for k, v in os.environ.items() if k not in ("DB_PATH", "RATE_LIMITS")}
    env["PYTHONIOENCODING"] = "utf-8"

    def child(*args):
        out = subprocess.run([sys.executable, __file__, *map(str, args)], env=env, capture_output=True, timeout=1800)
        if out.returncode:
            raise SystemExit(out.stderr.decode("utf-8", "replace"))
        return json.loads(out.stdout.decode("utf-8").strip().splitlines()[-1])

    saved = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tmp = Path(tmp)
        if step == "genre":
            rows = []
            for src in (DATA / "gamepick.db", DATA / "big_base.db"):
                if src.exists():
                    rows += child("genre-one", copy_db(src, tmp, src.name), src)
            saved["genre"] = rows
        else:
            rows = []
            sim = DATA / "sim.db"
            if sim.exists():
                ro = sqlite3.connect(f"{sim.as_uri()}?mode=ro", uri=True)
                ids = []
                for (key,) in ro.execute("SELECT DISTINCT persona FROM sim_users WHERE kind = 'user' ORDER BY persona"):
                    ids += [[uid, key] for (uid,) in ro.execute(
                        "SELECT user_id FROM sim_users WHERE persona = ? ORDER BY rowid LIMIT 3", (key,))]
                ro.close()
                if "--expanded" in sys.argv:   # C19-d: 같은 사용자를 확장한 실제 DB 사본에 옮겨서 (게임 목록만 지금 것)
                    sim_copy = transplant(sim, copy_db(DATA / "gamepick.db", tmp, "expanded.db"), [i for i, _ in ids])
                    rows += child("dist-one", sim_copy, json.dumps(ids), "sim 사용자 · 확장 DB")
                    sim = None
            if sim is not None and sim.exists():
                sim_copy = copy_db(sim, tmp, "sim.db")
                batch = DATA / "tag_review_batch2.csv"
                if batch.exists():  # C17: 실제 DB에 넣은 AI 초안 2차를 사본에도 (sim.db는 C14 때 태그라서)
                    sys.path.insert(0, str(BASE_DIR))
                    from scripts import tag_review
                    conn = sqlite3.connect(sim_copy)
                    conn.row_factory = sqlite3.Row
                    report = tag_review.import_csv(conn, path=batch, source="ai")
                    conn.close()
                    print(f"sim.db 사본에 AI 초안 2차: 태그 바꿈 {len(report['changed'])}, 건너뜀 {len(report['skipped'])}",
                          file=sys.stderr)
                rows += child("dist-one", sim_copy, json.dumps(ids), "sim.db")
            real = DATA / "gamepick.db"
            ro = sqlite3.connect(f"{real.as_uri()}?mode=ro", uri=True)
            ids = [[uid, None] for (uid,) in ro.execute(
                "SELECT DISTINCT user_id FROM survey_answers ORDER BY user_id")]
            ro.close()
            rows += child("dist-one", copy_db(real, tmp, "real.db"), json.dumps(ids), "실제 DB")
            saved["dist_expanded" if "--expanded" in sys.argv else "dist"] = rows
    OUT.write_text(json.dumps(saved, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(rows, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()

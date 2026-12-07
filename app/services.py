"""
여러 라우터가 같이 쓰는 조회·가공 (게임 카드, 추천 수·순위, 실험 그룹별 취향).
추천 계산 자체는 app/reco/, 여기서는 DB 결과를 화면용 모양으로 맞춘다.
"""
import json
import math
import random
import re
import sqlite3
import threading

from app import config
from app.db import catalog_key
from app.reco import repository as repo
from app.reco.reco_config import (
    CHECKED_MIN_CANDIDATES, EXPLORE_POOL, EXPLORE_RATIO, FILL_SCORE_STEP, HOME_HIGH_MIN_COUNT, HOME_LOW_MATCH, HOME_MIN_MATCH, HOME_MIN_TAGS, HOME_TAG_SOURCES,
    HOME_UNCHECKED_MIN_INSTALLS, HOME_UNCHECKED_MIN_RATINGS,
)
from app.reco.recommender import (
    FEATURE_FIELDS, FEATURES_KEY, UserProfile, build_profile, game_features, label_of, match_percent, passes_filter, reasons,
    recommend, score, set_best_score,
)

GAME_DETAIL_COLUMNS = ("developer", "tier", "description", "thumbnail_url", "video_url", "android_url", "ios_url",
                       "release_date", "store_rating", "store_rating_count", "installs")


# ---------- 게임 ----------
# C19-a: 게임 목록·태그·games 행은 프로세스 안에 캐시. 키 = (DB 파일, catalog_meta.token, version)
# games·game_tags·tags가 바뀌면 트리거가 version을 올려 다음 요청에서 다시 읽음 (다른 프로세스가 바꿔도 같음).
# 캐시한 게임 dict·행은 여러 요청이 같이 쓰므로 읽기만 (바꾸면 안 됨). 사용자별 계산(취향 점수·배지)은 요청마다
CATALOG_CACHE_SIZE = 4                 # DB 여러 개(테스트 등)를 번갈아 써도 메모리가 늘지 않게
_catalog_cache: dict[tuple, "CatalogData"] = {}
_catalog_lock = threading.Lock()


class CatalogData:
    def __init__(self, conn: sqlite3.Connection):
        self.games = repo.load_games(conn)
        for g in self.games:   # 태그 목록을 한 번만 만들어 둠 (점수 계산이 게임마다 여러 번 쓰던 것)
            g[FEATURES_KEY] = tuple(game_features(g))
        self.by_id = {g["id"]: g for g in self.games}
        self.rows = {row["id"]: row for row in conn.execute("SELECT * FROM games")}
        self._text = None
        self._collab = None

    @property
    def text(self) -> dict[str, str]:
        """검색용 글 (C19-c): 전체 설명(search_text)·짧은 설명·개발사, 소문자. 화면엔 안 나감. 버전마다 한 번"""
        if self._text is None:
            self._text = {gid: " ".join(str(row[k] or "") for k in ("search_text", "description", "developer")
                                        if k in row.keys()).lower()
                          for gid, row in self.rows.items()}
        return self._text

    @property
    def collab(self) -> set[str]:
        """"콜라보" 배지 (C19-c·e): 설명에 콜라보·콜라보레이션·collaboration, 또는 원작 종류 + "원작". 제외 목록은 뺌"""
        if self._collab is None:
            from app.reco.reco_config import (
                COLLAB_EXCLUDE_IDS, COLLAB_KEYWORDS, COLLAB_SOURCE_PATTERN, COLLAB_SOURCE_WORD, COLLAB_WORDS_CASE,
            )
            source = re.compile(COLLAB_SOURCE_PATTERN)
            case = re.compile(r"(?<![A-Za-z])(" + "|".join(COLLAB_WORDS_CASE) + r")(?![A-Za-z])") if COLLAB_WORDS_CASE else None
            self._collab = set()
            for gid, row in self.rows.items():
                raw = " ".join(str(row[k] or "") for k in ("search_text", "description") if k in row.keys())
                if gid in COLLAB_EXCLUDE_IDS:
                    continue
                if (any(k in raw.lower() for k in COLLAB_KEYWORDS) or (case and case.search(raw))
                        or (COLLAB_SOURCE_WORD in raw and source.search(raw))):
                    self._collab.add(gid)
        return self._collab


def catalog_data(conn: sqlite3.Connection) -> CatalogData:
    key = catalog_key(conn)
    if key is None:
        return CatalogData(conn)
    with _catalog_lock:
        data = _catalog_cache.get(key)
        if data is not None:
            return data
    data = CatalogData(conn)   # 잠금 밖에서 읽음 (다른 요청을 막지 않게). 같이 읽어도 결과는 같음
    with _catalog_lock:
        for old in [k for k in _catalog_cache if k[:2] == key[:2] and k != key]:
            del _catalog_cache[old]           # 같은 DB의 예전 버전은 버림
        while len(_catalog_cache) >= CATALOG_CACHE_SIZE:
            del _catalog_cache[next(iter(_catalog_cache))]
        _catalog_cache[key] = data
    return data


def clear_catalog_cache() -> None:
    with _catalog_lock:
        _catalog_cache.clear()
    from app.reco import survey_map
    survey_map.clear_engine_cache()


class Catalog:
    """요청 하나 동안 쓰는 게임 목록 (태그 포함) + games 테이블의 나머지 컬럼. 목록은 캐시(catalog_data), 배지는 요청마다"""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        data = catalog_data(conn)
        self.data = data
        self.games, self.by_id, self.rows = data.games, data.by_id, data.rows

    def get(self, game_id: str) -> dict | None:
        return self.by_id.get(game_id)

    def checked(self, game: dict) -> bool:
        """태그를 믿을 수 있는 게임 (C12-a): 직접 넣은 게임(source='manual') 또는 사람이 검수한 자동 수집 게임"""
        row = self.rows[game["id"]]
        return row["source"] != "auto" or bool(row["tags_checked"])

    def checked_games(self) -> list[dict]:
        return [g for g in self.games if self.checked(g)]

    @property
    def badges(self):
        """자동 배지 (C12-e, app/rankings.py). 요청 하나에서 처음 쓸 때 한 번 계산"""
        if not hasattr(self, "_badges"):
            from app.rankings import BadgeBook
            self._badges = BadgeBook(self)
        return self._badges


def tag_names(game: dict) -> list[str]:
    """장르 다음으로 세부장르·시점·플레이·분위기·과금 순서의 태그 이름"""
    return [label_of(f) for f in game_features(game)]


def card(catalog: Catalog, game: dict, profile: UserProfile | None = None, **extra) -> dict:
    """게임 카드 (홈·검색·비슷한 게임 공통). 빈 값은 None 그대로 → 화면에서 대체 표시."""
    row = catalog.rows[game["id"]]
    data = {
        "id": game["id"],
        "name": game["name"],
        "genre": game["genre"],
        # 화면 태그 칩: 검수된 게임만 태그, 미검수 자동 수집 게임은 장르 하나만 (C12-a)
        "tags": tag_names(game)[1:] if catalog.checked(game) else [game["genre"]],
        "tier": row["tier"],
        "indie": game["indie"],
        "thumbnail_url": row["thumbnail_url"],
        "match": match_percent(game, profile) if profile is not None else None,
        "badges": catalog.badges.of(game["id"]),  # 신작·인기·급상승·인디 (C12-e)
    }
    data.update(extra)
    return data


SENTENCE_END = re.compile(r"(?<=[.!?。！？])\s+")
SUMMARY_MAX = 120


def first_sentence(text: str | None) -> str | None:
    """게임 설명의 첫 줄·첫 문장 (랭킹 한 줄 설명, C11-c). 화면에서 한 줄 넘치면 말줄임"""
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    if not lines:
        return None
    return SENTENCE_END.split(" ".join(lines[0].split()), maxsplit=1)[0][:SUMMARY_MAX]


# ---------- 추천 수·순위 ----------
def like_counts(conn: sqlite3.Connection) -> dict[str, int]:
    rows = conn.execute("SELECT game_id, COUNT(*) AS n FROM reactions WHERE type = 'like' GROUP BY game_id")
    return {row["game_id"]: row["n"] for row in rows}


def like_count(conn: sqlite3.Connection, game_id: str) -> int:
    return conn.execute("SELECT COUNT(*) FROM reactions WHERE type = 'like' AND game_id = ?", (game_id,)).fetchone()[0]


def ranking(conn: sqlite3.Connection, catalog: Catalog) -> list[dict]:
    """따봉 수 순위 (따봉 1개 이상인 게임만). 같은 수면 같은 순위 (1, 2, 2, 4 ...)."""
    order = {g["id"]: i for i, g in enumerate(catalog.games)}
    counts = sorted(((gid, n) for gid, n in like_counts(conn).items() if gid in order),
                    key=lambda x: (-x[1], order[x[0]]))
    result, rank = [], 0
    for i, (gid, n) in enumerate(counts):
        if i == 0 or n != counts[i - 1][1]:
            rank = i + 1
        result.append({"game_id": gid, "like_count": n, "rank": rank})
    return result


def rank_of(conn: sqlite3.Connection, catalog: Catalog, game_id: str) -> int | None:
    for item in ranking(conn, catalog):
        if item["game_id"] == game_id:
            return item["rank"]
    return None


# ---------- 비선호 연관 태그 (C11-e) ----------
_related_cache: dict = {"key": None, "table": {}}


def dislike_related() -> dict[str, list[str]]:
    """data/dislike_related.json ('종류:태그' → 같이 뺄 태그 목록). 파일이 바뀌면 다시 읽음, 없으면 빈 표"""
    path = config.DISLIKE_RELATED_PATH
    try:
        key = (str(path), path.stat().st_mtime_ns)
    except FileNotFoundError:
        return {}
    if _related_cache["key"] != key:
        data = json.loads(path.read_text(encoding="utf-8"))
        _related_cache.update(key=key, table={k: list(v) for k, v in data.items() if not k.startswith("_")})
    return _related_cache["table"]


def expand_dislikes(features: set[str]) -> set[str]:
    """비선호 태그 + 연관 태그 (한 단계만, 연관 태그의 연관은 안 따라감)"""
    table = dislike_related()
    return set(features) | {r for f in features for r in table.get(f, [])}


# ---------- 실험 그룹별 취향 ----------
def profile_for(conn: sqlite3.Connection, user: sqlite3.Row, catalog: Catalog) -> UserProfile:
    """
    feedback: 현재 태그 점수 (설문 + 반응)
    survey / random: 설문 시작 점수만 (반응은 점수에 안 씀)
    이미 반응한 게임·좋아하는 게임을 다시 추천하지 않는 것(seen)과 비선호 제외는 세 그룹 모두 같다.
    비선호 제외는 연관 태그까지 넓힘 (C11-e, data/dislike_related.json) — 저장된 답은 그대로라 기존 사용자도 바로 적용
    """
    current = repo.load_profile(conn, user["id"])
    if user["exp_group"] == "feedback":
        profile = current
    else:
        profile = build_profile(repo.load_survey(conn, user["id"]), catalog.by_id)
        profile.seen = current.seen
    profile.excluded = expand_dislikes(profile.excluded)
    set_best_score(profile, catalog.games)  # 취향 %의 '1등 대비' 기준 (요청마다 한 번, C7-e)
    return profile


MIN_MATCH_FLOOR = 3  # min_match를 넘는 게임이 이보다 적으면 기준 없이 취향 높은 순 (C7-d)


def recommendation_pool(catalog: Catalog, profile: UserProfile) -> list[dict]:
    """
    맞춤 추천에 쓸 게임 목록 (C12-a·C12-i). 태그 검수된 게임이 기본.
    검수된 게임 중 후보(passes_filter: 비선호·연관 태그·이미 본 게임·장르 필터)가 CHECKED_MIN_CANDIDATES개 미만이면
    미검수 게임 중 같은 거르기를 통과한 것을 그 수까지 채움. 순서 = 점수대 → 태그 수 → 인기 랭킹 (C12-i)
    """
    checked = catalog.checked_games()
    have = sum(1 for g in checked if passes_filter(g, profile))
    need = CHECKED_MIN_CANDIDATES - have
    if need <= 0:
        return checked
    return checked + unchecked_fill(catalog, profile)[:need]


def unchecked_fill(catalog: Catalog, profile: UserProfile) -> list[dict]:
    """미검수 게임 중 후보 거르기를 통과한 것, 채우는 순서대로: 점수대(FILL_SCORE_STEP 단위) → 태그 수 → 인기 랭킹 (C12-i)"""
    from app.rankings import popular
    position = {g["id"]: rank for rank, g in popular(catalog)}
    extra = [g for g in catalog.games if not catalog.checked(g) and passes_filter(g, profile)]
    extra.sort(key=lambda g: (-math.floor(score(g, profile) / FILL_SCORE_STEP), -len(game_features(g)),
                              position.get(g["id"], 10_000)))
    return extra


def match_feed(conn: sqlite3.Connection, user: sqlite3.Row, catalog: Catalog, k: int,
               min_match: int = 0) -> tuple[list[dict], bool]:
    """
    (카드 목록, fallback). min_match > 0이면 취향 min_match% 이상 + 태그 HOME_MIN_TAGS개 이상만 남긴다
    (탐색 슬롯은 기준에서 뺌). 기준을 넘는 게임이 MIN_MATCH_FLOOR개 미만이면 기준 없이 원래 결과를 주고 fallback=True.
    """
    profile = profile_for(conn, user, catalog)

    def passes_home(game: dict) -> bool:  # 홈 슬라이드 기준 통과 칸 (C8-a: 태그 3개 이하 게임은 넣지 않음)
        return len(game_features(game)) >= HOME_MIN_TAGS and match_percent(game, profile) >= min_match

    # C12-a: 태그 검수된 게임만 (랭킹·신작·검색·상세엔 미검수도 그대로). C12-i: 후보가 모자라면 미검수로 채움
    games = recommendation_pool(catalog, profile)
    pooled = {g["id"] for g in games}

    def home_fill(have: set[str], n: int) -> list[dict]:
        """홈 기준(취향 %·태그 수)을 넘는 게임이 모자랄 때 채울 미검수 게임 n개 (C12-i, 순서는 unchecked_fill)"""
        if n <= 0:
            return []
        return [g for g in unchecked_fill(catalog, profile) if g["id"] not in have and passes_home(g)][:n]

    if user["exp_group"] == "random":
        # 후보 거르기(장르·비선호·이미 본 게임)만 하고 순서는 무작위. 탐색 슬롯 없음
        candidates = [g for g in games if passes_filter(g, profile)]
        fallback = False
        if min_match > 0:
            passed = [g for g in candidates if passes_home(g)]
            passed += home_fill(pooled, k - len(passed))  # C12-i: 기준 넘는 검수 게임이 k개보다 적으면 미검수로
            fallback = len(passed) < MIN_MATCH_FLOOR
            if not fallback:
                candidates = passed
        picked = random.sample(candidates, min(k, len(candidates)))
        return [card(catalog, g, profile, slot="추천", reasons=reasons(g, profile)) for g in picked], fallback

    def cards(items: list[dict]) -> list[dict]:
        return [card(catalog, r["game"], profile, slot=r["slot"], reasons=r["reasons"]) for r in items]

    def checked_first(items: list[dict]) -> list[dict]:
        """추천 칸은 검수된 게임 먼저, 채운 미검수 게임은 뒤로 (각각 점수 순 유지, C12-i). 탐색 칸은 그대로 뒤"""
        main = [r for r in items if r["slot"] == "추천"]
        main.sort(key=lambda r: not catalog.checked(r["game"]))
        return main + [r for r in items if r["slot"] != "추천"]

    if min_match <= 0:
        return cards(checked_first(recommend(games, profile, k=k))), False

    # 후보 전체를 점수 순으로 받아 기준 이상만 남기고, 탐색 슬롯(20%)은 남은 후보에서 엔진 규칙대로 다시 고른다
    ranked = recommend(games, profile, k=len(games), explore_ratio=0)
    n_explore = round(k * EXPLORE_RATIO)
    main = [r for r in ranked if passes_home(r["game"])][:k - n_explore]  # 순서는 score 그대로
    # C12-i: 기준을 넘는 검수 게임이 칸보다 적으면 기준을 넘는 미검수 게임으로 채움 (검수 게임 먼저, 그다음 채운 것)
    main += [{"game": g, "slot": "추천", "reasons": reasons(g, profile), "score": score(g, profile)}
             for g in home_fill(pooled, k - n_explore - len(main))]
    if len(main) < MIN_MATCH_FLOOR:
        return cards(checked_first(recommend(games, profile, k=k))), True
    chosen = {r["game"]["id"] for r in main}
    rest = [g for g in games if g["id"] not in chosen]
    explore = recommend(rest, profile, k=n_explore, explore_ratio=1.0) if n_explore else []
    return cards(checked_first(main) + explore), False


# ---------- 홈 "설문 맞춤 추천" · "새로 발견하기" (C17) ----------
def home_trusted(row) -> bool:
    """홈 맞춤 칸에 넣을 만큼 태그를 믿을 수 있는 게임 (C17): 태그 검수(human·ai), 또는 미검수라도 많이 알려진 게임
    (설치 수 HOME_UNCHECKED_MIN_INSTALLS 이상 또는 별점 수 HOME_UNCHECKED_MIN_RATINGS 이상). 태그 수 조건은 home_eligible에서.
    C19-e에서 "store 출처 + 태그 5개" 조건을 더했다가 0장 사용자만 늘고 품질은 그대로여서 되돌림"""
    return (row["tag_source"] in HOME_TAG_SOURCES
            or (row["installs"] or 0) >= HOME_UNCHECKED_MIN_INSTALLS
            or (row["store_rating_count"] or 0) >= HOME_UNCHECKED_MIN_RATINGS)


def home_eligible(catalog: Catalog, game: dict, profile: UserProfile, threshold: int = HOME_LOW_MATCH) -> bool:
    """홈 맞춤 칸에 들어갈 수 있는 게임: 믿을 만한 태그(home_trusted) + 태그 HOME_MIN_TAGS개 이상 + 후보 거르기 통과
    + 취향 threshold% 이상. 태그가 적은 무명 미검수 게임은 하나만 맞아도 %가 부풀어서 뺌 (C17-2)"""
    return (home_trusted(catalog.rows[game["id"]])
            and len(game_features(game)) >= HOME_MIN_TAGS
            and passes_filter(game, profile)
            and match_percent(game, profile) >= threshold)


def home_threshold(catalog: Catalog, profile: UserProfile) -> tuple[int, list[dict]]:
    """(이번에 쓸 기준 %, 그 기준을 넘는 게임). 높은 기준(HOME_MIN_MATCH)을 넘는 게임이 HOME_HIGH_MIN_COUNT개 이상이면
    높은 기준, 아니면 낮은 기준(HOME_LOW_MATCH). 낮은 기준 미만은 어느 쪽이든 안 들어감 (C17)"""
    low = [(g, match_percent(g, profile)) for g in catalog.games if home_eligible(catalog, g, profile, HOME_LOW_MATCH)]
    high = [g for g, percent in low if percent >= HOME_MIN_MATCH]
    if len(high) >= HOME_HIGH_MIN_COUNT:
        return HOME_MIN_MATCH, high
    return HOME_LOW_MATCH, [g for g, _ in low]


def home_match(conn: sqlite3.Connection, user: sqlite3.Row, catalog: Catalog,
               k: int, profile: UserProfile | None = None) -> tuple[list[dict], int, int]:
    """(카드, 기준을 넘는 게임 수, 쓴 기준 %). 80/60 기준(home_threshold) — 탐색·대체 동작·미검수 채우기 없음,
    모자라면 모자란 대로 (C17). 순서: 엔진 점수 순 (random 그룹은 지금처럼 무작위)"""
    profile = profile or profile_for(conn, user, catalog)
    threshold, passed = home_threshold(catalog, profile)
    if user["exp_group"] == "random":
        picked = random.sample(passed, min(k, len(passed)))
    else:
        picked = sorted(passed, key=lambda g: -score(g, profile))[:k]
    cards = [card(catalog, g, profile, slot="추천", reasons=reasons(g, profile)) for g in picked]
    return cards, len(passed), threshold


def discover_feed(conn: sqlite3.Connection, user: sqlite3.Row, catalog: Catalog, k: int,
                  skip: set[str] = frozenset(), profile: UserProfile | None = None) -> list[dict]:
    """"새로 발견하기" (C17-4, 전 탐색 칸): 인디·신작 게임 중 후보 거르기(이미 본 게임·장르·비선호와 연관 태그) 통과,
    점수가 양수인 것의 상위 EXPLORE_POOL개 안에서 무작위 k개. 홈 맞춤 칸에 나온 게임(skip)은 뺌. 취향 %는 안 보냄"""
    profile = profile or profile_for(conn, user, catalog)

    def fresh(game: dict) -> bool:
        return bool(game["indie"]) or bool({"신작", "인디"} & set(catalog.badges.of(game["id"])))

    pool = [g for g in catalog.games if g["id"] not in skip and fresh(g) and passes_filter(g, profile)]
    ranked = [g for g in sorted(pool, key=lambda g: -score(g, profile)) if score(g, profile) > 0][:EXPLORE_POOL]
    picked = [ranked[i] for i in sorted(random.sample(range(len(ranked)), min(k, len(ranked))))]
    return [card(catalog, g, None, slot="탐색", reasons=reasons(g, profile)) for g in picked]


# ---------- 취향 요약 ----------
def taste(conn: sqlite3.Connection, user_id: str) -> dict:
    """태그 종류 6개 축 = 점수가 있는 태그의 평균 (마이페이지 레이더 차트), 상·하위 태그"""
    rows = conn.execute(
        "SELECT t.category, t.name, s.score FROM user_tag_scores s JOIN tags t ON t.id = s.tag_id "
        "WHERE s.user_id = ? ORDER BY s.score DESC, t.id",
        (user_id,),
    ).fetchall()
    axes = []
    for category in FEATURE_FIELDS:
        scores = [row["score"] for row in rows if row["category"] == category]
        axes.append({"category": category, "average": round(sum(scores) / len(scores), 2) if scores else 0.0,
                     "count": len(scores)})
    tags = [{"category": row["category"], "name": row["name"], "score": row["score"]} for row in rows]
    return {
        "axes": axes,
        "top": [t for t in tags if t["score"] > 0][:5],
        "bottom": [t for t in reversed(tags) if t["score"] < 0][:5],
    }

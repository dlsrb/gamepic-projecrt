"""홈: 맞춤·신작·인기 카드, 추천 순위 (4.10)."""
import re
import sqlite3
from datetime import date, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query

from app import rankings
from app.db import get_db
from app.reco import reco_config
from app.deps import get_user
from app.services import (
    Catalog, card, discover_feed, first_sentence, home_match, match_feed, profile_for, ranking, tag_names,
)

router = APIRouter(prefix="/api", tags=["홈"])

FEED_DEFAULT, FEED_MAX = 10, 30
NEW_DAYS = 90  # 신작 = 출시 90일 이내
RANKING_SIZE = 10


@router.get("/feed")
def feed(section: Literal["match", "home", "new", "popular"] = "match",
         limit: int = Query(FEED_DEFAULT, ge=1, le=FEED_MAX),
         min_match: int = Query(0, ge=0, le=100),
         offset: int = Query(0, ge=0, le=10_000),
         user=Depends(get_user), conn: sqlite3.Connection = Depends(get_db)):
    """
    match: 추천 엔진 결과 (탐색 20% 포함, 실험 그룹에 따라 계산 방식이 다름)
           min_match: 취향 % 이 값 이상 + 태그 4개 이상만 (탐색 슬롯 제외). 기준 통과가 3개 미만이면 기준 없이 주고 fallback=true
    popular: 스토어 인기 순위 (Google Play·App Store 무료 인기 게임 차트 중 더 높은 순위, 차트 밖 게임 제외) (C7-a2)
    new: 출시 NEW_DAYS일 이내 (출시 예정·출시일 없는 게임 제외) (C7-a2).
         순서 (C8-a): 이름에 한글이 있거나 별점 수 1개 이상인 게임 먼저 → 나머지, 각 묶음 안에서 최신순
    offset: new·popular에서 앞의 몇 개를 건너뛸지 ("더 보기", C8-b). match에는 쓰지 않음. 응답 has_more
    추천 순위(따봉 수)는 /api/ranking 그대로
    home (C17, 홈 화면이 씀): 믿을 만한 태그(검수 또는 설치 1만·별점 100 이상) + 태그 4개 이상 + 취향 기준 이상만,
          모자라면 모자란 대로 (최대 9장). 기준 = 80% 넘는 게임이 3개 이상이면 80, 아니면 60 (reco_config). 60 미만은 없음.
          min_match = 쓴 기준, count = 기준을 넘는 게임 수. discover = "새로 발견하기" 인디·신작 (취향 % 없음, 비선호 제외)
          match는 그대로 둠 (시뮬레이션·예전 화면 호환)
    """
    catalog = Catalog(conn)
    if section == "home":
        profile = profile_for(conn, user, catalog)   # 두 칸이 같은 프로필 (C19-a: 한 번만 계산)
        games, count, threshold = home_match(conn, user, catalog, min(limit, reco_config.HOME_MATCH_LIMIT), profile)
        discover = discover_feed(conn, user, catalog, reco_config.DISCOVER_LIMIT, skip={g["id"] for g in games},
                                 profile=profile)
        return {"section": section, "games": games, "count": count, "min_match": threshold,
                "high_match": reco_config.HOME_MIN_MATCH,
                "discover": discover}
    if section == "match":
        games, fallback = match_feed(conn, user, catalog, limit, min_match)
        return {"section": section, "games": games, "fallback": fallback}

    profile = profile_for(conn, user, catalog)
    if section == "popular":
        ranked = []
        for g in catalog.games:
            row = catalog.rows[g["id"]]
            ranks = [r for r in (row["chart_rank_android"], row["chart_rank_ios"]) if r]
            if ranks:
                ranked.append((min(ranks), g))
        ranked.sort(key=lambda x: x[0])
        page = ranked[offset:offset + limit]
        items = [card(catalog, g, profile, chart_rank=rank) for rank, g in page]
        total = len(ranked)
    else:
        today = date.today()
        since = (today - timedelta(days=NEW_DAYS)).isoformat()
        dated = [g for g in catalog.games
                 if since <= (catalog.rows[g["id"]]["release_date"] or "") <= today.isoformat()]
        dated.sort(key=lambda g: catalog.rows[g["id"]]["release_date"], reverse=True)
        dated.sort(key=lambda g: not _familiar(g, catalog.rows[g["id"]]))  # 안정 정렬 → 묶음 안 최신순 유지
        items = [card(catalog, g, profile, release_date=catalog.rows[g["id"]]["release_date"])
                 for g in dated[offset:offset + limit]]
        total = len(dated)
    return {"section": section, "games": items, "has_more": offset + limit < total}


KEYWORD_CATEGORIES = ("subgenre", "play", "mood", "view", "bm")  # 신작 필터의 키워드 칸 (장르는 따로)


@router.get("/new-games")
def new_games(user=Depends(get_user), conn: sqlite3.Connection = Depends(get_db)):
    """
    신작 페이지 (C11-d): 출시된 게임 전부를 한 번에 (출시 예정 = 오늘 이후 출시일은 뺌, 날짜 없는 게임은 넣음).
    years = [올해, 작년]. 화면은 기본 올해작만, "전체 보기"(?all=1)에서 연도별 + 출시일 없음 (C11-h).
    순서: 최신순 (날짜 없는 게임은 맨 뒤), 같은 연도 안에서는 /api/feed?section=new처럼 한글 이름·별점 있는 게임 먼저.
    필터는 화면에서 거름 (게임이 수백 개 이하라 한 번에 받는 편이 단순·빠름). filters = 실제로 붙어 있는 태그만
    """
    catalog = Catalog(conn)
    profile = profile_for(conn, user, catalog)
    today = date.today()
    released = [g for g in catalog.games if (catalog.rows[g["id"]]["release_date"] or "") <= today.isoformat()]
    released.sort(key=lambda g: catalog.rows[g["id"]]["release_date"] or "", reverse=True)
    released.sort(key=lambda g: ((catalog.rows[g["id"]]["release_date"] or "")[:4],
                                 _familiar(g, catalog.rows[g["id"]])), reverse=True)  # 연도 안에서 익숙한 게임 먼저
    used = {g["genre"] for g in released} | {t for g in released for c in KEYWORD_CATEGORIES for t in g[c]}
    tags = conn.execute("SELECT category, name FROM tags ORDER BY id").fetchall()
    return {
        "years": [today.year, today.year - 1],
        "games": [card(catalog, g, profile, release_date=catalog.rows[g["id"]]["release_date"],
                       keywords=tag_names(g)[1:]) for g in released],  # keywords = 필터용 전체 태그 (C12-a)
        "filters": {
            "genre": [t["name"] for t in tags if t["category"] == "genre" and t["name"] in used],
            "keyword": {c: [t["name"] for t in tags if t["category"] == c and t["name"] in used] for c in KEYWORD_CATEGORIES},
        },
    }


HANGUL = re.compile(r"[가-힣]")


def _familiar(game: dict, row) -> bool:
    """신작 탭 앞쪽 묶음: 이름에 한글이 있거나 별점 수가 1개 이상 (C8-a, 별점 0개 해외 소형 앱은 뒤로)"""
    return bool(HANGUL.search(game["name"])) or (row["store_rating_count"] or 0) >= 1


@router.get("/ranking")
def get_ranking(user=Depends(get_user), conn: sqlite3.Connection = Depends(get_db)):
    """추천(따봉) 수 1~10위. summary = 게임 설명 첫 문장 (없으면 null → 화면은 장르·태그로 대신, C11-c)"""
    catalog = Catalog(conn)
    profile = profile_for(conn, user, catalog)
    return {"ranking": [card(catalog, catalog.get(item["game_id"]), profile,
                             rank=item["rank"], like_count=item["like_count"],
                             summary=first_sentence(catalog.rows[item["game_id"]]["description"]))
                        for item in ranking(conn, catalog)[:RANKING_SIZE]]}


# ---------- 인기 랭킹 탭 · 이달의 게임 (C12-c·d) ----------
@router.get("/popular")
def popular_ranking(tab: str = Query(rankings.ALL, max_length=20),
                    limit: int = Query(reco_config.RANKING_SIZE, ge=1, le=reco_config.RANKING_SIZE),
                    fill: bool = Query(True),
                    user=Depends(get_user), conn: sqlite3.Connection = Depends(get_db)):
    """
    인기 랭킹 (스토어 무료 차트). tab: all(두 스토어 중 높은 순위) | play | ios | 장르 탭(reco_config.RANKING_GENRE_TABS).
    줄마다 rank(탭 안 순위)·summary·chart_rank_android/ios·badges. surge_collecting = 급상승 기록 쌓는 중.
    차트 순위 게임이 RANKING_MIN_ROWS(20)개보다 적은 탭은 차트 밖 게임을 이어서 채움 → rank null, charted false (C12-k).
    fill=false면 차트 순위 게임만 (홈 인기 랭킹 5개)
    """
    keys = [t["key"] for t in rankings.tabs()]
    if tab not in keys:
        raise HTTPException(422, f"tab은 {', '.join(keys)} 중 하나입니다.")
    catalog = Catalog(conn)
    profile = profile_for(conn, user, catalog)
    games = []
    # 비선호로 거르지 않음 (랭킹은 스토어 순위 그대로, C12-k에서 테스트로 고정)
    for rank, game in rankings.popular(catalog, tab, fill=fill)[:limit]:
        row = catalog.rows[game["id"]]
        games.append(card(catalog, game, profile, rank=rank, charted=rank is not None,
                          summary=first_sentence(row["description"]),
                          chart_rank_android=row["chart_rank_android"], chart_rank_ios=row["chart_rank_ios"]))
    return {"tabs": rankings.tabs(), "tab": tab, "games": games, "surge_collecting": catalog.badges.collecting,
            "surge_notice": rankings.surge_notice(catalog.badges)}  # C15-a: 급상승 기록 부족 안내 (충분하면 null)


@router.get("/monthly")
def monthly_games(user=Depends(get_user), conn: sqlite3.Connection = Depends(get_db)):
    """이달의 게임 (홈): 이번 달 인기 + 급상승 위주, 취향 %는 약하게. 비선호(연관 태그 포함) 게임 제외. 설문 전에도 줌"""
    catalog = Catalog(conn)
    profile = profile_for(conn, user, catalog)
    picked = rankings.monthly(catalog, profile)
    return {"month": date.today().month,
            "games": [card(catalog, p["game"], profile, month_rank=p["month_rank"]) for p in picked]}

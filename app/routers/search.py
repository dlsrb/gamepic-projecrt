"""검색 페이지: 검색, 자동완성, 추천 검색어, 태그 목록 (4.10, 4.11 C7-c)."""
import json
import re
import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Query

from app import rankings
from app.config import BASE_DIR
from app.db import get_db
from app.deps import get_user
from app.reco.recommender import FEATURE_FIELDS, game_features, label_of, match_percent
from app.security import rate_limit
from app.services import Catalog, card, profile_for, tag_names

router = APIRouter(prefix="/api", tags=["검색"])

QUERY_MAX = 60                     # 검색어 전체 (띄어쓰기로 여러 단어)
WORD_MAX, WORDS_MAX = 30, 10       # 단어 하나 길이, 단어 수
TAGS_PARAM_MAX, TAGS_MAX = 330, 10
RESULT_MAX = 30
SUGGEST_MAX = 8
POPULAR_DAYS, POPULAR_MAX = 7, 10
SYNONYMS_PATH = BASE_DIR / "data" / "search_synonyms.json"
ALIASES_PATH = BASE_DIR / "data" / "search_aliases.json"   # C19-c: IP·캐릭터·원작 이름 → 게임
ALIAS_MIN = 2                                               # 별칭 안에 들어 있다고 볼 검색어 최소 글자 수
# 어떤 길로 찾았나 → 순서 (C19-c): 이름 > 별칭 > 태그(동의어·배지 포함) > 설명·개발사
VIA_ALIAS, VIA_TAG, VIA_TEXT = 3, 4, 5


def _parse_tags(tags: str) -> list[str]:
    names = [t.strip() for t in tags.split(",") if t.strip()]
    if len(names) > TAGS_MAX or any(len(t) > WORD_MAX for t in names):
        raise HTTPException(422, f"키워드는 {TAGS_MAX}개, 각 {WORD_MAX}자까지입니다.")
    return names


def _normalize(text: str) -> str:
    """비교용: 소문자, 띄어쓰기·기호 제거 ("쿠키런: 킹덤" → "쿠키런킹덤")"""
    return re.sub(r"[\W_]+", "", text).lower()


def _synonyms() -> dict:
    return json.loads(SYNONYMS_PATH.read_text(encoding="utf-8"))["words"]


def _aliases() -> dict[str, list[str]]:
    """{정규화한 별칭: [게임 id]} (C19-c). 파일이 없으면 빈 사전"""
    if not ALIASES_PATH.exists():
        return {}
    raw = json.loads(ALIASES_PATH.read_text(encoding="utf-8")).get("aliases", {})
    return {_normalize(k): v for k, v in raw.items() if _normalize(k)}


def alias_ids(word: str, aliases: dict[str, list[str]] | None = None) -> set[str]:
    """검색어가 별칭과 같거나 별칭 안에 들어 있으면(ALIAS_MIN글자 이상) 그 게임들"""
    needle = _normalize(word)
    if len(needle) < ALIAS_MIN:
        return set()
    aliases = _aliases() if aliases is None else aliases
    return {gid for alias, ids in aliases.items() if needle == alias or needle in alias for gid in ids}


def interpret(words: list[str], all_tags: set[str]) -> list[dict]:
    """
    단어마다 해석 (C7-c): ① 태그 이름과 같으면 태그 ② 동의어 사전 ③ 아니면 이름·태그 부분 일치.
    반환: [{word, kind: tag|synonym|badge|text, label, include, exclude}]
    """
    synonyms = _synonyms()
    by_lower = {t.lower(): t for t in all_tags}
    terms = []
    for word in words:
        lower = word.lower()
        if lower in by_lower:
            terms.append({"word": word, "kind": "tag", "label": by_lower[lower],
                          "include": [by_lower[lower]], "exclude": []})
        elif word in synonyms and synonyms[word].get("badge"):  # 자동 배지 (C12-e): "신작"·"인디"·"인기"·"급상승"
            entry = synonyms[word]
            terms.append({"word": word, "kind": "badge", "label": entry.get("label", word),
                          "include": [entry["badge"]], "exclude": []})
        elif word in synonyms and synonyms[word].get("desc"):   # C19-c: 원작 종류 등 → 전체 설명 (include 태그가 있으면 OR)
            entry = synonyms[word]
            terms.append({"word": word, "kind": "desc", "label": entry.get("label", word),
                          "include": entry.get("include", []), "exclude": [], "desc": entry["desc"],
                          "desc_exclude": entry.get("desc_exclude", [])})
        elif word in synonyms:
            entry = synonyms[word]
            terms.append({"word": word, "kind": "synonym", "label": entry.get("label", word),
                          "include": entry.get("include", []), "exclude": entry.get("exclude", [])})
        else:
            terms.append({"word": word, "kind": "text", "label": word, "include": [], "exclude": []})
    return terms


def _via(game: dict, term: dict, badges=None, text: str = "", aliases: dict | None = None) -> int | None:
    """단어 하나가 이 게임에 맞는 길 (C19-c): 이름 0~2 · 별칭 VIA_ALIAS · 태그 VIA_TAG · 설명 VIA_TEXT, 안 맞으면 None.
    text = 검색용 글(소문자, Catalog.data.text), aliases = {별칭: [id]}"""
    kind = term["kind"]
    if kind == "badge":
        return VIA_TAG if badges and badges.has(game["id"], term["include"][0]) else None
    if kind == "tag":
        return VIA_TAG if set(term["include"]) <= set(tag_names(game)) else None
    features = set(game_features(game))
    if kind == "synonym":
        return VIA_TAG if set(term["include"]) <= features and not set(term["exclude"]) & features else None
    if kind == "desc":
        if term["include"] and set(term["include"]) <= features:
            return VIA_TAG
        for word in term.get("desc_exclude", []):   # C19-e: 소설가 ≠ 소설, 만화풍 ≠ 만화
            text = text.replace(word.lower(), " ")
        return VIA_TEXT if any(d.lower() in text for d in term["desc"]) else None
    needle = _normalize(term["word"])
    if not needle:
        return None
    if needle in _normalize(game["name"]):
        return NAME_PART
    if game["id"] in (term.get("alias_ids") if "alias_ids" in term else alias_ids(term["word"], aliases)):
        return VIA_ALIAS
    if any(needle in _normalize(n) for n in tag_names(game)):
        return VIA_TAG
    return VIA_TEXT if needle in _normalize(text) or term["word"].lower() in text else None


def _matches(game: dict, terms: list[dict], badges=None, text: str = "") -> bool:
    """모든 단어를 만족해야 (AND). badges = BadgeBook (자동 배지 단어가 있을 때), text = 검색용 글 (C19-c)"""
    return all(_via(game, term, badges, text) is not None for term in terms)


NAME_EXACT, NAME_PREFIX, NAME_PART, NAME_NONE = 0, 1, 2, 3


def _name_rank(name: str, whole: str, needles: list[str]) -> int | None:
    """검색어와 게임 이름(둘 다 _normalize)의 관계: 정확히 0 · 앞부분 1 · 부분 2 · 이름과 무관 None (C12-k)"""
    if whole and name == whole:
        return NAME_EXACT
    words = [w for w in [whole, *needles] if w]
    if any(name.startswith(w) for w in words):
        return NAME_PREFIX
    if any(w in name for w in words):
        return NAME_PART
    return None


def search_catalog(catalog: Catalog, profile, words: list[str],
                   selected: list[str]) -> tuple[list[dict], list[dict], dict]:
    """
    검색 해석·거르기·정렬 (/api/search와 MCP search_games가 같이 씀, C13에서 라우터에서 떼어 냄).
    반환 (terms, [{game, exact, disliked, match, matched, missed}], info) 정렬된 순서.
      disliked = 비선호인데 이름 일치로 남은 게임 / matched·missed = 맞은·안 맞은 검색 단어 (C15-b)
      info = {"partial": 일부만 맞는 게임인지, "notice": 안내 문구 또는 None}
    C15-a: 급상승 기록이 모자라면(7일 미만) "급상승"은 "인기"로 바꿔 찾고 안내 문구를 붙임
    C15-b: 모두 맞는 게임(AND)이 0개이고 단어가 2개 이상이면 → 하나 이상 맞는 게임을 맞은 단어 수 → 취향 % 순으로 (partial)
    비선호 제외는 두 경우 모두 같음: 태그·동의어·배지로 찾은 결과에서만 빼고, 이름 일부가 맞은 게임은 남김 (C12-k)
    """
    all_tags = {t for g in catalog.games for t in tag_names(g)}
    terms = interpret(words, all_tags) + interpret(selected, all_tags)
    book = catalog.badges
    info = {"partial": False, "notice": None}
    if book.collecting and any(t["kind"] == "badge" and t["include"] == ["급상승"] for t in terms):
        for t in terms:
            if t["kind"] == "badge" and t["include"] == ["급상승"]:
                t.update(include=["인기"], label="인기 (급상승 대신)")
        info["notice"] = rankings.surge_notice(book, substitute=True)
    exact = _normalize(" ".join(words))
    aliases = _aliases()
    for t in terms:
        if t["kind"] == "text":
            t["alias_ids"] = alias_ids(t["word"], aliases)
    texts = catalog.data.text if hasattr(catalog, "data") else {}
    searched = {n for t in terms if t["kind"] == "tag" for n in t["include"]}
    searched |= {label_of(f) for t in terms if t["kind"] == "synonym" for f in t["include"]}
    excluded = {f for f in profile.excluded if label_of(f) not in searched}
    needles = [n for n in (_normalize(t["word"]) for t in terms if t["kind"] == "text") if n]

    def collect(require_all: bool) -> list[dict]:
        hits = []
        for game in catalog.games:
            text = texts.get(game["id"], "")
            vias = {id(t): _via(game, t, book, text) for t in terms}
            matched = [t for t in terms if vias[id(t)] is not None]
            if not matched or (require_all and len(matched) < len(terms)):
                continue
            name_rank = _name_rank(_normalize(game["name"]), exact, needles)
            by_alias = any(vias[id(t)] == VIA_ALIAS for t in matched)
            disliked = bool(set(game_features(game)) & profile.excluded)
            if name_rank is None and not by_alias and set(game_features(game)) & excluded:
                continue  # 태그·동의어·배지·설명으로만 찾은 비선호 게임은 뺌 (이름·별칭으로 찾은 건 남김, C12-k·C19-c)
            worst = max(vias[id(t)] for t in matched)    # 가장 약하게 맞은 단어 기준 (설명만 맞은 게임은 뒤로)
            hits.append({"game": game, "rank": name_rank if name_rank is not None else max(worst, VIA_ALIAS),
                         "exact": name_rank == NAME_EXACT,
                         "disliked": disliked and (name_rank is not None or by_alias),
                         "match": match_percent(game, profile),
                         "matched": [t["word"] for t in matched],
                         "missed": [t["word"] for t in terms if t not in matched]})
        return hits

    hits = collect(require_all=True)
    if hits or len(terms) < 2:
        hits.sort(key=lambda h: (h["rank"], -h["match"]))
    else:
        hits = collect(require_all=False)
        hits.sort(key=lambda h: (-len(h["matched"]), -h["match"], h["rank"]))
        info["partial"] = bool(hits)
    return terms, hits, info


@router.get("/search", dependencies=[Depends(rate_limit("search"))])
def search(q: str = Query("", max_length=QUERY_MAX), tags: str = Query("", max_length=TAGS_PARAM_MAX),
           user=Depends(get_user), conn: sqlite3.Connection = Depends(get_db)):
    """
    q: 띄어쓰기로 나눈 단어마다 태그 / 동의어(data/search_synonyms.json) / 이름·태그 부분 일치로 해석, 모두 만족(AND)
       예: "무료 2D" = 유료구매가 아니면서 2D인 게임
    tags: 쉼표로 구분한 태그 이름 (모두 가진 게임만, 예전 방식도 그대로 받음)
    순서: 이름 정확히 일치 → 이름 앞부분 일치 → 이름 부분 일치 → 나머지, 각 묶음 안에서는 취향 부합도 높은 순 (C12-k).
    모두 맞는 게임이 0개면(단어 2개 이상) 일부만 맞는 게임 → partial=true, 카드마다 matched_words (C15-b).
    급상승 기록이 모자라면 "급상승"을 "인기"로 찾고 notice에 안내 (C15-a).
    비선호(+연관 태그, C11-e)가 붙은 게임은 뺀다. 단 검색어가 게임 이름에 들어 있으면(이름 부분 일치) 남기고
    카드에 disliked=true (C12-k), 직접 검색한 태그 때문에 걸리는 경우도 남김. 즉 비선호 제외는 태그·동의어·배지로 찾은 결과에만
    검색어는 search_logs에 남긴다 (사용자 ID 없이).
    """
    words = q.split()
    if len(words) > WORDS_MAX or any(len(w) > WORD_MAX for w in words):
        raise HTTPException(422, f"검색어는 {WORDS_MAX}단어, 단어마다 {WORD_MAX}자까지입니다.")
    q = " ".join(words)
    selected = _parse_tags(tags)
    if not words and not selected:
        return {"q": q, "tags": selected, "keywords": [], "games": []}

    catalog = Catalog(conn)
    profile = profile_for(conn, user, catalog)
    terms, hits, info = search_catalog(catalog, profile, words, selected)
    found = [card(catalog, h["game"], profile, exact=h["exact"], **({"disliked": True} if h["disliked"] else {}),
                  **({"by_description": True} if h["rank"] == VIA_TEXT else {}),
                  **({"matched_words": h["matched"]} if info["partial"] else {}))
             for h in hits]

    if q:
        conn.execute("INSERT INTO search_logs (keyword) VALUES (?)", (q,))
    keywords = [{k: t[k] for k in ("word", "kind", "label")} for t in terms]   # kind: tag|synonym|badge|desc|text
    # partial = 모두 맞는 게임이 없어 일부만 맞는 게임 (C15-b), notice = 급상승 기록 부족 안내 등 (C15-a)
    return {"q": q, "tags": selected, "keywords": keywords, "games": found[:RESULT_MAX],
            "partial": info["partial"], "notice": info["notice"]}


@router.get("/search/suggest", dependencies=[Depends(rate_limit("suggest"))])
def suggest(q: str = Query(..., min_length=1, max_length=QUERY_MAX), conn: sqlite3.Connection = Depends(get_db)):
    """
    자동완성 (C12-k: 검색과 같은 이름 규칙): 게임 이름은 띄어쓰기·기호·대소문자 무시하고 앞부분 일치 먼저 → 부분 일치,
    그다음 태그 이름 앞부분 일치, 최대 8개 (게임 먼저). 비선호로 거르지 않음 (이름으로 찾는 것이라 검색과 같음)
    """
    prefix = " ".join(q.split()).lower()
    needle = _normalize(q)
    if not prefix or not needle:
        return {"suggestions": []}
    games = [(_normalize(row["name"]), row) for row in
             conn.execute("SELECT id, name FROM games WHERE review_status = 'ok' ORDER BY rowid")]
    items = [{"type": "game", "text": row["name"], "id": row["id"]}
             for name, row in sorted(((n, r) for n, r in games if needle in n), key=lambda x: not x[0].startswith(needle))]
    # C19-c: 별칭 앞부분이 맞으면 그 게임 ("치이" → 먼작귀 포켓), 이름으로 이미 나온 게임은 빼고
    names = {row["id"]: row["name"] for _, row in games}
    shown = {i["id"] for i in items}
    for alias, ids in _aliases().items():
        if alias.startswith(needle):
            for gid in ids:
                if gid in names and gid not in shown:
                    items.append({"type": "game", "text": names[gid], "id": gid, "alias": alias})
                    shown.add(gid)
    items += [{"type": "tag", "text": row["name"], "category": row["category"]}
              for row in conn.execute("SELECT DISTINCT name, category FROM tags ORDER BY id")
              if row["name"].lower().startswith(prefix)]
    return {"suggestions": items[:SUGGEST_MAX]}


@router.get("/search/popular")
def popular_keywords(conn: sqlite3.Connection = Depends(get_db)):
    """추천 검색어: 최근 7일 많이 검색된 말 → 모자라면 게임이 많은 태그로 채움 (최대 10개).
    사용자별 기록이 아니다 (내 기록 = '최근 검색어'는 브라우저에만 저장)."""
    rows = conn.execute(
        """
        SELECT keyword, COUNT(*) AS n FROM search_logs
        WHERE created_at >= datetime('now', ?)
        GROUP BY keyword ORDER BY n DESC, MAX(id) DESC LIMIT ?
        """,
        (f"-{POPULAR_DAYS} days", POPULAR_MAX),
    )
    keywords = [{"keyword": row["keyword"], "count": row["n"], "source": "search"} for row in rows]
    if len(keywords) < POPULAR_MAX:
        used = {k["keyword"] for k in keywords}
        tag_rows = conn.execute(
            "SELECT t.name, COUNT(gt.game_id) AS n FROM tags t JOIN game_tags gt ON gt.tag_id = t.id "
            "GROUP BY t.id ORDER BY n DESC, t.id LIMIT ?", (POPULAR_MAX * 2,))
        for row in tag_rows:
            if len(keywords) >= POPULAR_MAX:
                break
            if row["name"] not in used:
                keywords.append({"keyword": row["name"], "count": None, "source": "tag"})
                used.add(row["name"])
    return {"keywords": keywords}


@router.get("/tags")
def tags(conn: sqlite3.Connection = Depends(get_db)):
    """태그 목록 (종류별, 그 태그를 가진 게임 수 포함)"""
    rows = conn.execute(
        "SELECT t.category, t.name, COUNT(gt.game_id) AS n FROM tags t "
        "LEFT JOIN game_tags gt ON gt.tag_id = t.id GROUP BY t.id ORDER BY t.id"
    )
    result = {c: [] for c in FEATURE_FIELDS}
    for row in rows:
        result[row["category"]].append({"name": row["name"], "game_count": row["n"]})
    return {"tags": result}

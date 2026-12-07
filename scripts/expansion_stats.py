"""
게임 확장 결과 표 (C19-b): 확장 전 사본과 지금 DB를 비교 + 수집 로그에서 빠진 수. 두 DB 모두 읽기만.

  python scripts/expansion_stats.py [--before data/gamepick_before_c19.db] [--after data/gamepick.db] [--log logs/sync_YYYYMMDD.log]
"""
import argparse
import json
import re
import sqlite3
import sys
from collections import Counter
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA = BASE_DIR / "data"


def ro(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def summary(conn, ids=None) -> dict:
    genre = {r[0]: r[1] for r in conn.execute(
        "SELECT gt.game_id, t.name FROM game_tags gt JOIN tags t ON t.id = gt.tag_id WHERE t.category = 'genre'")}
    rows = [r for r in conn.execute("SELECT * FROM games") if ids is None or r["id"] in ids]
    visible = [r for r in rows if r["review_status"] == "ok"]

    def feed(r):
        return {"new": "신작", "manual": "직접 넣음"}.get(r["source_feed"], "차트")

    def store(r):
        return "둘 다" if r["android_id"] and r["ios_id"] else ("Android만" if r["android_id"] else "iOS만")
    return {"visible": len(visible), "pending": sum(1 for r in rows if r["review_status"] == "pending"),
            "by_feed": dict(Counter(feed(r) for r in visible)),
            "by_genre": dict(Counter(genre.get(r["id"], "?") for r in visible).most_common()),
            "by_store": dict(Counter(store(r) for r in visible)),
            "by_tag_source": dict(Counter(r["tag_source"] for r in visible)),
            "search_text": sum(1 for r in visible if "search_text" in r.keys() and r["search_text"]),
            "icons_webp": sum(1 for r in visible if (r["thumbnail_url"] or "").endswith(".webp"))}


def log_counts(path: Path | None) -> dict:
    if not path or not path.exists():
        return {}
    text = path.read_text(encoding="utf-8", errors="replace")
    counts = Counter()
    for reason in ("한국어 지원 없음", "품질 기준 미달"):
        counts[reason] = len(re.findall(rf"넣지 않음 \({reason}\)", text))
    counts["게임 아님·장르 제외"] = len(re.findall(r"건너뜀 \(장르", text))
    m = re.findall(r"C19 조건: 한국어 지원 없음 (\d+), 품질 미달 (\d+) · 장르별 차트 (\S+) \(후보 (\d+), 추가 (\d+), 검수 대기 (\d+)\) · 갱신 (\d+)", text)
    if m:
        last = m[-1]
        counts.update({"후보(장르)": int(last[3]), "추가(장르)": int(last[4]), "검수 대기(장르)": int(last[5]),
                       "갱신": int(last[6])})
    times = re.findall(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})", text, re.M)
    return {"counts": dict(counts), "first": times[0] if times else None, "last": times[-1] if times else None}


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("--before", type=Path, default=DATA / "gamepick_before_c19.db")
    parser.add_argument("--after", type=Path, default=DATA / "gamepick.db")
    parser.add_argument("--log", type=Path)
    parser.add_argument("--out", type=Path, default=DATA / "c19_expansion.json")
    args = parser.parse_args(argv)
    before, after = ro(args.before), ro(args.after)
    try:
        old_ids = {r[0] for r in before.execute("SELECT id FROM games")}
        new_ids = {r[0] for r in after.execute("SELECT id FROM games")} - old_ids
        result = {"before": summary(before), "after": summary(after), "added": summary(after, new_ids),
                  "log": log_counts(args.log)}
    finally:
        before.close()
        after.close()
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()

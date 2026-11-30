"""
C18 페르소나 시뮬레이션 비교 보고서 → docs/persona_report.md (숫자는 시뮬 결과 json, 해석은 docs/persona_notes.md)

  python scripts/persona_report.py

읽는 것 (모두 git 제외, 없으면 그 열은 '-'):
  data/sim_metrics.json            C14 당시 (C15 전 코드, 예전 홈 section=match) — 참고
  data/sim_c18base_metrics.json    C14 유형 그대로 + 지금 홈(section=home, 취향 아니에요) — 페르소나 효과만 보려고
  data/sim_persona_metrics.json    페르소나, 실제 규모 사본 (게임 ~280)
  data/big_persona_metrics.json    페르소나, 규모 실험 DB (게임 ~1,500, big_base.db에서)
"""
import json
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA = BASE_DIR / "data"
sys.path.insert(0, str(BASE_DIR / "scripts"))
import simulate_users as sim  # noqa: E402

RUNS = [("C14 당시", DATA / "sim_metrics.json"), ("C14 유형·지금 홈", DATA / "sim_c18base_metrics.json"),
        ("페르소나·실제 규모", DATA / "sim_persona_metrics.json"), ("페르소나·big", DATA / "big_persona_metrics.json")]
REPORT = BASE_DIR / "docs" / "persona_report.md"
NOTES = BASE_DIR / "docs" / "persona_notes.md"
GROUPS = ("random", "survey", "feedback")


def pct(x) -> str:
    return "-" if x is None else f"{x * 100:.1f}%"


def get(m, *keys):
    for k in keys:
        if m is None or not isinstance(m, dict) or k not in m:
            return None
        m = m[k]
    return m


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    runs = [(name, json.loads(path.read_text(encoding="utf-8")) if path.exists() else None) for name, path in RUNS]
    named = dict(runs)
    ps, pb = named["페르소나·실제 규모"], named["페르소나·big"]
    head = "| | " + " | ".join(n for n, _ in runs) + " |"
    sep = "|---" * (len(runs) + 1) + "|"
    L = ["# 게임픽 페르소나 시뮬레이션 보고서 (C18)", "",
         "> **시뮬레이션, 실제 피드백 아님.** 가상 사용자는 규칙으로 만든 페르소나(하루 플레이 시간·좋아하는/싫어하는 장르·숨은 태그)이고, "
         "실험 사본 DB에서만 돌렸습니다 (실제 DB·seed·배포 zip·GitHub에 가상 데이터 없음). 외부 AI 없음, 시드 42 고정.", "",
         "- 교수님 조언 반영: 가상 사용자에게 플레이 타임·좋아하는 장르·싫어하는 장르를 넣어 다시 테스트",
         "- C17 이후 홈(맞춤 칸 80/60 + 새로 발견하기)과 카드의 \"취향 아니에요\"(C17-b)를 그대로 씀",
         "- 페르소나 전체: `docs/sim_personas.csv` (이름 없이 `sim-0001` 같은 id만)", "",
         "## 0. 실행", "", head, sep]
    L += ["| 가상 사용자 · 방문 | " + " | ".join(
        f"{get(m, 'args', 'users')}명 · {get(m, 'visits')}회" if m else "-" for _, m in runs) + " |"]
    L += ["| 화면 게임 수 | " + " | ".join(str(get(m, "diversity", "visible_games") or "-") for _, m in runs) + " |"]
    L += ["| 상세 열람 · 홈 카드 취향 아니에요 | " + " | ".join(
        f"{get(m, 'details_opened')} · {sum((get(m, 'home', 'dismissed') or {}).values()) if get(m, 'home', 'dismissed') is not None else '-'}"
        if m else "-" for _, m in runs) + " |"]
    L += ["| 시뮬 시간 | " + " | ".join(f"{m['elapsed_seconds'] / 60:.0f}분" if m else "-" for _, m in runs) + " |", "",
          "C14 당시는 예전 홈(맞춤 60% + 대체 동작·탐색 칸)과 C15 전 코드라 홈 숫자는 참고로만. "
          "\"C14 유형·지금 홈\"은 페르소나 없이 C14 유형 그대로 지금 코드로 돌린 것 — 페르소나 효과는 이것과 비교", ""]

    # 1. 페르소나
    if ps:
        pm = ps["persona"]
        L += ["## 1. 페르소나 (300명, 실제 규모·big 둘 다 같은 사람들)", "",
              "| 하루 플레이 시간 | 30분 | 1시간 | 2시간 | 3시간 | 5시간 이상 |", "|---|---|---|---|---|---|",
              "| 사람 수 | " + " | ".join(str(pm["play_time"][str(t)]) for t in sim.PLAY_TIMES) + " |", "",
              "| 장르 | " + " | ".join(sim.GENRES) + " |", "|---" * (len(sim.GENRES) + 1) + "|",
              "| 좋아함 | " + " | ".join(str(pm["likes_genres"].get(g, 0)) for g in sim.GENRES) + " |",
              "| 싫어함 | " + " | ".join(str(pm["dislikes_genres"].get(g, 0)) for g in sim.GENRES) + " |", "",
              f"- 좋아하는 장르 개수 {dict(sorted(pm['likes_genre_count'].items()))}, "
              f"싫어하는 장르 개수 {dict(sorted(pm['dislikes_genre_count'].items()))}",
              f"- **싫어하는 장르를 설문에 안 밝힌 사람 {pm['concealed_people']}명** (싫어하는 장르가 있는 사람의 약 {sim.CONCEAL_P:.0%})",
              "- 예: " + " / ".join(f"\"{t}\"" for t in pm["examples"][:5]), "",
              "### 규칙", "", "| 페르소나 | 행동에 주는 영향 |", "|---|---|",
              f"| 플레이 시간 → 방문 | 14일 방문 수 {', '.join(f'{sim.time_label(t)} {lo}~{hi}회' for t, (lo, hi) in sim.VISITS_BY_TIME.items())} |",
              f"| 플레이 시간 → 열람 | 방문당 상세 {', '.join(f'{sim.time_label(t)} {lo}~{hi}개' for t, (lo, hi) in sim.OPENS_BY_TIME.items())} |",
              f"| 플레이 시간 → 숨은 취향 | 1시간 이하 +{', '.join(sorted(sim.SHORT_TAGS))} / 3시간 이상 +{', '.join(sorted(sim.LONG_TAGS))} |",
              "| 플레이 시간 분포 | 퍼즐·힐링·캐주얼·방치형은 짧은 쪽, RPG 수집러·넓은 취향·전략은 긴 쪽 (`PLAY_TIME_WEIGHTS`) |",
              f"| 좋아하는 장르 | 유형의 장르(최대 2) + {sim.EXTRA_GENRE_P:.0%} 확률로 하나 더 → 설문 3번 |",
              f"| 싫어하는 장르 | 유형의 비선호 장르 + {sim.EXTRA_GENRE_P:.0%} 확률로 하나 더 (최대 2, 좋아하는 장르와 안 겹침) → 설문 4번, **{sim.CONCEAL_P:.0%}는 안 밝힘** |",
              f"| 숨은 태그 | 유형 것에서 {sim.TAG_VARY_P:.0%} 확률로 하나 빼고·하나 더함 |",
              f"| 반응 | C14 방식(숨은 태그 겹침) + 싫어하는 장르 게임 상세는 관심 없음 {sim.DISLIKE_GENRE_NO_P:.0%} 이상 |",
              f"| 홈 카드 취향 아니에요 | 안 연 카드에서: 숨은 비선호 {sim.DISMISS_P['bad']:.0%} · 안 겹침 {sim.DISMISS_P['none']:.0%} · 겹침 {sim.DISMISS_P['hit']:.0%}, 싫어하는 장르 {sim.DISMISS_GENRE_P:.0%} (C14 유형 실행도 같음, 장르 규칙만 페르소나) |",
              ""]

    # 2. 숨은 취향 일치
    L += ["## 2. 숨은 취향 일치 — 태그 1개 기준(C14) vs **2개 이상 기준**(엄격)", "", "| 그룹 | " +
          " | ".join(f"{n} (1개 / 2개)" for n, _ in runs) + " |", sep]
    for g in GROUPS:
        cells = []
        for _, m in runs:
            r = get(m, "home", "by_group", g)
            cells.append(f"{pct(get(r, 'hidden_match'))} / {pct(get(r, 'hidden_match2'))}" if r else "-")
        L += [f"| {g} | " + " | ".join(cells) + " |"]
    L += ["| 따봉률 (전체) | " + " | ".join(
        pct(sum(r["like_rate"] * r["impressions"] for r in m["home"]["by_group"].values()) /
            max(1, sum(r["impressions"] for r in m["home"]["by_group"].values()))) if m else "-" for _, m in runs) + " |", ""]
    L += ["홈 맞춤 칸(추천)과 새로 발견하기(탐색) 따로 (페르소나·실제 규모):", "",
          "| 칸 | 노출 | 숨은 취향 1개 / 2개 | 따봉률 |", "|---|---|---|---|"]
    for slot in ("추천", "탐색"):
        r = get(ps, "home", "by_slot", slot)
        if r:
            L += [f"| {slot} | {r['impressions']} | {pct(r['hidden_match'])} / {pct(r['hidden_match2'])} | {pct(r['like_rate'])} |"]
    L += [""]

    # 3. 회차별 따봉률
    for name, m in (("페르소나·실제 규모", ps), ("페르소나·big", pb)):
        if not m:
            continue
        visits = sorted({int(v) for g in GROUPS for v in (get(m, "home", "by_visit", g) or {})})
        L += [f"## 3. 회차별 따봉률 · 숨은 취향 2개 기준 ({name})", "",
              "| 회차 | " + " | ".join(f"{g}" for g in GROUPS) + " |", "|---" * (len(GROUPS) + 1) + "|"]
        for v in visits[:12]:
            cells = []
            for g in GROUPS:
                r = get(m, "home", "by_visit", g, str(v))
                cells.append(f"{pct(r['like_rate'])} · {pct(r['hidden_match2'])} (n={r['impressions']})" if r else "-")
            L += [f"| {v} | " + " | ".join(cells) + " |"]
        L += ["", "칸 = 따봉률 · 숨은 취향 2개 이상 (노출 수). 회차가 뒤로 갈수록 방문이 많은 사람(플레이 시간 긴 사람)만 남음", ""]

    # 4. 안 밝힌 비선호 장르
    L += ["## 4. 안 밝힌 싫어하는 장르가 홈 맞춤 칸에 나온 비율 (feedback 그룹이 배우는지)", ""]
    for name, m in (("페르소나·실제 규모", ps), ("페르소나·big", pb)):
        c = get(m, "persona", "concealed")
        if not c:
            continue
        L += [f"**{name}** — 안 밝힌 사람 {m['persona']['concealed_people']}명, 밝힌 싫어하는 장르가 맞춤 칸에 나온 횟수 "
              f"**{m['persona']['declared_bad_genre_shown']}**", "",
              "| 그룹 | 전체 | 1회차 | 2회차 | 3회차 | 4~6회차 | 7회차+ |", "|---|---|---|---|---|---|---|"]
        for g in GROUPS:
            x = c.get(g)
            if not x or not x["impressions"]:
                L += [f"| {g} | - | | | | | |"]
                continue

            def band(lo, hi):
                rows = [(int(v), d) for v, d in x["by_visit"].items() if lo <= int(v) <= hi]
                n = sum(d["n"] for _, d in rows)
                hit = sum(d["n"] * (d["share"] or 0) for _, d in rows)
                return f"{hit / n * 100:.1f}% (n={n})" if n else "-"
            L += [f"| {g} | {pct(x['share'])} (n={x['impressions']}) | {band(1, 1)} | {band(2, 2)} | {band(3, 3)} | "
                  f"{band(4, 6)} | {band(7, 99)} |"]
        L += [""]

    # 5. 플레이 시간
    L += ["## 5. 플레이 시간별 — 엔진이 시간 성향을 따라가는지 (홈 맞춤 칸)", ""]
    for name, m in (("페르소나·실제 규모", ps), ("페르소나·big", pb)):
        bt = get(m, "persona", "by_time")
        if not bt:
            continue
        L += [f"**{name}**", "", "| 플레이 시간 | 사람 | 방문 | 상세 열람 | 맞춤 칸 노출 | 짧은 태그 비율 | 긴 태그 비율 | 따봉률 | 숨은 취향 2개 |",
              "|---|---|---|---|---|---|---|---|---|"]
        for t in sim.PLAY_TIMES:
            r = bt[str(t)]
            L += [f"| {sim.time_label(t)} | {r['people']} | {r['visits']} | {r['opened']} | {r['impressions']} | "
                  f"{pct(r['short_share'])} | {pct(r['long_share'])} | {pct(r['like_rate'])} | {pct(r['hidden_match2'])} |"]
        L += ["", f"짧은 태그 = {', '.join(sorted(sim.SHORT_TAGS))} 중 하나라도, 긴 태그 = {', '.join(sorted(sim.LONG_TAGS))} 중 하나라도", ""]

    # 6. 홈 맞춤 칸 장 수
    L += ["## 6. 홈 맞춤 칸 장 수 (C17 80/60 이후, 방문 기준)", "",
          "| | 0장 | 1~2장 | 3~5장 | 6장+ | 80% 기준 방문 | 60% 기준 방문 |", "|---|---|---|---|---|---|---|"]
    for name, m in runs:
        cards = get(m, "home", "cards")
        if not cards:
            L += [f"| {name} | (C17 전) | | | | | |"]
            continue
        b = cards["buckets"]
        L += [f"| {name} | {pct(b['0'])} | {pct(b['1~2'])} | {pct(b['3~5'])} | {pct(b['6+'])} | "
              f"{cards['threshold']['80']} | {cards['threshold']['60']} |"]
    for name, m in (("페르소나·실제 규모", ps),):
        bg = get(m, "home", "cards", "by_group")
        if bg:
            L += ["", f"그룹별 ({name}): " + " · ".join(
                f"{g} 0장 {pct(v['0'])}, 6장+ {pct(v['6+'])}" for g, v in bg.items())]
    L += [""]

    # 7. 그 밖
    L += ["## 7. 그 밖 (이상 없는지)", "", head, sep,
          "| 비선호 위반 (홈·이달의 게임) | " + " | ".join(
              f"{m['violations']['home']} · {m['violations']['monthly']}" if m else "-" for _, m in runs) + " |",
          "| 같은 게임 따봉 중복 기록 | " + " | ".join(str(m["duplicate_like_rows"]) if m else "-" for _, m in runs) + " |",
          "| 검색 결과 0개 | " + " | ".join(
              str(m["search"].get("zero_count", sum(n for _, n in m["search"]["zero_result"]))) if m else "-" for _, m in runs) + " |",
          "| 홈에 나온 게임 수 | " + " | ".join(str(get(m, "diversity", "distinct_in_home") or "-") for _, m in runs) + " |", ""]

    # 8. 문제·제안
    L += ["## 8. 발견한 문제와 제안 (고치지 않음)", ""]
    L += [NOTES.read_text(encoding="utf-8").strip() if NOTES.exists() else "(docs/persona_notes.md 없음)", ""]
    L += ["## 다시 만들기", "", "```powershell",
          "python scripts/simulate_users.py --users 300 --seed 42 --days 14 --force --no-bench --out data/sim_c18base.db "
          "--metrics data/sim_c18base_metrics.json --report data/sim_c18base_report.md",
          "python scripts/simulate_users.py --persona --users 300 --seed 42 --days 14 --force --no-bench "
          "--out data/sim_persona.db --metrics data/sim_persona_metrics.json --report data/sim_persona_report.md "
          "--personas-csv docs/sim_personas.csv",
          "python scripts/simulate_users.py --persona --users 300 --seed 42 --days 14 --force --no-bench "
          "--source data/big_base.db --out data/big_persona.db --metrics data/big_persona_metrics.json "
          "--report data/big_persona_report.md",
          "python scripts/persona_report.py", "```", ""]
    REPORT.write_text("\n".join(L), encoding="utf-8")
    print("→", REPORT)


if __name__ == "__main__":
    main()

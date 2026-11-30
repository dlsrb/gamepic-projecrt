// 홈 (4.4 ②, C8-b 정리 → C12-b 순서)
// 상단바(로고 / 화면 모드·프로필) → 검색창 → 인기 랭킹 상위 5개(+ 전체 보기) → 이달의 게임 → 설문 맞춤 추천(취향 80% 이상만, C17)
// → 새로 발견하기(인디·신작, 비면 숨김) → 추천 순위(게임픽 추천 수) 상위 5개 → 최근 본 게임 / 하단 메뉴
import {
  api, bottomNav, el, emptyState, gameRow, gameSlider, lineIcon, matchBadge, pages, rankList, thumbnail, topBar,
} from "/static/js/common.js";

const FEW_MATCHES = 2;  // C17: 맞춤 칸이 이 수 이하면 안내 줄 (기준 %·칸 수는 서버 reco_config가 정함)
const RANK_PREVIEW = 5;
const app = document.getElementById("app");

function section(title, ...children) {
  return el("section", { class: "section" }, el("h2", { class: "section__title" }, title), ...children);
}

/** 제목 + 오른쪽 "전체 보기" 링크 */
function sectionWithMore(title, href, ...children) {
  return el("section", { class: "section" },
    el("div", { class: "section__head" },
      el("h2", { class: "section__title" }, title),
      el("a", { class: "section__more", href }, "전체 보기")),
    ...children);
}

function searchBox() {
  return el("a", { class: "input home-search", href: pages.search() },
    lineIcon("search", { size: 18 }), "게임 이름이나 키워드로 검색");
}

const loading = () => el("p", { class: "placeholder-text" }, "불러오는 중…");

// ---------- 인기 랭킹 상위 5개 (스토어 차트, C12-b·c) ----------
function popularSection() {
  const box = el("div", {}, loading());
  api("/api/popular?tab=all&limit=5&fill=false", { silent: true })  // 홈은 차트 순위 게임만 (C12-k)
    .then(({ games }) => box.replaceChildren(rankList(games, { kind: "store" })))
    .catch(() => box.replaceChildren(emptyState("인기 랭킹을 불러오지 못했어요")));
  return sectionWithMore("인기 랭킹", pages.ranking(), box);
}

// ---------- 이달의 게임 (C12-d) ----------
function monthlySection() {
  const title = el("h2", { class: "section__title" }, "이달의 게임");
  const box = el("div", {}, loading());
  api("/api/monthly", { silent: true })
    .then(({ month, games }) => {
      title.textContent = `${month}월의 게임`;
      box.replaceChildren(gameRow(games, { empty: "이번 달 게임을 고르는 중이에요" }));
    })
    .catch(() => box.replaceChildren(emptyState("이달의 게임을 불러오지 못했어요")));
  return el("section", { class: "section" }, title, box);
}

// ---------- 설문 맞춤 추천 + 새로 발견하기 (C17) ----------
// 맞춤 칸 = 취향 80% 이상·태그 검수된 게임만, 모자라면 모자란 대로 (다른 게임으로 채우지 않음)
// 새로 발견하기 = 인디·신작 (취향 % 없이 "취향과 다를 수 있어요"), 비면 섹션째 숨김
function matchSections() {
  const box = el("div", {}, loading());
  const discover = el("section", { class: "section", hidden: true });
  api("/api/feed?section=home").then(({ games, count, min_match: minMatch, discover: fresh }) => {
    const note = `취향에 ${minMatch}% 이상 맞는 게임이 아직 ${count}개예요. 따봉을 누를수록 더 정확해져요`;
    if (!games.length) {
      box.replaceChildren(el("div", { class: "match-empty" },
        el("p", { class: "slider-note" }, note),
        el("a", { class: "btn btn--ghost match-empty__link", href: pages.ranking() }, "인기 랭킹 보기")));
    } else if (games.length <= FEW_MATCHES) {
      box.replaceChildren(el("p", { class: "slider-note" }, note), gameSlider(games));
    } else {
      box.replaceChildren(gameSlider(games));
    }
    if (fresh && fresh.length) {
      discover.replaceChildren(
        el("h2", { class: "section__title" }, "새로 발견하기"),
        el("p", { class: "slider-note" }, "인디·신작 게임이에요. 취향과 다를 수 있어요"),
        gameRow(fresh, { showMatch: false }));
      discover.hidden = false;
    }
  }).catch(() => box.replaceChildren(emptyState("맞춤 추천을 불러오지 못했어요")));
  return [section("설문 맞춤 추천", box), discover];
}

// ---------- 추천 순위 상위 5개 (게임픽 추천 수, 전체는 랭킹 페이지) ----------
function likesSection() {
  const box = el("div", {}, loading());
  api("/api/ranking").then(({ ranking }) => box.replaceChildren(rankList(ranking.slice(0, RANK_PREVIEW))));
  return sectionWithMore("추천 순위", `${pages.ranking()}?kind=likes`, box);
}

// ---------- 최근 본 게임 ----------
function historySection() {
  const box = el("div");
  api("/api/me/history?limit=10").then(({ games }) => {
    if (!games.length) {
      box.replaceChildren(emptyState("아직 본 게임이 없어요"));
      return;
    }
    box.replaceChildren(el("div", { class: "recent-row" }, games.map((g) =>
      el("a", { class: "recent-item", href: pages.game(g.id) },
        el("span", { class: "recent-item__thumb" }, thumbnail(g)),
        el("span", { class: "recent-item__name" }, g.name),
        matchBadge(g.match, { short: true })))));
  });
  return section("최근 본 게임", box);
}

async function start() {
  const me = await api("/api/users", { method: "POST" });
  if (!me.survey_done) {
    location.replace(pages.survey());
    return;
  }
  app.append(
    topBar({ left: "theme", right: ["profile"], nickname: me.nickname }),
    searchBox(),
    popularSection(),
    monthlySection(),
    ...matchSections(),
    likesSection(),
    historySection(),
  );
  bottomNav("home");
}

start();

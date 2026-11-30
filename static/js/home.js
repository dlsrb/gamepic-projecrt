// 홈 (4.4 ②, C8-b 정리 → C12-b 순서)
// 상단바(로고 / 화면 모드·프로필) → 검색창 → 인기 랭킹 상위 5개(+ 전체 보기) → 이달의 게임 → 설문 맞춤 추천(취향 80/60% 이상만, C17)
// → 새로 발견하기(인디·신작, 비면 숨김) → 추천 순위(게임픽 추천 수) 상위 5개 → 최근 본 게임 / 하단 메뉴
import {
  api, bottomNav, el, emptyState, gameRow, gameSlider, lineIcon, matchBadge, notForMe, pages, rankList, thumbnail, topBar,
} from "/static/js/common.js";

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
// 맞춤 칸 = 태그를 믿을 만한 게임 중 취향 기준 이상만. 기준은 서버가 정함: 80% 넘는 게임이 3개 이상이면 80, 아니면 60
// (60 미만은 없음, 다른 게임으로 채우지 않음). 제목 옆에 지금 기준, 60일 때 안내
// 새로 발견하기 = 인디·신작 (취향 % 없이 "취향과 다를 수 있어요"), 비면 섹션째 숨김
// 두 칸 카드 모두 "취향 아니에요"(X) → 카드 빠지고 5초 되돌리기 (C17-b)
const LOW_NOTE = "따봉을 누를수록 더 잘 맞는 게임만 보여 드려요";

function matchSections() {
  const level = el("span", { class: "section__level", hidden: true });
  const box = el("div", {}, loading());
  const discover = el("section", { class: "section", hidden: true });
  let match = { games: [], minMatch: 60, highMatch: 80 };
  let fresh = [];

  // 카드의 "취향 아니에요"(C17-b): 바로 빼고, 5초 안에 되돌리면 같은 자리로
  const dismissFrom = (list, render) => (game) => {
    const index = list.indexOf(game);
    notForMe(game, {
      onRemove: () => { list.splice(index, 1); render(); },
      onRestore: () => { if (!list.includes(game)) list.splice(Math.min(index, list.length), 0, game); render(); },
    });
  };

  function renderMatch() {
    const { games, minMatch, highMatch } = match;
    if (!games.length) {
      box.replaceChildren(el("div", { class: "match-empty" },
        el("p", { class: "slider-note" }, `취향에 ${minMatch}% 이상 맞는 게임이 아직 없어요. ${LOW_NOTE}`),
        el("a", { class: "btn btn--ghost match-empty__link", href: pages.ranking() }, "인기 랭킹 보기")));
      return;
    }
    const slider = gameSlider(games, { onDismiss: dismissFrom(games, renderMatch) });
    box.replaceChildren(...(minMatch < highMatch ? [el("p", { class: "slider-note" }, LOW_NOTE)] : []), slider);
  }

  function renderDiscover() {
    discover.hidden = !fresh.length;   // 비면 섹션째 숨김
    if (!fresh.length) return;
    discover.replaceChildren(
      el("h2", { class: "section__title" }, "새로 발견하기"),
      el("p", { class: "slider-note" }, "인디·신작 게임이에요. 취향과 다를 수 있어요"),
      gameRow(fresh, { showMatch: false, onDismiss: dismissFrom(fresh, renderDiscover) }));
  }

  api("/api/feed?section=home").then((data) => {
    match = { games: data.games, minMatch: data.min_match, highMatch: data.high_match };
    fresh = data.discover || [];
    level.textContent = `취향 ${match.minMatch}% 이상`;
    level.hidden = false;
    renderMatch();
    renderDiscover();
  }).catch(() => box.replaceChildren(emptyState("맞춤 추천을 불러오지 못했어요")));
  const head = el("div", { class: "section__head section__head--start" },
    el("h2", { class: "section__title" }, "설문 맞춤 추천"), level);
  return [el("section", { class: "section" }, head, box), discover];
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

# Multi-Platform Live Research Findings — Korean Webtoon/Comics Platforms & Comick.dev

**Investigation Date:** 2026-12-23  
**Method:** Live HTTP verification + Chrome DevTools inspection against real public endpoints. Zero invented endpoints or bypassed access gates.

---

## Executive Platform Availability Matrix

| Platform (`platform_id`) | Live Accessibility | Dynamic Categories | Pagination | Popularity Metric Exposed (Exact Type) | Auth / Access Notes |
|---|---|---|---|---|---|
| **KakaoPage** (`kakao_page`) | **Accessible** (`HTTP 200` JSON BFF) | Yes — 25 live categories (Webtoon, Webnovel, Book + genres) | 0-indexed `page=0..is_end` (24/page) + uncapped `10:0` fallback | `kakao_views` (exact integer `service_property.view_count`) | None (public BFF endpoints). Filtered subcats >~5k may hit offset cutoff; recovered via uncapped `10:0` for Webtoons. |
| **Naver Webtoon** (`naver_webtoon`) | **Accessible** (`HTTP 200` JSON API) | Yes — 10 live genres (`PURE`, `FANTASY`, `ACTION`, `DRAMA`, `DAILY`, `COMIC`, `THRILL`, `HISTORICAL`, `SPORTS`, `SENSIBILITY`) + `WEEKDAY` + `FINISHED` | 1-indexed `page=1..pageInfo.totalPages` (25/page genre, 45/page finished) | `naver_favorite_count` (`관심수` via `/api/article/list/info?titleId=...`) + `naver_popularity_rank` (`order=USER` rank) + `star_score` | None (public JSON API). **Important:** `viewCount` in Naver's list JSON is always `0` — NEVER treated as real views. |
| **Naver Series** (`naver_series`) | **Accessible** (`HTTP 200` SSR HTML) | Yes — dynamically parsed Comic genres (`순정`, `드라마`, `소년`, `무협`, `BL`) & Novel genres (`로맨스`, `로판`, `판타지`, `현판`, `무협`, `미스터리`, `라이트노벨`, `BL`) | 1-indexed `?page=1..N` (25 items/page) | `naver_series_sales_rank` (`orderTypeCode=sale` rank) + `star_score` (`em.score_num`); optional `naver_series_downloads` from detail page (`6,043만` etc.) | None (public SSR HTML). Listing pages expose sales-order ranking & rating; exact download counts require detail page fetches. |
| **Kakao Webtoon** (`kakao_webtoon`) | **Migrated Hub Accessible** (`bff-page.kakao.com`); Legacy standalone **Terminated 2026-11-09** (`HTTP 510`) | Yes — dynamically discovers live Kakao Webtoon collections (`screen_uid=188`, `screen_uid=187`, and Home Kakao Webtoon sections) | 0-indexed `page=0..is_end` (25/page) via `landing/series/poster` | `kakao_webtoon_views` (exact integer `service_property.view_count` on migrated hub) | Standalone `webtoon.kakao.com` / `gateway-kw.kakao.com` terminated on **2026-11-09** (`errorCode: 510 SERVICE_TERMINATED / LIBRARY_MODE_NOT_ALLOWED`), merging ~16,000 IPs into KakaoPage's `카카오웹툰` channel. Connector probes legacy status honestly and crawls the official migrated hub. |
| **MrBlue** (`mrblue`) | **Accessible** (`HTTP 200` SSR HTML) | Yes — dynamically parsed Webtoon genres (`all`, `bl`, `romance`, `erotic`, `action`, `gl`, `drama`, `fantasy`) + Comic genres (`action-fantasy`, `heroism`, `romance`, `bl`, `adult`) | Webtoon: `/webtoon/genre/{slug}/{page}` (100 on p1, 20 on p2..N until empty). Comic: `/comic/list?...&page={page}` (120/page) | `mrblue_views` (exact Korean view count `<span class="view">640.4만</span>` / `263.1만`, parsed into exact integer!) | None for catalog metadata/titles/views. Adult (`19+`) thumbnails show placeholder without login, while Korean titles, authors, IDs, and view counts remain publicly accessible. |
| **RIDI (Ridi Books)** (`ridi`) | **Cloudflare-Gated** (`HTTP 403 Just a moment...`) | Blocked on automated HTTP (`ridibooks.com`, `api.ridibooks.com`, `book-api.ridibooks.com` all return Cloudflare 403) | Offset/limit supported if authorized/un-gated | `ridi_review_count` / `ridi_bestseller_rank` (**NEVER labeled as views**) | Protected by Cloudflare anti-bot challenge (`HTTP 403`). Connector **never attempts to bypass Cloudflare**; detects 403 cleanly, records honest `unavailable` status in `platform_availability_report.json`, and allows all other platforms to continue uninterrupted. |

---

## Platform-Specific Verified Endpoints

### 1. KakaoPage (`kakao_page`)
- `GET https://bff-page.kakao.com/api/gateway/view/v2/subtab/list`
- `GET https://bff-page.kakao.com/api/gateway/view/v1/landing/genre?category_uid={c}&subcategory_uid={s}&sort_type=UPDATE&is_complete=false&screen_uid={scr}&page={p}`
- `GET https://bff-page.kakao.com/api/gateway/api/v1/content/overview?series_id={id}`
- **Pagination Note:** Filtered subcategories >~5,000 items can return a cutoff payload (`list=[]`, `total_count=0`, `display_ad` omitted). `Webtoon ALL (10:0)` paginates cleanly through all 946 pages (22,690 works) and is used as an automatic recovery fallback.

### 2. Naver Webtoon (`naver_webtoon`)
- `GET https://comic.naver.com/api/webtoon/titlelist/genre?genre={CODE}&page={page}&order=USER`
  - Verified live genres & counts: `PURE` (1,265), `FANTASY` (767), `ACTION` (360), `DRAMA` (788), `DAILY` (216), `COMIC` (236), `THRILL` (424), `HISTORICAL` (119), `SPORTS` (71), `SENSIBILITY` (68).
- `GET https://comic.naver.com/api/webtoon/titlelist/weekday?order=USER` (Mon–Sun ongoing serialization)
- `GET https://comic.naver.com/api/webtoon/titlelist/finished?page={page}&order=USER` (3,229 completed webtoons across 72 pages)
- `GET https://comic.naver.com/api/article/list/info?titleId={titleId}` -> returns exact `favoriteCount` (관심수 / subscribers), `curationTagList`, `finished`, `publishDayOfWeekList`, `age`.

### 3. Naver Series (`naver_series`)
- `GET https://series.naver.com/comic/categoryProductList.series?categoryTypeCode=genre&genreCode={code}&orderTypeCode=sale&page={page}`
- `GET https://series.naver.com/novel/categoryProductList.series?categoryTypeCode=genre&genreCode={code}&orderTypeCode=sale&page={page}`
- `GET https://series.naver.com/comic/detail.series?productNo={id}` (optional detail fetch exposing exact download/interest count like `6,043만`).

### 4. Kakao Webtoon (`kakao_webtoon`)
- Legacy standalone check: `GET https://gateway-kw.kakao.com/section/v2/timetables/days?placement=timetable_mon` -> returns `HTTP 510 SERVICE_TERMINATED (LIBRARY_MODE_NOT_ALLOWED)` following Kakao Entertainment's official **2026-11-09** consolidation into KakaoPage.
- Official migrated hub: `GET https://bff-page.kakao.com/api/gateway/view/v1/layout?screen_uid=188` (and `187` / `46`) dynamically discovers Kakao Webtoon landing collections, paginated via `GET https://bff-page.kakao.com/api/gateway/view/v1/landing/series/poster?reference={ref}&page={p}`.

### 5. MrBlue (`mrblue`)
- Dynamic Webtoon genres: `GET https://www.mrblue.com/webtoon/genre/all` -> discovers `/webtoon/genre/{slug}` (`bl`, `romance`, `erotic`, `action`, `gl`, `drama`, `fantasy`), paginated via `/webtoon/genre/{slug}/{page}`.
- Dynamic Comic genres: `GET https://www.mrblue.com/comic/list` -> discovers `/comic/list?genre={GENRE}&genreIds={ID}`, paginated via `&page={page}`.
- Each card (`li[data-pid]`) directly exposes Korean title, authors, completion badge (`완결`), and Korean abbreviated view count (`<span class="view">640.4만</span>`).

### 6. RIDI (`ridi`)
- `https://ridibooks.com/webtoon`, `https://api.ridibooks.com/v2/...`, and `https://book-api.ridibooks.com/...` all returned `HTTP 403` (`<title>Just a moment...</title>` — Cloudflare anti-bot challenge).
- Treated transparently as unavailable unless accessed in an authorized environment without anti-bot blocking.

---

## Comick.dev (`https://api.comick.dev/`)
- `GET https://api.comick.dev/v1.0/search?q={query}&limit=15&t=true`: consistently **HTTP 200 JSON**, supports Korean queries directly, returns `id`, `hid`, `slug`, `title`, `country`, `last_chapter`, `translation_completed`, and full multilingual `md_titles`. Rate-limited via `x-ratelimit-limit: 200` / `x-ratelimit-remaining`.
- `GET https://api.comick.dev/comic/{slug}` & `/comic/{hid}/chapters`: intermittently Cloudflare-gated (`HTTP 403`); handled cleanly via run-local circuit breaker without attempting any bypass.

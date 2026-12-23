# Phase 1 Technical Research Findings — KakaoPage & Comick.dev

**Investigation Date:** 2026-12-23  
**Method:** Live browser inspection via Chrome DevTools network traffic capture + direct Python HTTP verification against live endpoints.

---

## 1. KakaoPage (`https://page.kakao.com/`)

### Architecture & Live Endpoints
KakaoPage's web frontend is a Next.js application communicating with a public Backend-for-Frontend (BFF) REST API at `https://bff-page.kakao.com/`. Direct HTTP requests succeed with `HTTP 200` using standard browser headers (`User-Agent`, `Referer: https://page.kakao.com/`, `Origin: https://page.kakao.com`) without requiring login cookies or browser automation.

| Purpose | Endpoint | Method | Verified Behavior |
|---|---|---|---|
| Root menus & screens | `https://bff-page.kakao.com/api/gateway/view/v2/subtab/list` | `GET` | Dynamically returns all root sections (`10000` 추천, `10010` 웹툰, `10011` 웹소설, `10016` 책) and their `screen_list` entries, including `landing_type: "GENRE"` screens (`screen_uid` 82, 84, 80) and official `translate_property.title.en`. |
| Subcategory list & paginated catalog | `https://bff-page.kakao.com/api/gateway/view/v1/landing/genre` | `GET` | Params: `category_uid`, `subcategory_uid`, `sort_type` (`UPDATE` / `PRODUCT_LATEST`), `is_complete` (`false` / `true`), `screen_uid`, `page` (0-indexed, 24 items/page). |
| Title overview / detail | `https://bff-page.kakao.com/api/gateway/api/v1/content/overview?series_id={id}` | `GET` | Returns exact `service_property.view_count`, `on_sale_count` (episode count), `authors`, `on_issue`, `description`, `related_series` (webtoon/webnovel link), `rating_count`, `rating_sum`. |

### Live Discovered Categories (Snapshot at Research Time)
All categories are discovered dynamically at runtime (none are hardcoded):

- **웹툰 (Comic, `category_uid=10`, `screen_uid=82`) — 22,690 total titles:**
  - `115` 판타지 (Fantasy): 2,496
  - `116` 드라마 (Drama): 4,401
  - `121` 로맨스 (Romance): 6,224
  - `69` 로판 (Romance Fantasy): 3,179
  - `112` 무협 (Martial Arts): 1,808
  - `122` 액션 (Action): 1,615
  - `119` BL (BL): 2,967
  - *Note:* Subcategory totals sum to exactly 22,690 (including paperback/단행본, complete editions/완전판, licensed manhua/manga).
- **웹소설 (Novel, `category_uid=11`, `screen_uid=84`) — 79,140 total titles:**
  - `86` 판타지 (Fantasy): 13,587
  - `120` 현판 (Modern Fantasy): 10,796
  - `89` 로맨스 (Romance): 28,410
  - `117` 로판 (Romance Fantasy): 13,097
  - `87` 무협 (Martial Arts): 5,104
  - `123` BL (BL): 8,146
- **책 (Book, `category_uid=16`, `screen_uid=80`) — 30,786 total titles:**
  - `84` 국내소설, `131` 해외소설, `126` 시/에세이, `51` 경제경영, `128` 자기계발, `127` 인문, `129` 과학/IT, `130` 라이프, `113` 학습/교양만화.

### Pagination Behavior & Critical Edge Cases Discovered
1. **0-Indexed Pages (`page=0, 1, 2, ...`, 24 items/page):**
   - `page=0` returns `total_count`, `subcat_opt`, `sort_opt`, `is_end`, `display_ad`, and 24 items.
   - `page >= 1` omits `total_count` on normal responses and returns `is_end: false` until the final page (`is_end: true`).
2. **Genuine End-of-Pagination vs. Premature Backend Cutoff / Transient Empty Page:**
   - Genuine end: final page has `1..24` items and `is_end: true` (at `page == ceil(total_count / 24) - 1`), and subsequent pages return `list: []`, `is_end: true`, `total_count: None`, with `display_ad` present.
   - Premature empty / backend cutoff: On certain deep offsets (notably >~200–205 pages / ~4,800–4,950 items on filtered subcategories like Webtoon Romance, Webnovel, or Book, OR during upstream BFF slowness), KakaoPage returns HTTP 200 with `result_code: 0`, `list: []`, `is_end: true`, **`total_count: 0`**, and **`display_ad` omitted**.
   - **Verified Breakthrough for Webtoons:** `Webtoon ALL (category_uid=10, subcategory_uid=0)` has **no 5,000-item cutoff** — it paginates cleanly all the way to `page=945` (all **22,690** webtoons!), and every returned item contains its `sub_category_uid`.
   - **Engine Strategy:**
     1. Retry suspicious `list=[] & total_count==0 & no display_ad` responses with exponential backoff before concluding a cutoff.
     2. For Webtoon subcategories that hit a persistent server cutoff (e.g., Romance > 5,000), automatically fall back to scanning uncapped `category_uid=10, subcategory_uid=0` filtered by the selected `sub_category_uid`s to guarantee 100% completeness.
     3. For non-Webtoon categories hitting a persistent cutoff (e.g., large Webnovel/Book subcategories), optionally supplement with alternate slices (`sort_type=PRODUCT_LATEST`, `is_complete=true`) and transparently report exact `discovered / expected` counts and cutoff warnings in `summary.json`.

### View Counts & Popularity Metrics
- KakaoPage's BFF API returns **exact integer view counts** directly in `service_property.view_count` (e.g., `797075319` for *나 혼자만 레벨업* / Solo Leveling).
- The web UI formats these integers into Korean abbreviated strings (`만`, `천`, `억`, etc.).
- Our popularity module parses both native integers/floats and Korean/English formatted strings (`1만`, `2.5만`, `1천`, `3.2천`, `1.5억`, `12,345`, `13.056 million`), preserving `view_count_raw` and `view_count`, and never fabricating values when missing.
- Ratings (`rating_sum`, `rating_count`), comments (`comment_count`), and bookmarks (`bookmark_count`) are strictly separated from `view_count`.

---

## 2. Comick.dev (`https://comick.dev/`)

### Architecture & Live Public API
The legacy `api.comick.io` domain timed out during testing, while **`https://api.comick.dev`** is live, fast, and directly accessible via HTTP JSON without Cloudflare blocking when using a standard browser `User-Agent`.

| Purpose | Endpoint | Method | Verified Behavior |
|---|---|---|---|
| Title search | `https://api.comick.dev/v1.0/search?q={query}&limit=15&t=true` | `GET` | Supports Korean Hangul queries directly! Setting `t=true` returns full `md_titles` arrays (Korean `ko`, Romanized `ko-ro`, English `en`, Japanese `ja`, Chinese `zh`, etc.), `id`, `hid`, `slug`, `title`, `country`, `last_chapter`, `translation_completed`, `status`. |
| Comic details | `https://api.comick.dev/comic/{slug}` | `GET` | Returns `comic` metadata including `chapter_count`, `last_chapter`, `translation_completed`, `langList`, and **`comic.links.urls.raw`**, which frequently contains direct KakaoPage URLs (`https://page.kakao.com/content/{series_id}`) enabling 100% deterministic ID verification! |
| Chapter & scanlation groups | `https://api.comick.dev/comic/{hid}/chapters?lang=en&limit=20` (and unfiltered fallback) | `GET` | Returns `total` chapter count, latest chapters (`chap`), `lang`, `group_name`, and `md_chapters_groups[].md_groups.title`. |

### Rate Limits & Important Limitations Discovered
1. **Explicit Rate-Limit Headers:** Comick returns `x-ratelimit-limit: 200`, `x-ratelimit-remaining`, and `x-ratelimit-reset`. Our client enforces polite concurrency + per-domain rate limiting and dynamically pauses if `x-ratelimit-remaining` drops low or HTTP `429` occurs.
2. **Intermittent Cloudflare Protection on Optional Detail/Chapter Endpoints:** During live testing, `https://api.comick.dev/v1.0/search?q=...&t=true` consistently served `HTTP 200 JSON` openly (including full `md_titles`, `last_chapter`, `slug`, `hid`, `country`, and `translation_completed`), whereas `/comic/{slug}` and `/comic/{hid}/chapters` intermittently returned `HTTP 403` (Cloudflare anti-bot challenge). In strict compliance with security rules, the client **never attempts to bypass Cloudflare**; instead, upon receiving HTTP 403 on optional detail/chapter endpoints, it trips a run-local circuit breaker, logs a clear notice, and relies cleanly on `/v1.0/search` metadata without fabricating scanlation groups.
3. **Multi-Origin Catalog on KakaoPage:** KakaoPage hosts Korean manhwa (`kr`), Chinese manhua (`cn`, e.g. *성무신결* / Star Martial God Technique), and Japanese manga (`jp`, e.g. *초인X* / Choujin X). Therefore, Comick searches must **not** filter strictly by `country=kr`.
3. **Edition Tags on KakaoPage Titles:** Many KakaoPage titles append edition brackets such as `[19세 완전판]`, `[단행본]`, `[개정판]`, `[스크롤]`, `[외전]`. Searching both the original title and the edition-stripped base title dramatically increases recall.
4. **Webnovel Limitation:** Comick.dev is primarily a comic/manga/manhwa/manhua tracker, not a webnovel database. Searching KakaoPage Webnovels (`category_uid=11`) or Books (`category_uid=16`) against Comick may match their comic adaptation (if one exists) or return `Not found on Comick`. The analyzer preserves KakaoPage's root category clearly so users can interpret results accurately.
5. **Coverage Interpretation:** A missing entry is always labeled `Not found on Comick` (never "Never translated"). Entries found on Comick are distinguished into: `Found - Chapters Available`, `Found - Incomplete Coverage`, and `Found - No Chapters Available`, while uncertain candidates (70–94% default) are routed to `uncertain_matches.csv`.

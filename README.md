# KakaoPage Discovery & Comick Translation Coverage Analyzer

[![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/elomda357/KakaoPage_Comick_Analyzer/blob/main/notebooks/KakaoPage_Comick_Analyzer.ipynb)

A standalone, high-performance, checkpoint-resilient discovery and translation-coverage analysis platform that dynamically crawls KakaoPage (`https://page.kakao.com/`), normalizes Korean view counts, compares every discovered title against Comick.dev (`https://comick.dev/`), and exports popularity-ranked CSV and Excel-compatible reports into timestamped directories.

Runs identically on **Windows / Linux / macOS (Local & Remote VPS)** and **Google Colab** using one shared codebase (`src/`).

---

## Key Features

- **Dynamic Category & Genre Discovery:** Queries KakaoPage's live BFF navigation and genre APIs — zero hardcoded category lists. Preserves Korean category names, official English translations, and composite `category_id`s (`category_uid:subcategory_uid`).
- **Flexible Include / Exclude Selection:** Select one category, multiple categories, all categories, or any root + exclude combination via interactive CLI, CLI flags, or Google Colab `ipywidgets`.
- **Full-Catalog Resilient Pagination:** Automatically crawls every page until confirmed end-of-pagination, distinguishes transient/cutoff empty responses (`total_count=0`, missing `display_ad`) from real end-of-pagination, retries recoverable errors, and automatically uses KakaoPage's uncapped Webtoon ALL (`10:0`) fallback if a large Webtoon subcategory (such as Romance, >6,000 titles) hits a filtered server offset cutoff.
- **Accurate Korean Popularity Extraction:** Extracts exact integer view counts directly from KakaoPage's `service_property.view_count` (never confusing ratings, likes, or comments with views) and includes a complete Korean/English unit parser (`1만`, `2.5만`, `3.2천`, `1.5억`, `13.056 million`, commas, missing values). Missing view counts are never fabricated and are placed strictly at the bottom of rankings.
- **5-Stage Comick.dev Title Matching Engine:**
  1. **Stage 1:** Exact original Korean title or deterministic KakaoPage URL ID verification via Comick's `/comic/{slug}` `links.urls.raw`.
  2. **Stage 2:** Alternative title exact matching and KakaoPage edition-tag-stripped matching (`[19세 완전판]`, `[단행본]`, `[개정판]`, etc.).
  3. **Stage 3:** Deep Unicode NFKC / punctuation / spacing / hyphen normalization.
  4. **Stage 4:** Guarded RapidFuzz similarity scoring across all Comick multilingual titles (`md_titles`).
  5. **Stage 5:** Configurable confidence thresholds separating **Found** (`Chapters Available`, `Incomplete Coverage`, `No Chapters Available`), **Not found on Comick**, and **Uncertain - Manual Verification** (exported with similarity scores and reasons).
- **Async Performance & Polite Rate Limiting:** Built on `asyncio` + `httpx` (HTTP/2 connection pooling) with separate concurrency semaphores, per-domain token-bucket rate limiters, and dynamic Comick `x-ratelimit-remaining` / HTTP 429 cooldown handling.
- **SQLite Checkpoints & Resume:** Persistent `aiosqlite` database (WAL mode, safe single-loop async writes) saves completed pages and verified Comick matches continuously so interrupted Colab or local runs resume cleanly without losing progress.
- **Timestamped Exports:** Every run writes to a separate `executions/YYYY-MM-DD_HHMMSS/` directory (never overwriting previous runs) with UTF-8-SIG CSVs (Excel-safe Korean Unicode), optional `.xlsx` workbook, JSON metadata, integrity diagnostics, and `logs.txt`.

---

## Project Structure

```text
KakaoPage_Comick_Analyzer/
├── main.py                              # Local & remote CLI entry point
├── config.yaml                          # Configurable concurrency, retries, thresholds, paths
├── requirements.txt                     # Python dependencies
├── README.md                            # Project documentation
├── docs/
│   └── RESEARCH_FINDINGS.md             # Live KakaoPage & Comick.dev reverse-engineering report
├── notebooks/
│   └── KakaoPage_Comick_Analyzer.ipynb  # 6-cell Google Colab runner
├── scripts/
│   └── generate_notebook.py             # Reproducible nbformat notebook builder
├── src/
│   ├── pipeline.py                      # Shared end-to-end async pipeline
│   ├── core/                            # Config, structured logging, rate limiter, checkpoint, progress
│   ├── database/                        # Dataclasses & async SQLite (aiosqlite) store
│   ├── kakao/                           # BFF client, dynamic categories, pagination, parser, popularity
│   ├── comick/                          # Comick API client, cached search, 5-stage matching engine
│   ├── export/                          # Popularity ranking, UTF-8-SIG CSV/XLSX, JSON summaries
│   ├── ui/                              # Interactive terminal selector & optional Colab widgets
│   └── utils/                           # Unicode/title normalization & retry classification
└── tests/                               # Comprehensive unit & live integration tests
```

---

## Installation (Local / Remote Linux / Windows)

**Requirements:** Python 3.11+ (tested on Python 3.12).

```bash
cd KakaoPage_Comick_Analyzer
pip install -r requirements.txt
```

---

## Usage — Local & Remote Execution

### 1. Interactive Category Selection Mode (Recommended)
```bash
python main.py
```
Discovers live KakaoPage categories, opens the interactive selector (toggle by numbers or IDs, `webtoons`, `all`, `ex <nums>`, `clear`, `start`), crawls all pages, compares against Comick.dev, and saves timestamped reports to `outputs/executions/YYYY-MM-DD_HHMMSS/`.

### 2. List Live KakaoPage Categories & IDs
```bash
python main.py --list-categories
```

### 3. Non-Interactive / Headless / VPS Mode
```bash
# Crawl Webtoon Action (10:122) and Martial Arts (10:112)
python main.py --categories 10:122,10:112 --non-interactive

# Crawl ALL Webtoons (10:0) EXCEPT BL (10:119) and Romance (10:121)
python main.py --categories 10:0 --exclude 10:119,10:121 --non-interactive

# Bounded quick smoke test (first 2 pages of Webtoon Action)
python main.py --categories 10:122 --max-pages 2 --fresh

# Recheck previously discovered titles against Comick without re-crawling KakaoPage
python main.py --skip-crawl --refresh-comick

# Export combined historical CSV across all executions
python main.py --categories 10:122 --combined-history
```

---

## Usage — Google Colab (Zero Manual Uploads!)

Click the **Open in Colab** badge at the top of this README — or open directly:

https://colab.research.google.com/github/elomda357/KakaoPage_Comick_Analyzer/blob/main/notebooks/KakaoPage_Comick_Analyzer.ipynb

1. Run **Cell 1** once: authenticates Google Drive, **automatically clones/pulls the latest code directly from GitHub (`elomda357/KakaoPage_Comick_Analyzer`)**, installs dependencies, and initializes `MyDrive/KakaoPage_Comick_Analyzer/{database,logs,executions}`. You never have to upload code files manually!
2. Run **Cell 2** to fetch live KakaoPage categories and select/exclude genres interactively.
3. Run **Cell 3** to review or tune concurrency, resume/refresh options, and matching thresholds.
4. Run **Cell 4** (KakaoPage crawling), **Cell 5** (Comick.dev comparison), and **Cell 6** (popularity ranking, validation, and Google Drive export).

Results are saved automatically in:
```text
MyDrive/KakaoPage_Comick_Analyzer/
├── database/analyzer_state.db
├── logs/
└── executions/
    └── YYYY-MM-DD_HHMMSS/
        ├── execution_info.json
        ├── selected_categories.json
        ├── kakao_discovered.csv
        ├── comick_found.csv
        ├── not_found_on_comick.csv
        ├── uncertain_matches.csv
        ├── complete_ranked_results.csv
        ├── complete_ranked_results.xlsx
        ├── summary.json
        └── logs.txt
```

---

## Running Tests

```bash
# Run full unit test suite (fast, offline)
pytest -m "not live"

# Run full suite including live KakaoPage & Comick.dev integration tests
pytest
```

---

## Known Limitations & Research Notes

See [docs/RESEARCH_FINDINGS.md](docs/RESEARCH_FINDINGS.md) for the complete technical investigation report, including:
- **KakaoPage filtered subcategory deep-offset cutoff:** Filtered subcategories exceeding ~4,800–5,000 items can return a BFF cutoff payload (`list: []`, `total_count: 0`, missing `display_ad`). For Webtoons (`category_uid=10`), the analyzer automatically recovers 100% of items via KakaoPage's uncapped Webtoon ALL (`10:0`) endpoint. For very large Webnovel/Book subcategories (>5,000 items), multi-slice recovery is attempted and exact coverage/cutoff warnings are explicitly reported in `summary.json`.
- **Comick.dev scope:** Comick is a comic/manga/manhwa/manhua tracker, not a webnovel database. Titles labeled `Not found on Comick` mean the title was not found in Comick.dev's catalog — not definitive proof that no translation exists anywhere else.
- **Comick.dev rate limits:** Comick enforces ~200 requests per rolling window (`x-ratelimit-remaining`). The analyzer automatically paces requests and pauses cooperatively when remaining quota is low.

---

## Troubleshooting

- **HTTP 429 from Comick.dev:** Lower `comick.requests_per_second` (e.g. `2.0`) and `comick.search_concurrency` (e.g. `2`) in `config.yaml`. Completed matches are already saved in SQLite; simply re-run with resume enabled.
- **Colab session disconnected mid-run:** Re-run Cell 1, Cell 2 (same categories), Cell 3 (keep `Resume interrupted run` checked), and re-run Cell 4 / Cell 5. Completed pages and Comick matches are restored automatically from Google Drive's `analyzer_state.db`.
- **Korean text garbled in Excel:** Always open the exported `.csv` files (saved with UTF-8-SIG BOM) or open `complete_ranked_results.xlsx` directly.
- **Platform API schema changed:** The analyzer raises explicit `ApiSchemaChangedError` diagnostics in `logs.txt` and `summary.json` rather than silently exporting empty or corrupt results.

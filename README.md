# Multi-Platform Korean Comics Discovery & Comick Translation Coverage Analyzer

[![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/elomda357/KakaoPage_Comick_Analyzer/blob/main/notebooks/KakaoPage_Comick_Analyzer.ipynb)

A modular, extensible, fault-isolated **multi-platform Korean webtoon & comics discovery engine** that crawls multiple independent Korean platforms in parallel, preserves each platform's exact popularity metric type without conflating incompatible metrics, detects cross-platform duplicates, compares unique works against Comick.dev, and exports ranked UTF-8-SIG CSV and Excel reports into timestamped directories.

Runs identically on **Windows / Linux / macOS (Local & Remote VPS)** and **Google Colab (zero manual uploads via GitHub auto-sync)** using one shared codebase (`src/`).

---

## Supported Platforms & Live Capabilities

Adding a new platform requires only implementing a `PlatformConnector` subclass under `src/platforms/<platform>/` and registering it in `PlatformRegistry` — no core application rewrite needed.

| Platform ID | Platform | Live Status | Popularity Metric Type (Strictly Preserved) | Notes |
|---|---|---|---|---|
| `kakao_page` | KakaoPage (카카오페이지) | Live (`HTTP 200` JSON) | `kakao_views` (exact integer views) | 25 dynamic categories; uncapped `10:0` fallback recovers 100% of Webtoons. |
| `naver_webtoon` | Naver Webtoon (네이버 웹툰) | Live (`HTTP 200` JSON) | `naver_favorite_count` (`관심수`) or `naver_popularity_rank` | 10 genres + Weekday + Finished. Never mislabels Naver's `viewCount=0` as views. |
| `naver_series` | Naver Series (네이버 시리즈) | Live (`HTTP 200` HTML) | `naver_series_sales_rank` (+ optional `naver_series_downloads`) | Dynamic Comic & Novel genres with sales-order ranking & star ratings. |
| `kakao_webtoon` | Kakao Webtoon (카카오웹툰) | Migrated Hub Live (`bff-page`) | `kakao_webtoon_views` (exact integer views) | Standalone `webtoon.kakao.com` terminated 2026-11-09 (`510 SERVICE_TERMINATED`); connector crawls official migrated `카카오웹툰` hub collections. |
| `mrblue` | MrBlue (미스터블루) | Live (`HTTP 200` HTML) | `mrblue_views` (Korean abbreviated views parsed to int) | Dynamic Webtoon & Comic genres with full pagination & completion tags. |
| `ridi` | RIDI (리디북스) | Cloudflare-Gated (`HTTP 403`) | `ridi_review_count` / `ridi_bestseller_rank` | Detects Cloudflare HTTP 403 honestly without bypassing; other enabled platforms continue uninterrupted. |

See [docs/RESEARCH_FINDINGS.md](docs/RESEARCH_FINDINGS.md) for complete endpoint and limitation documentation.

---

## Architecture

```text
KakaoPage_Comick_Analyzer/
├── main.py                              # Multi-platform CLI & interactive terminal selector
├── config.yaml                          # Per-platform concurrency, rate limits, thresholds
├── requirements.txt                     # Python dependencies
├── notebooks/
│   └── KakaoPage_Comick_Analyzer.ipynb  # 6-cell GitHub-linked Google Colab notebook
├── scripts/
│   └── generate_notebook.py             # Reproducible nbformat generator
├── src/
│   ├── multi_pipeline.py                # Fault-isolated parallel multi-platform orchestrator
│   ├── pipeline.py                      # Legacy single-platform KakaoPage pipeline
│   ├── platforms/
│   │   ├── __init__.py                  # Extensible PlatformRegistry
│   │   ├── base.py                      # PlatformConnector ABC & category selection resolver
│   │   ├── kakao_page/connector.py
│   │   ├── naver_webtoon/connector.py
│   │   ├── naver_series/connector.py
│   │   ├── kakao_webtoon/connector.py
│   │   ├── mrblue/connector.py
│   │   └── ridi/connector.py
│   ├── matching/deduplicator.py         # Cross-platform duplicate detection & unified work_id
│   ├── comick/                          # Comick.dev client, 5-stage matching, normalized-title cache
│   ├── database/                        # Unified multi-platform async SQLite (aiosqlite + WAL)
│   ├── export/                          # Metric-safe per-platform & combined CSV/XLSX/JSON exporters
│   ├── ui/                              # Terminal & Colab interactive multi-platform widgets
│   └── utils/                           # Normalization, Korean edition-tag stripping, retries
└── tests/                               # Unit & live integration test suites
```

---

## Quick Start — Local / VPS CLI

```bash
cd KakaoPage_Comick_Analyzer
pip install -r requirements.txt

# 1. Interactive multi-platform category selector
python main.py

# 2. Check live availability & capabilities across all 6 platforms
python main.py --list-platforms

# 3. List live dynamically discovered categories across platforms
python main.py --platforms kakao_page,naver_webtoon,mrblue --list-categories

# 4. Run parallel multi-platform discovery & Comick comparison (non-interactive)
python main.py \
  --platforms kakao_page,naver_webtoon,naver_series,kakao_webtoon,mrblue,ridi \
  --categories "kakao_page::10:122,naver_webtoon::genre:ACTION,naver_series::comic:88,mrblue::webtoon:action" \
  --exclude "kakao_page::10:119" \
  --non-interactive

# 5. Bounded quick smoke test (1 page per category)
python main.py --platforms kakao_page,naver_webtoon,mrblue --all --max-pages 1 --fresh --non-interactive
```

---

## Quick Start — Google Colab (Zero Manual Uploads)

Open directly in Google Colab:

https://colab.research.google.com/github/elomda357/KakaoPage_Comick_Analyzer/blob/main/notebooks/KakaoPage_Comick_Analyzer.ipynb

1. **Cell 1:** Mounts Google Drive once and automatically clones/pulls the latest code from GitHub (`elomda357/KakaoPage_Comick_Analyzer`).
2. **Cell 2:** Probes live availability across all 6 platforms and displays the tabbed multi-platform category selector.
3. **Cell 3:** Configure per-platform concurrency, Naver `favoriteCount` enrichment, resume/refresh options, and Comick thresholds.
4. **Cell 4:** Runs all enabled platform crawlers in parallel with fault isolation and SQLite checkpoints.
5. **Cell 5:** Runs cross-platform duplicate detection and deduplicated Comick.dev comparison.
6. **Cell 6:** Exports all per-platform and combined UTF-8-SIG CSVs, `.xlsx`, `platform_availability_report.json`, and `summary.json` to `MyDrive/KakaoPage_Comick_Analyzer/executions/YYYY-MM-DD_HHMMSS/`.

---

## Generated Execution Reports

Every execution writes to a unique timestamped folder `executions/YYYY-MM-DD_HHMMSS/`:

- `all_platform_titles.csv` — Combined discovery report preserving each listing's source platform, native popularity metric type/raw/numeric, platform rank, within-platform percentile, unified `work_id`, and Comick match.
- Per-platform ranked CSVs (**generated only for enabled platforms**): `kakao_titles.csv`, `naver_webtoon_titles.csv`, `naver_series_titles.csv`, `ridi_titles.csv`, `kakao_webtoon_titles.csv`, `mrblue_titles.csv`.
- `not_found_on_comick.csv` — Primary discovery list of titles not found on Comick.dev.
- `comick_found.csv` — Matched titles with Comick URLs, confidence scores, chapters, and coverage detail.
- `uncertain_matches.csv` — Comick manual review queue.
- `cross_platform_duplicates.csv` — Confirmed and uncertain cross-platform duplicate work pairs (preserving every source listing).
- `complete_ranked_results.xlsx` — Multi-sheet Excel workbook.
- `platform_availability_report.json`, `execution_info.json`, `selected_categories.json`, `summary.json`, `logs.txt`.

---

## Testing

```bash
# Fast offline unit tests
pytest -m "not live" -v

# Full suite including live multi-platform & Comick.dev tests
pytest -v
```

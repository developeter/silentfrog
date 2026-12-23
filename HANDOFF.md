# Silentfrog — Handoff

Last updated: 2026-12-23

**Start here.** This is the entry point for a new session: what shipped, where
we are, what's next. Read this first, then the linked sources for depth — the
durable detail lives there, not here.

- **Contract & map:** [`AGENTS.md`](AGENTS.md) (operating rules) · [`CLAUDE.md`](CLAUDE.md) (repo map, key dirs) · [`docs/PLAYBOOKS.md`](docs/PLAYBOOKS.md) (mechanical recipes — read the matching one BEFORE adding a check / payload key / opt-in feature / dependency / audit issue, or touching GUI styling)
- **Roadmaps (three, related — see "How the roadmaps fit" below):** [`PLAN.md`](PLAN.md) (product direction, M0–M9) · [`docs/v2_beat_screaming_frog_roadmap.md`](docs/v2_beat_screaming_frog_roadmap.md) (the V1–V20 build, complete) · [`docs/v3_roadmap.md`](docs/v3_roadmap.md) (post-v2 gap analysis — the ACTIVE track). Per-task scratch plans (if any) under `.claude/plans/`.
- **Install / security:** [`docs/INSTALL.md`](docs/INSTALL.md) · [`bootstrap/README.md`](bootstrap/README.md) · [`SECURITY.md`](SECURITY.md) · [`README.md`](README.md)

## Where we are (2026-09-10)

- **v2.0 roadmap V1..V20 and the v3 gap catalogue G1..G15: both shipped**
  (see "v2.0 status" / "v3" below). **H0–H7 hardening gate: landed.**
- **v2.0 release roadmap (`docs/v2_0_release_roadmap.md`) — R1–R5.** A
  four-scope audit found that "shipped" for V1, V16, and V7 meant working,
  tested code with **no GUI path to reach it** (V7's own check text pointed
  users at a "Connect Google Search Console" menu that didn't exist). R1–R4
  closed those gaps; R5 shipped the 2.0.0 release itself:
  - **R1** ✅ — V1 stealth toggle + V16 robots simulator exposed in
    Settings → Advanced.
  - **R2** ✅ — the V7 Google OAuth connect flow made reachable (pure layer:
    `integrations/google/config.py` + `connect.py`).
  - **R3** ✅ — the "Connect Google…" Settings dialog (BYO
    `client_secret.json`) built on top of R2.
  - **R4** ✅ — server-log analysis (M6) got a GUI window (`log_gui.py`);
    was CLI-only before.
  - **R5** ✅ — version bumped to `2.0.0`; the orphaned update-signing key
    unpinned (`PINNED_PUBLIC_KEY = ""`, no private half was ever held for
    it); CHANGELOG/README brought current with everything above plus the
    previously-undocumented Topic map / redirect mapping / accessibility
    audit / log analytics / llms.txt / AI citation SoV features; bootstrap
    installers now track published `v*` releases with a `dev` fallback;
    `docs/RELEASING.md` added for when a real signing key exists.
    **Tagging and pushing `v2.0.0` is a separate, deliberate step — not
    done as part of any PR.**
- All R1–R5 work is committed on `feature/v2.0`; confirm
  `origin/feature/v2.0` is in sync before treating it as pushed.
- **In-app auto-update does not work yet even after 2.0.0**: no key is
  pinned, so `Help → Check for Updates…` fails closed by design until a
  maintainer signs a published release (`docs/RELEASING.md`).

## Addendum 2026-09-11 — release candidate hardened, tag still pending

Everything below is committed locally on `feature/v2.0`; **nothing is
pushed and `v2.0.0` is not tagged** (the user owns that step).

- `5e63bc2` Site Crawl readiness audit: 20 reproduced findings fixed
  (`docs/site_crawl_2_0_readiness.md` has the full list, the refuted ones,
  and 89 confirmed-working checks).
- `c3f45dd` user-reported fixes: `run_silentfrog.bat` launches detached (no
  console); every QComboBox shows its arrow again (SVG assets in theme.py);
  Performance tab lists heaviest resources + third-party hosts; Semrush
  key/enable/max-calls live in a pure `integrations/semrush/config.py` the
  crawler reads (env still wins), mirroring `integrations/google/config.py`.
- `9b50083` all non-blocking audit items closed. Load-bearing shape: the
  Site Crawl worker emits on a parentless `_CrawlSignalBridge`, never on
  the window, so close-during-crawl cannot raise; Site Crawl / Log windows
  are `WA_DeleteOnClose`. A process-wide `threading.excepthook` was tried
  and rejected — never mask, detach instead.
- `13a6ba9` `keyring` is a base dependency (user decision: keys optional,
  but storable on a stock install). The `semrush` extra no longer exists.

**Open decision (user's):** ship a maintainer-owned Google OAuth client
("app badge": user registers the app once at Google, end users just click
Connect and log into *their own* account — no data ever passes through the
maintainer) vs. today's bring-your-own `client_secret.json`. Option A needs
the user to create the Desktop-app client in Google Cloud and hand over its
client id/secret; the consent screen must be *In production* (Testing
tokens expire after 7 days) and Google shows "unverified app" until a free
verification form is submitted.

**Before tagging:** reinstall with the app closed (About must show 2.0.0,
keyring now present); one real crawl against a real site (the audit used
only local fixtures); a real BYO Google round-trip if BYO stays.

## Addendum 2026-10-09 — pre-tag fixes landed (11 commits), tag still pending

All local on `feature/v2.0` on top of `6a3a005`; **nothing is pushed and
`v2.0.0` is not tagged**. Every commit passed the full doctor 7/7; the
HIGH-risk ones were adversarially reviewed (Opus) before commit.

- `643fdd4` **installer bundles the desktop extras** (`geo-render` + Chromium,
  `google`, `charts`; `--extras none|…` to change; `stealth`/`embeddings` stay
  opt-in). Root cause of "most GEO checkboxes are greyed out": the source
  installer never installed any extra. Site Crawl settings now switch to Deep
  when a rendering check is ticked and warn when the profile is lowered.
- `42ee2b7` **built-in Google OAuth app** (`integrations/google/app_client.py`,
  env override `SILENTFROG_GOOGLE_CLIENT_ID/SECRET`), BYO `client_secret.json`
  still wins when given; "unverified app" guidance in the dialog, README,
  SECURITY.md, RELEASING.md. **The placeholders are still EMPTY** — paste the
  Desktop-app client id/secret before tagging (RELEASING.md §1.0).
- `add2881` **"Export for AI analysis" is a full evidence dossier** (page +
  crawl), not the old warning-only table.
- `21236fb` **AI review works without Ollama**: provider picker (Gemini free
  tier recommended, OpenAI, Anthropic, Ollama), keys in keyring
  `silentfrog-ai-engines`, real error reasons, `_JobHolder`+QTimer result
  dialog (`ai_review_dialog.py`), CLI `--provider/--model`.
- `4112ad5`/`84be8a4` installer window stays open with a summary; `.bat`
  launchers written CRLF (`*.bat eol=crlf`); uninstaller no longer deletes its
  running `.bat`; two tests made hermetic w.r.t. installed extras.
- **Settings reachability audit** (`docs/settings_reachability_audit.md`,
  37 confirmed defects — user: "ticked everything, see nothing"):
  `d6163f4` headers/cookies scoped to the audited origin (credential leak to
  third-party probe targets — D1); `283b798` opt-in checks persisted via
  QSettings `crawl/opt_in` and shared by both windows (TLS/SSRF opt-outs,
  headers, cookies, crawl speed are never stored), active-checks label on
  both windows + results page, `CrawlHistoryRun.settings_summary` (add-only),
  Trust > Tech & extraction tab + Excel sheets; `8a7a1b9`
  `AiVisibilityCheck.measured` (add-only, score byte-identical), grey badge
  for unmeasured groups, axe with `bypass_csp`, SSRF/TLS failure messages
  name the Settings box; `d15e2de` "Use AI share of voice" checkbox
  (`integrations/ai_engines/config.py`), Semrush/Google say why they have no
  data, concurrent paid calls deduped, robots tester + image analysis honour
  Crawl settings, per-bot render flags WAF blocks, no favicon lookup on
  private-network audits. Deferred by plan: collecting lab Core Web Vitals.
- `82999d2` `test_crawl_delay_respected` deflaked (frozen clock); F1 tests
  revert-proven.

**Operational notes:** the dev `.venv` doubles as Poetry's environment — update
it with `install_silentfrog.bat` (never the `reinstall`/`--recreate-venv`
scripts, they drop the dev tools). The app runs the site-packages copy: after
source edits, `pip install --no-deps --upgrade .` with the app closed.
**Before tagging:** paste the Google client id/secret; user's manual checks
(About 2.0.0, Settings, real Site Crawl, Gemini AI review, Google round-trip);
then tag per `docs/RELEASING.md`.

## Addendum 2026-12-23 — accuracy and clarity pass (12 commits)

An autonomous overnight session, committed locally on `feature/v2.0` on top of
`e76bc17`, one commit per theme; **nothing is pushed**. The user-facing list is
the first section of `CHANGELOG.md`; what matters when working on the code:

- **`extruct` and `html5lib` are gone.** `markup_items.py` reads microdata and
  RDFa into the same nested shape as JSON-LD. Do not bring extruct back: 0.16
  cannot import with the locked lxml and 0.18 flattens RDFa.
- **`schema_rules.py` is the only place for Google's requirements.** Required
  means error, recommended means note. Re-read Google's guides before editing it.
- **Shared, Qt-free helpers** keep GUI, Excel and exports in agreement:
  `issue_model.py`, `issue_titles.py`, `site_issues.py` (cross-page issues),
  `link_status.py` (broken vs refused), `meta_table.py`, `serp_width.py`,
  `serp_audit_view.py`, `heading_outline.py`, `wording.py` (word counts in any
  script), `web_hosts.py`, `page_decoding.py`, `image_diagnostics.size_in_bytes`,
  `hreflang_codes.py`, `pagination.py` (pages of one list may share a title).
- **`issue_id` drives titles, history and trends.** New ids make the first diff
  against an older scan show many "new" and "fixed" issues; that is expected.
- **Bots:** `AiAuditAgent.training_only` decides Info vs Critical when blocked.
  The matrix still has 19 agents, pinned by a parity test with `bot_render.py`.
- **Crawl-delay:** `affordable_probes` limits the link checks of a page, and
  separately its hreflang checks, to 30 s of paced probes per host;
  `remember_page_fetch` saves the extra HEAD on the page itself.
- **Anti-bot pages:** `bot_challenge.py` raises `BotChallengeError` before any
  parsing, so a site crawl lists such pages as failed. Add a marker only when it
  appears in the interstitial and not in the vendor's tag on ordinary pages.
- **Weight limits** in `perf_metrics.py` come from the Web Almanac 2025 percentiles;
  update them together with the "typical" values shown as evidence.
- **`_RESTATED_BY`** in `audit_issues.py` maps a broad finding to the specific ones
  that make it redundant. A new broad check should be added there.
- Site Crawl pace is unchanged: 5 pages per second per host is the politeness
  floor, well below what the CPU can parse.

## How the roadmaps fit (avoid confusion)

- **`PLAN.md`** = the product north star (M0–M9: issue model → recap → export →
  history → GSC → logs → AI → remote sync → future integrations). Direction and
  privacy policy; not a live build queue.
- **`docs/v2_beat_screaming_frog_roadmap.md`** = the executed V1–V20 build that
  delivered most of PLAN.md's milestones plus the GEO moat. Historical now.
- **`docs/v3_roadmap.md`** = the CURRENT execution track: gaps vs Screaming
  Frog / Sitebulb / Ahrefs / GEO tools, ranked, with a must/nice verdict.
- ⚠️ **Naming collision:** PLAN.md's "M8" is *Remote Sync*; v3's "M8" is *JS
  link crawl*. They are unrelated — disambiguate by which doc you're reading.

## Working rules

- Reply in English unless asked otherwise.
- Keep changes small, typed, covered by focused tests. Don't revert unrelated
  edits already in the working tree.
- Before closing non-trivial work: `poetry run python tools/doctor.py --quick`
  → focused tests → full `poetry run python tools/doctor.py`.
- Python 3.12 is the tested baseline. Keep installer/launcher entrypoints aligned
  when startup behaviour changes (AGENTS.md §6).

## Git & release

- **Active branch `feature/v2.0`** (the v2.0 build). `dev` holds shipped v1.1.
- Remote is pinned to GitHub account **`developeter`** via a repo-local credential
  helper. Before pushing, confirm `git config --local user.email` is
  `developeter.apps@gmail.com`.
- **Push runs a pre-push gate** (full `doctor` + quality gates: poetry lock-check,
  dependency-policy, ruff, mypy allowlist, pytest+coverage). It can take several
  minutes — that's the gate, not an auth hang; allow ≥5 min.

## v2.0 status

Goal: crawl whole sites (verified to **100k URLs**; ~1M is a post-gate goal, not
yet a supported scale) with parity-plus vs Screaming Frog / Sitebulb, led by
prioritized issues + evidence, local-first.

- **Shipped:** V1 fetcher · V2 streaming SQLite store · V3 hybrid spider · V4
  render pool · V5 LLM export · V6 custom extraction · V7 GSC+GA4 · V8 crawl diff ·
  V9 link graph · V11 ai.json/llms.txt · V13 log + crawl-budget · V14 Lighthouse +
  Rich Results · V15 tech stack · V16 robots simulator · V17 Semrush.
- **H0–H7 hardening gate — landed.** Lossless payload round-trip; `CrawlRunRef` +
  run-bound repository (SQLite prod / in-memory tests); bounded-memory SQL paging
  with a 100k perf gate; resumable SQLite frontier + unified robots; `AuditProfile`
  (Lightweight/Standard/Deep) gating network cost only; source-first coverage +
  per-module mypy allowlist + dependency-policy gate; evidence taxonomy
  (`docs/RESEARCH_CITATIONS.md`); TLS/SSRF on by default + minisign-signed updater.
  (Detail: the H-plan in `.claude/plans/` + the roadmap.)
- **V19 GUI redesign — Stage A: shipped.** The ~18 flat audit tabs are regrouped
  into a top-level **Recap** + five buckets (**Indexability · Content · Speed ·
  Trust · AI/GEO**) via one shared `tab_buckets` builder reused by the Single Page
  window and the Site Crawl detail dialog (tab widgets/wiring unchanged; recap rows
  navigate to the right bucket + sub-tab). Optional **`[charts]`** (PyQtGraph)
  distribution charts on the Site Crawl results screen, fed by read-only repository
  aggregates, with a pure-Qt text fallback when the extra is absent. Stage B
  (premium UI / QML) is out of scope for v2.0.
- **V10 — shipped.** Per-bot SSR rendering: 19 bot user-agents rendered through
  the V4 pool (now hardened against launch failures), per-bot cells in the Bot
  Matrix SSR column, `access_bot_render` check. Off by default (Crawl Settings),
  needs Playwright + DEEP profile.
- **V20 — shipped.** Topic embeddings (local MiniLM title/body coherence, extra
  **`[embeddings]`**, opt-in checkbox) + brand-mention time-series (Brave +
  Common Crawl reuse, local per-host JSON series, `SILENTFROG_BRAND_MENTIONS_ENABLE`).
  Three checks, emitted only when measured. **Roadmap V1..V20 complete.**
  **Dropped:** V12 (Common Crawl backlinks — dropped in favour of the V17
  Semrush integration; never built); V18 (MCP server — superseded by G6's
  hand-rolled `mcp_server.py` instead of a separate `mcp` extra).

## v3 — post-v2.0 (gap analysis: `docs/v3_roadmap.md`)

Shipped:
- **Prioritized hints engine (G1):** `hints.py` groups per-URL `AuditIssue`s by
  type into severity-ranked `Hint`s with a prevalence count; the Site Crawl
  recap now reads "Missing meta description — 142 of 900 pages" instead of a
  flat per-URL list. Site-wide "blocked from AI search" (G12) falls out of this
  for free (AI-access checks already flow into `ai_geo.*` issues).
- **JS-rendered link crawl (M8):** opt-in `render_js` unions JS-rendered DOM
  links into `payload.links` so the spider follows SPA/React/Vue routes. Off by
  default; needs Playwright + DEEP.
- **Reopenable past scans:** crawl SQLite stores are now retained (rolling prune,
  10 newest); "View past scans" → **Open scan** reloads the SQL-paged results
  table with full per-page detail. History records `db_path`/`store_run_id`.
- **Multi-URL Dashboard retired:** Site Crawl URL-list mode covers it; its
  GEO-Score-per-URL view moved to a sortable **GEO** column in the results table.
- **Lighthouse fix:** the button silently no-op'd (anonymous PSI quota is
  permanently 429, swallowed at three layers). Failures now surface a dialog
  with the `SILENTFROG_PSI_API_KEY` remedy; the "Not run" hint row always shows.
- **GUI design-token pass:** one QSS template + per-theme tokens (light mode was
  visibly broken); zebra/gridless tables, underline tabs, styled inputs.
- **M6 debt paid (PLAN.md numbering):** CLI log analysis now feeds the shared
  issue model, the two log parsers (`logs/` crawl-budget path vs
  `log_analysis.py`) are unified on `logs.parsers`, and — as of the v2.0
  release roadmap's R4 — a GUI window (`log_gui.py`, a 4th home-screen
  button) opens the same engine `silentfrog-cli logs` uses. M6 is fully
  closed; only M8 remote sync (a different milestone) stays unwired.
- **Health score + issue trends (G2):** `crawl_trends.py` derives, per site,
  the health-score series and per-issue count chains across stored history
  runs (window 12, top 8 issues, signed deltas); the past-scans dialog grows
  a Trends panel (series chart via the `[charts]` triad with pure-Qt text
  fallback). Reads the JSON history only — no schema change, no new score.

- **AI citation share-of-voice (G3):** `integrations/ai_engines/` samples a
  small prompt set against OpenAI/Perplexity/Gemini via plain REST (no
  SDKs), scores brand mentions / domain citations / lexicon sentiment, and
  keeps a local per-host JSON series. Strictly BYO-key opt-in
  (`SILENTFROG_AI_SOV_ENABLE=1` + keys in Settings), sampled once per host
  per session; results surface as "AI Share of Voice" `ok` rows + a GEO
  checks badge group. (The fabricated `ai_citations_perplexity` proxy was
  retired on 2026-07-21 in favour of the real `sov_perplexity` signal.)

- **Accessibility audit (G4):** vendored axe-core 4.10.3 (MPL-2.0,
  `_vendor/axe.min.js` + license, pinned + sha-recorded) runs in the rendered
  page via the render pool's new `inject_js`/`evaluate_js` seam. Opt-in
  `accessibility_audit` flag + DEEP profile + Playwright; violations become
  `accessibility.*` issues (critical→critical, serious→warning,
  moderate/minor→info) feeding recap/hints, plus an Accessibility tab (Trust
  bucket, both surfaces) and an "Accessibility actions" Excel sheet.

- **Topic map (G5):** the force-directed link graph already shipped in V9;
  G5 adds the content-cluster map. Measured pages now retain their rounded
  MiniLM document vector inside `topic_embeddings` (opt-in flag only);
  `content_clusters.py` clusters via KMeans+PCA (sklearn rides the locked
  `[embeddings]` extra — zero dependency changes); a "Topic map" button opens
  a cluster-colored scatter dialog (click → page detail). Store collection is
  bounded both ways: 2000 vectored pages, 5000 scanned rows.

- **MCP server (G6, the revived V18):** `silentfrog-mcp serve` — a hand-rolled
  stdlib JSON-RPC/stdio MCP server (`mcp_server.py`, zero new deps). Tools:
  `audit_page` (headless single-page audit, STANDARD profile default,
  TLS/SSRF guards inherited, integrations stay env-gated off), `list_crawls`,
  `get_crawl_summary` (history + hints + trend reuse). Claude Desktop config
  example in README §MCP server.

- **Client-ready HTML report (G8):** `exporters/html_report.py` builds one
  self-contained HTML (inline CSS from the light theme tokens, hand-rolled
  SVG charts, @media print, every crawl-derived string escaped): summary,
  top hints, GEO distribution, status/indexability, worst pages, and a
  health trend (labeled lower-is-better) when ≥2 history runs exist.
  "Export HTML report" button; single crawl stream via the new
  `audit_issues.issues_for_results` (the Excel double-stream was not copied).

- **Scheduled crawls + alert digest (G9):** one-shot `silentfrog-cli crawl`
  runs a headless store-backed site crawl, saves it to crawl history (the
  GUI's "View past scans" reopens it), prints a history-diff digest, and with
  `--digest` delivers it via webhook (`SILENTFROG_ALERT_WEBHOOK_URL`) and/or
  stdlib SMTP (`SILENTFROG_SMTP_*`, password keyring-first). Scheduling is
  the OS's job (Task Scheduler/cron — README has examples); no daemon, zero
  new deps. `--out-report` also writes the G8 HTML report.

- **AI-agent log analytics (G11):** the log bot taxonomy grew 20→48
  signatures (30 AI-class, with vendor + kind metadata and a
  specificity-ordering guard test); `CrawlBudgetReport` gains an
  `ai_agents` section (per-bot requests/blocked, AI share of bot traffic);
  `log_analysis` emits additive AI findings (`logs.ai_agent_blocked`/
  `_redirected` warnings, `_no_activity` info per §1.5); the CLI logs
  summary reports AI-agent traffic. The GUI log window (R4, `log_gui.py`)
  surfaces the same findings interactively — see "M6 debt paid" above.

- **llms.txt generator/validator (G10):** validator = new
  `access_llms_txt_conformance` check on widened (add-only) discovery
  parsing — present-but-malformed warns naming the gaps, absent stays
  silent, pre-widening blobs are skipped; generator =
  `exporters/llms_txt.py` builds a path-sectioned, sanitized, capped
  llms.txt from indexable crawled pages ("Generate llms.txt" button +
  `--out-llms-txt` on the crawl command).

- **Custom AI prompts (G7, completes PLAN.md's M7):**
  `ai_review_providers.py` gives the AiReviewClient seam real plain-REST
  clients — local Ollama by default (no key), OpenAI/Anthropic BYO key
  (`SILENTFROG_AI_*` env or `secrets.local.json`; also
  `SILENTFROG_ANTHROPIC_API_KEY`/`SILENTFROG_OLLAMA_URL`). Evidence-bound
  prompt + optional user question; on-demand "AI review" button in the
  Single Page window (click = consent, Lighthouse doctrine) and
  `silentfrog-cli review <url> [--prompt ...]`. Settings-dialog key UI:
  later-scope.

- **Semantic redirect mapping (G13):** `redirect_mapping.py` (pure) matches
  previous-crawl pages that are gone in the current crawl (missing/404/410)
  to current indexable pages — cosine on stored topic vectors when both
  sides have them, stdlib difflib on path+title otherwise. "Map redirects"
  button (enabled with a previous report, like Compare) + CSV export whose
  `old_url,new_url` shape feeds the existing Redirect checker.

- **Uncrawlable link detection (G14):** always-on parse-time
  `pseudo_links` payload group — `<a>` without href, bare `#`,
  `javascript:` hrefs (case-insensitive), non-anchor onclick elements,
  `role="link"` outside `<a>` — with capped samples; one
  `links.uncrawlable` warning issue when any are found. Real links and
  in-page `#fragment` anchors are never flagged.

- **Text-glitch detection (G15, honest zero-dep scope):** language-agnostic
  detector in `content_quality` (consecutive duplicate words, doubled
  punctuation — ellipsis-safe, space-before-punctuation; French declared
  pages skipped like the readability guard) riding the typed
  `ContentQuality` dataclass add-only; `content.text_glitches` warning at
  ≥3 findings. True dictionary spellcheck stays later-scope (P4 decision).

**THE v3 ROADMAP IS COMPLETE (2026-07-30):** every G-item shipped, retired,
or delivered via another. Remaining pools if work resumes: the unnumbered
nice-to-haves (WARC export · crawl segments · sitemap generation), the
"Deliberately out" policy list (unchanged), PLAN.md's remaining foundations
(M5 GSC full deliverable · M8 remote-sync OAuth/UI, still unwired — see
`remote_sync.py` · M9 future integrations — M6 closed, see "M6 debt paid"
above), V19 Stage B (QML), and the ~1M-URL scale goal (100k verified).

**Invariants (hold on every change):** §1.5 myth rule (absent not-required signal
→ info, never warning/critical); add-only `CrawlPayload` keys; new
Settings/integrations default OFF; zero new **base** deps — heavy deps go behind
extras (`[stealth] [google] [charts]` …); the code-shape baseline never
grows.

## Running & testing

- Gate: `poetry run python tools/doctor.py --quick` · full: drop `--quick`.
- Tests: `poetry run pytest -q` · GUI smoke render:
  `poetry run python tools/smoke_render_tabs.py tmp_smoke_render`.
- Launch: `poetry run silentfrog`.
- **Non-editable install quirk:** `tests/conftest.py` prepends `src/`, so tests
  exercise the working tree — but the *app* runs the copy in
  `.venv/Lib/site-packages/silentfrog`. After editing source **while the GUI is
  open**, re-sync with
  `cp -r src/silentfrog/* .venv/Lib/site-packages/silentfrog/` (a normal
  `pip install --no-deps --upgrade .` rolls back while `silentfrog.exe` is locked).
  With the app closed, a plain pip reinstall works.

## Install / update (summary — full detail in docs/INSTALL.md, bootstrap/README.md, README §2/§6)

Three layers: **bootstrap** one-click installers (`bootstrap/Get-Silentfrog.*`,
tracking the latest published `v*` GitHub Release with a `dev`-branch fallback
while none exists) → **in-app updater** (Help → Check for Updates…; installs
only a **minisign-signed** Release, verified against the pinned key in
`src/silentfrog/update_trust.py`, **fail-closed**; dev clones are routed to
`git pull`) → **source installer** (`install_silentfrog.py`). **Known gap:**
`PINNED_PUBLIC_KEY` is `""` as of 2.0.0 (R5 unpinned an orphaned key with no
known private half), so the in-app updater refuses every update until a
maintainer signs a published release — see `docs/RELEASING.md`. The
first-install bootstrap also fetches source over HTTPS but is **not yet
signature-verified** — tracked in `SECURITY.md`.

## Integrations & secrets (all OFF by default; keys in OS keychain / env, never in the repo)

No integration runs on a stock audit.

- **Semrush (V17):** key via Settings → keyring `silentfrog-semrush` (or env
  `SILENTFROG_SEMRUSH_API_KEY`); enrichment needs `SILENTFROG_SEMRUSH_ENABLE=1`
  (daily cap via spinbox / `SILENTFROG_SEMRUSH_MAX_CALLS`).
- **Lighthouse (V14):** the "Run Lighthouse" button is on-demand only — clicking
  is the consent, no enable gate. Optional `SILENTFROG_PSI_API_KEY` lifts the PSI
  rate limit. (The separate background CrUX collection still uses
  `SILENTFROG_PSI_ENABLE`, intentionally.)
- **GSC + GA4 (V7):** Settings → "Connect Google…" (R3 dialog, BYO
  `client_secret.json`, `silentfrog[google]` extra) is the discoverable path;
  headless/CI use sets `SILENTFROG_GOOGLE_ENABLE=1` +
  `SILENTFROG_GSC_SITE_URL`/`SILENTFROG_GA4_PROPERTY_ID` instead. Either way
  tokens land in keyring `silentfrog-google` via the R2 OAuth loopback flow.
  Rich Results is schema-derived for free; it upgrades to Google's verdict
  only when GSC is connected.
- **AI share of voice (v3 G3):** BYO keys via Settings → AI share of voice
  (BYO keys) → keyring `silentfrog-ai-engines` (or env
  `SILENTFROG_OPENAI_API_KEY` / `SILENTFROG_PERPLEXITY_API_KEY` /
  `SILENTFROG_GEMINI_API_KEY`); sampling needs `SILENTFROG_AI_SOV_ENABLE=1`
  (optional `SILENTFROG_AI_SOV_PROMPTS`, `SILENTFROG_AI_SOV_MAX_PROMPTS`,
  `SILENTFROG_AI_SOV_COMPETITORS`).

Never commit keys, tokens, crawl history, or exports. `.env*`,
`secrets.local.json`, `*.secrets.json` are git-ignored; full policy in `SECURITY.md`.

## Cautions

- Don't add code-shape baseline exceptions or weaken the guards — refactor instead.
- Avoid broad refactors while adding features; keep GUI changes cross-platform
  (macOS sizing especially).
- Integrations must never run automatically; external-API tests use mocks by default.

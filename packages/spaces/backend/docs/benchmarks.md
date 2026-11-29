# Benchmarks

The Space measures nothing. A **benchmark** — a separate service
(`packages/benchmark`) — builds questions from an endpoint's own index, asks
them and grades the answers. The Space configures it, starts runs and shows
the results. Results stay inside the Space.

The benchmark is off by default. `SYFT_BENCHMARK_ENABLED=true` turns it on:
the `/api/v1/benchmarks/*` routes are served and the frontend shows its pages
(`GET /api/v1/settings/features`). Off, neither exists; the benchmark tables
are still created, so turning it on needs no migration.

```mermaid
sequenceDiagram
    participant U as Owner (browser)
    participant S as Syft Space
    participant B as Benchmark
    U->>S: settings, Run benchmark
    S->>B: PUT /targets/{slug}, POST /targets/{slug}/runs
    B->>S: questions to the endpoint
    U->>S: Benchmark results
    S->>B: jobs, /console/report/* (session token)
```

## Connecting a benchmark

A Space ships with no benchmark connected. **Settings → Model access**
(`/settings/model-access`) holds the connection — name, benchmark URL, control
key; this Space's address, index host/port and container name as the
benchmark sees them — and the model providers: an address and a key for the shared default and for each role
(question writer, web check, models being tested, judges). Each address shows
whether it stays on this machine or its Docker network: for a provider role
the benchmark decides (`local` in its `/capabilities`, passed on by
`GET /connections/{id}/provider`); for the benchmark URL and this Space's
address the Space does (`GET /locality`, `locality.py`, the same rule). Saving
a benchmark URL outside this machine asks for confirmation, since the keys are
sent there.

| Route (`/api/v1/benchmarks/...`) | What it does |
| --- | --- |
| `GET/POST /connections`, `PUT/DELETE /connections/{id}` | List, connect, edit, forget a benchmark |
| `POST /connections/{id}/check` | Re-read the benchmark's health, capabilities and `/defaults` |
| `GET /connections/{id}/models`, `POST .../models/refresh` | The benchmark's model catalogue, passed through |
| `GET /locality?url=` | Whether an address stays on this machine or its Docker network (`host`, `local`) |
| `GET/PUT /connections/{id}/provider` | Provider addresses (proxied to the benchmark's `GET`/`PATCH /settings`), each role's `local` from its `/capabilities`. Only the five URL fields change; a blank one removes that override, so the benchmark's default applies |
| `PUT/DELETE /connections/{id}/provider/credentials/{name}` | One provider key: `llm_api_key`, `generator_key`, `filter_key`, `subject_key`, `judge_key`; answers that key's `key_set`, `key_updated_at` |

- **Keys** go straight to the benchmark's `PUT /credentials/{name}`, sealed
  there. The Space stores none and reads none back — only whether one is set
  and when. They are installation-wide: setting one changes the bill for every
  Space sharing that benchmark. Once the benchmark has stored or cleared a key
  the call succeeds; the key state it returns is read back from the key list,
  or taken from the operation when that read fails.
- **Index access**: the benchmark reads the endpoint's ChromaDB directly — by
  host and port, or via `docker exec` into the container when the port is 0.
  Corpus text never goes through the Space API. The collection name is
  resolved from the endpoint's dataset unless set explicitly.
- **Settings**: the endpoint's `instrument`/`probe` over the benchmark's own
  defaults; an unset field takes the default. The Space stores them as opaque
  documents and pushes them with `PUT /targets/{slug}`. `combine_periods`
  (`1h` … `24h`) is pushed with them when set; a save that omits it keeps the
  stored value.

## The endpoint's tabs

**Benchmark setup** — the setup of one endpoint: five steps (*Your articles*, *Write
questions*, *Remove what the web already knows*, *Ask the models*, *Grade the
answers*), *Run settings* (schedule, hour in UTC, stop after failures in a
row, spending cap per run, reuse identical answers, concurrency, *Stop
measuring*), and a bottom bar with **Run
benchmark** / **Stop run** and live progress. Settings are locked while a run
is in progress. A judge from the same company as a model under test is flagged,
or blocks saving and running, depending on the *Same-company rule*. *Stop
measuring* disables the target (`enabled: false`) and keeps settings and runs;
*Resume measuring* enables it again.
*Ask the models* has a web-search switch for each condition, *On its own* and
*With your data* (both on by default, so the conditions differ by the data
alone), and a cap on searches per answer (default 1; 0 — the provider's own
limit). With domains left out of search
and a search engine other than the OpenRouter plugin, the step names the tested
models whose built-in search may ignore them.

**Benchmark results** — what the runs found:

- **Runs list** (default): runs in progress with phase and step, finished runs
  filtered by date. A re-ask carries a *Re-ask* badge with its label; the
  tooltip says how many questions of how many runs it asks again. A combined
  run's *Runs* table names a re-ask in its *Trigger* column.
- A run that ended `partial` (finished, but a pass failed or something was
  not measured) carries a *With errors* badge, in the runs list and on the
  run; the run lists each failed pass: model, condition, answers recorded of
  planned, the reason in a tooltip.
- A model with failed calls carries a failure badge; an answer that was
  allowed to search the web and did not shows *Searched: no*, with the reason
  in a tooltip; one that searched more than the cap shows *Over search limit*.
- Tooltips open on hover, keyboard focus or a tap.
- **A run** (`?job=`): summary with *Download summary*
  (`.docx`); *How this run was tested* (`&screen=method`); per model under
  test (`&model=`): the model, every question and answer (`&screen=questions`),
  reliability checks (`&screen=checks`).
- **Details** switch (remembered in the browser): adds how the run was made —
  per-kind build figures, what was sent, replied and judged for each question,
  filter decisions, writer calls, and *Download Excel*.

| Route (`/api/v1/benchmarks/endpoints/{slug}...`) | What it does |
| --- | --- |
| `GET`, `PUT` | Target settings |
| `GET /window?days=` | Articles in the window |
| `POST /runs` | Start a run (202); `documents` (Space container paths) measures only those documents, with optional `document_settings` (`passages_per_document`, `control_max_share`, `top_up_passages_per_document`; see control-api.md), and is answered with the benchmark's 409 `{"detail", "active_job_id"}` while a job is queued or running; `web_search_excluded_domains` (any run) replaces the endpoint's list of domains kept out of web search, sent as the launch's instrument layer |
| `POST /reasks` | Re-ask finished runs (202): `{jobs, label?, arms?, models?, judges?, dry_run?}`; runs beside the endpoint's other jobs. `dry_run` answers 200 `{questions, answers_planned, estimated_usd, max_job_usd}`. The benchmark's 409 `{"detail", "active_job_id"}` (a re-ask is active) and 422 pass through (see control-api.md, "Re-asks") |
| `GET /jobs`, `POST /jobs/{id}/cancel` | Runs, stop one; a run launched with `documents` carries `documents` (count) and `documents_missing` (paths the index did not hold), `null` otherwise; a re-ask carries `reask`; `pass_problems` lists the failed passes of a `partial` job |
| `PATCH /console/pairs/{id}`, `POST/DELETE /console/results/{id}/verdict` | The benchmark's console, proxied |
| `GET /report/runs?from=&to=&show_combined_members=` | Runs in progress, and finished runs paged; runs a combined run holds only with `show_combined_members=true` |
| `GET /report/runs/{job}` and `/questions`, `/generated`, `/filter`, `/writing`, `/pairs?ids=`, `/pairs/{qa}`, `/questions/{qa}`, `/questions/{qa}/fragments` | One run's report, passed through with its query (`filter?generator=`) |
| `GET /console/results?qa_id=&model=&job=&prompts=` | One question's verdicts for one model; with `job`, `counted` marks the row the figures count |
| `DELETE /report/runs/{job}` | Delete a finished run and its answers; questions stay. A combined run goes alone |
| `POST /report/combined/check` | `{job_ids}`: whether the runs combine, and what differs |
| `POST /report/combined` | `{job_ids, title?}`: a combined run (201); runs that differ are the benchmark's 422 `{"detail", "differences"}` |
| `POST /report/combined/{job}/members` | `{job_ids}`: add runs to a combined run; same 422 |
| `GET /report/runs/{job}/summary.docx`, `/export.xlsx` | Downloads |
| `GET /report/retrieval-history?limit=` | The endpoint's search quality per run that measured it (`retrieval_eval`), oldest first |
| `GET`, `POST /test-sets`; `GET`, `DELETE /test-sets/{id}` | Test sets taken from this endpoint's questions: list, create (201; 409 when the name and version exist), one with its items and gold, delete (see the benchmark's control-api.md, "Test sets") |

Console and report calls are proxied: for each call the Space mints a session
token scoped to this target and calls the benchmark's `/console/*` routes with
it (see [control-api.md](../../../benchmark/docs/control-api.md)). The token
never reaches the browser.

A combined run reads several finished runs of one endpoint, measured the same
way, as one: figures recomputed from their answers, a question asked twice
counted once from the earlier run (see control-api.md, "Combined runs").

Benchmark wiring lives in `benchmark_connections` and `benchmark_targets`.

## Search quality

A Space-level page (sidebar **Search quality**, `/search-quality`, shown with
the benchmark on): one test set searched on several measured endpoints, to
choose a search configuration.

- **New comparison**: the questions — an existing test set, a new one frozen
  from an endpoint's questions (name, version, statuses, kinds, ids to leave
  out), or an imported export (.json); the endpoints, in order, the first
  being the current search; **Run**. Endpoints measured by another benchmark
  than the test set's are not offered.
- **List**: newest first, with progress and *Stop* while running, the best
  Recall@5 when done, *Delete*.
- **Report** (`/search-quality/{id}`): the conclusion (best against current,
  with the median search time); the summary (Recall@5 and MRR by answer with
  95% intervals, Recall@5 by article, search time p50/p95; current and best
  marked; index size and memory are not measured, shown as —); recall within
  k = 1…20 per endpoint, a dot at the passages it gives the model; Recall@5
  against search time; by kind (fill-ins first); how it was measured (test
  set and version, corpus, dates, metrics version, differing articles or
  settings, what was left out and what each configured cut-off would drop);
  **Download report** (.docx). *Details* adds the questions × endpoints matrix
  (a row opens what each search returned), the search profiles and
  **Download Excel**.

| Route (`/api/v1/benchmarks/...`) | What it does |
| --- | --- |
| `GET /measured-endpoints` | This Space's measured endpoints and their benchmark |
| `GET /test-sets` | Test sets from this Space's endpoints, and imported ones; no texts |
| `POST /test-sets/import?connection_id=` | `{document, name?, version?}`: 201, or 200 when the same set is there |
| `GET`, `POST /comparisons` | Comparisons touching this Space's endpoints; queue one `{test_set_id, targets, name?, notes?}` (202). Every target must be measured here, by one benchmark (422) |
| `GET /comparisons/{id}`, `/questions?returned=` | The comparison with profiles and figures; the matrix without texts |
| `POST /comparisons/{id}/cancel`, `DELETE /comparisons/{id}` | Stop (409 when finished), delete (409 while running) |
| `GET /comparisons/{id}/texts`, `/report.docx`, `/export.xlsx` | Through a console session of the comparison's first endpoint here |

Lists and figures use the benchmark's service routes and are kept to
comparisons and sets that touch this Space's endpoints; a comparison that
touches none is 404. Creating a test set from an endpoint is
`POST /endpoints/{slug}/test-sets` above.

## Search profile and file check

Two admin-key routes (not behind `SYFT_BENCHMARK_ENABLED`) tell a measurement
what it measured. They name the dataset's files, so they are never public; the
benchmark calls them with the target's Space token, as it calls `/preview`.

`GET /api/v1/endpoints/{slug}/search-profile` — the endpoint's dataset as
indexed and searched:

| Field | Holds |
| --- | --- |
| `dataset` | `id`, `name`, `type` (dtype), `vector_store` |
| `response_type` | The endpoint's `raw`, `summary` or `both`; `summary` returns no references |
| `space_version` | The `syft_space` package version |
| `index` | `embedding_model`, `embedding_dimension`, `legacy`, `collection_model`, `collection_dimension`, `chunking` (`tokenizer`, `chunk_size`, `chunk_overlap`), `hnsw` (build parameters from the collection's configuration). Resolved, legacy defaults included. `null` for Weaviate |
| `search` | `top_k_default`, `similarity_threshold_default` (a query overrides both), `ef_search`, `hybrid` (`{mode, rrf_k, weights: {vector, lexical}}`; only `mode` when `off`; `null` for Weaviate), `dataset_settings` (the config's `search`-section fields) |
| `hybrid_index` | The word index hybrid search reads (`bm25` state, `chunks`, `sparse_chunks`, `sparse_ready`); while it is not ready hybrid search runs vector-only. Not hashed |
| `filterable_fields`, `pending_index_settings` | As stored on the dataset |
| `corpus` | `documents`, `chunks`, `fingerprint`, `fingerprint_scheme`, `content_fingerprints` (`stored`, `computed`, `mixed`, `none`) |
| `fingerprint` | sha256 of the canonical JSON (sorted keys, no spaces, UTF-8) of `dataset_type`, `space_version`, `index`, `search` and `corpus` (`documents`, `chunks`, `fingerprint`) |
| `settings_fingerprint` | The same without `corpus` |

Two measurements with one `fingerprint` searched the same corpus the same way.
Identity (slug, dataset id and name), `response_type` and `filterable_fields`
are not hashed.

The corpus fingerprint (`sorted-file-names+sha256-nfkc-nows`) is sha256 of the
canonical JSON of the sorted `[file_name, content_sha256]` pairs, one per
document: the same files with the same texts hash the same whatever their
chunking, ids or paths. The profile reads every chunk's metadata, so it takes
longer on a large dataset.

`POST /api/v1/endpoints/{slug}/files/check` with `{"files": [...]}` (file
names or absolute paths, up to 2000) answers per file: `present`, `chunks` and
`content_sha256` (of the one matching document, `null` when none or several
match), and `documents` (every match: `doc_id`, `file_name`, `absolute_path`,
`chunks`, `content_sha256`, `fingerprint_source`). Weaviate datasets get `422`.

`content_sha256` uses the benchmark's scheme, `sha256-nfkc-nows`: the
document's chunk texts in `chunk_index` order, the overlap prefix cut from each
chunk after the first, a header left at the start of chunk 0 cut when the
source did not lift it into `doc_*` metadata, NFKC-normalised, all whitespace
removed. Ingest writes it into every chunk as `syft_content_sha256` with
`syft_content_scheme` (hidden metadata). Chunks ingested before that carry
none; the check computes it from their texts (`fingerprint_source:
"computed"`). Shared test vectors in `tests/fixtures/content_fingerprint_vectors.json`
(the same file in the benchmark) pin both implementations.

# The data schema

Seventeen tables in the benchmark's own Postgres (`db/models.py`, migrations in
`alembic/versions/`): four for the measurement, two for test sets, three for
search comparisons, the rest for the service.

```mermaid
erDiagram
    QA_PAIRS ||--o{ RESULTS : "was assessed"
    RUNS ||--o{ RESULTS : "contains"
    JOBS ||--o{ RUNS : "opened"
    JOBS ||--o| RUN_AGGREGATES : "cached figures"
    JOBS ||--o{ WRITER_CALLS : "dropped drafts"
    TARGETS ||--o{ JOBS : "measured by"
    PROCESSED_UNITS

    QA_PAIRS {
        string id PK
        string space
        string collection
        string cohort "the question pool of one build"
        string job_id "the launch that built it; NULL from the CLI"
        string generator "ten keys"
        string task_type "extractive-choice-abstractive-negative"
        string doc_id "provenance"
        string chunk_id "the gold answer is checked against it"
        text question
        text answer "SENSITIVE: quotes the source"
        jsonb distractors
        text context
        jsonb meta "grading, key_facts, screening, writer call, entity check, article date, gold"
        string expected_behavior "answer-abstain-correct_premise"
        string status "pending-active-rejected-retired"
        text status_note
        string status_reason "why not active"
        string model "the generator model"
        string question_hash "UNIQUE with space, generator, cohort"
    }
    PROCESSED_UNITS {
        string space PK
        string generator PK
        string unit_id PK "chunk_id or doc_id"
        string cohort PK
        string unit_kind "chunk or document"
        int pairs_made
    }
    RUNS {
        string id PK
        string space
        string endpoint
        string job_id "no FK; NULL from the CLI"
        string context_mode "closed_book-model_with_context"
        string context_source "what arm C is given"
        string profile "methodology profile"
        jsonb params "settings snapshot"
        string block "direct-denial_loop-monte_carlo"
        string model "this service's identifier"
        string model_vendor
        string model_sent_as "the name the provider was given"
        string model_provider "whose API answered"
        string model_build "the dated build behind the name"
        string judge_model "the judge of this run; owner override on a hand verdict"
    }
    RESULTS {
        string id PK
        string run_id FK
        string qa_id FK
        string endpoint_response_type "raw-summary-both"
        text answer
        string verdict "correct-abstain-hallucinate-incomplete-pending-technical-web_sourced"
        text reasoning
        string expected_behavior "copy of the label at run time"
        boolean grounded "arm C"
        boolean retrieval_hit
        int retrieval_rank
        jsonb retrieved "SENSITIVE: chunks"
        jsonb extra "block results, text metrics"
        jsonb audit "SENSITIVE: whole prompts"
        string model
        string served_by "the upstream that answered"
        string judge_model
        string judge_served_by "the upstream that graded"
    }
```

| Table | What it holds |
| --- | --- |
| `qa_pairs` | the question set |
| `processed_units` | which chunk or document each generator has processed, per cohort |
| `runs` | one pass: arm × block × model, with its settings snapshot |
| `results` | one answer and its verdict; judges and hand verdicts add rows, never rewrite |
| `targets` | nodes under test: address, endpoint, index location, `instrument` and `probe` overrides, `enabled`, `schedule`, `schedule_at`, `next_run_at`, `combine_periods` and `combine_marks` (per period, the last one combined) |
| `jobs` | launches: `state`, `phase`, `kind` (`pipeline`, `filter`, `judge`, `reask`, `combined`, `comparison`), `trigger`, progress, `params` (request, launch snapshot, cost, timing and `pass_problems`), `error` |
| `combined_members` | the leaf jobs of a combined job (`kind = combined`), many-to-many, `position` in time order; cascades from either job |
| `run_aggregates` | cached figures of one job; no row means recompute. Dropping a job's row drops those of the combined jobs holding it |
| `writer_calls` | a job's writer calls that dropped drafts or failed, one row per call (unique `(job_id, call)`): prompt, reply, the dropped drafts per kind with their reason; no FK, deleted with the job |
| `material_types` | each article's material type as a model named it, by the article's text fingerprint, with the classifier prompt `version`; a cache, no FK ([02-generation.md](02-generation.md#the-pipeline)) |
| `installation_settings` | the single (`id = 1`) row of installation overrides |
| `credentials` | sealed secrets: provider keys and Space tokens |
| `model_catalog` | one provider's model list per row, as a whole document |
| `test_sets` | a frozen set of questions with gold: `name` + `version` (unique), `corpus`, `notes`, `source` (selection, targets, collections; `imported` on an imported set), `item_count`, `counts`, `digest` (sha256 of the items) |
| `test_set_items` | one question of a set, by `position`: `question`, `answer`, `kind`, `expected_behavior`, `control`, `gold_level` (`full`, `derived`, `article_only`), `gold`; `qa_id`, `job_id` trace it back, no FK. Cascades from its set |

| `search_comparisons` | a test set searched on targets: `name`, `notes`, `test_set_id` (FK, `RESTRICT`: a measured set cannot be deleted), `targets` (baseline first), `depth`, `query`, `metrics_version`, `job_id` (no FK), `summary` (cached figures), `created_at`, `finished_at` |
| `search_comparison_targets` | one target of a comparison, by `position`: `title`, `endpoint`, `profile`, `profile_fingerprint`, `settings_fingerprint`, `profile_error`, `endpoint_mode`, `settings` (threshold, `retrieval_top_k`, `context_docs`, concurrency), `error`, times. Cascades |
| `search_comparison_results` | one question × target (`position`, `target`): `status`, `error`, `article_ranks`, `answer_ranks`, `first_article`, `first_answer`, `latency_ms`, `results` (top 20: file, chunk id, score, text ≤ 6000 chars). Cascades |
| `retrieval_evals` | a run's `retrieval_eval`: `target`, `job_id` (unique, no FK; NULL from the CLI), `endpoint`, `depth`, `metrics_version`, `profile` with `profile_fingerprint`, `settings_fingerprint`, `corpus_fingerprint`, `profile_error`, `endpoint_mode`, `settings`, `file_check_error`, `error`, `summary` (cached figures), `started_at`, `finished_at`. Kept when its job is deleted |
| `retrieval_eval_results` | one question of the eval (`position`, unique `qa_id`): the columns of `search_comparison_results` from `kind` on. Cascades |

A trigger refuses any `UPDATE` of `test_sets` and `test_set_items`: a set is
never changed, a new version is a new set. See
[retrieval-metrics.md](retrieval-metrics.md#test-sets).

---

## Decisions in the schema

### What was asked for, and what answered

* `runs.model` is this service's identifier (`anthropic/claude-sonnet-5`), the
  same whichever provider serves it.
* `model_sent_as`, `model_provider`, `model_build` record what was actually
  reached: the provider's name for the model and the dated build behind it.
* `results.served_by` / `judge_served_by` record, per answer, which upstream a
  router (e.g. OpenRouter) used — hosts differ in quantisation and context
  window. Recorded, not pinned. `syft-benchmark upstreams` reads them.

These are columns, not keys in `params`: `params` is compared for exact
equality to decide whether earlier answers count as done
([04-evaluation.md](04-evaluation.md)), and a build changing must not break
resuming.

### Other columns

* **`runs.context_mode`** — tells the arms apart (`closed_book` is A,
  `model_with_context` is C); a string, so a new arm needs no migration.
* **`runs.context_source`** — arm C on raw chunks and arm C on the endpoint's
  finished answer measure different things.
* **`runs.profile`, `runs.params`** — how each row was obtained, so the report
  does not mix runs measured under different settings.
* **`qa_pairs.expected_behavior`** — on the pair: correct behaviour depends on
  the question, not the arm. Copied into `results`, since labelling can change.
* **`qa_pairs.status`** — `pending` (built, not screened), `active`,
  `rejected` (screened out), `retired` (taken out by the window, a newer
  cohort or the set cap).
  `status_reason`: `grounding`, `retrieval_gate`, `not_answerable`,
  `corpus_contradiction`, `duplicate`, `owner`, `rotation`, `web_answerable`,
  `public_knowledge`, `premise_confirmed`, `web_disagrees`,
  `wrong_language`, `ambiguous_entity`, `quality`, `repeated_fact`, `other`. Screened-out
  pairs are kept.
* **`qa_pairs.meta.gold`** — the question's gold for measuring retrieval:
  source article (file name, path, doc id, text fingerprint) and the
  verbatim sentences its answer rests on ([02-generation.md](02-generation.md#the-gold)).
  A key in `meta`, not columns: nested, read whole per question, never
  filtered in SQL; absent on questions built before it (unknown).
* **`qa_pairs.cohort` in the unique key** — the same question may repeat
  across cohorts (a rebuild over the same material).
* **`processed_units` keyed by generator and cohort** — each generator
  processes every chunk; a rebuild processes it afresh.
* **`results.endpoint_response_type`** — the endpoint mode at answer time.
* **`results.extra`** — per-block results (`denial`, `repeats`), text
  metrics and, in arm C, `retrieval_shown`.
* **`retrieval_hit` / `retrieval_rank`** — for `raw` mode this is the
  measurement: whether and where the gold chunk was retrieved.
* **`results.audit`** — the prompts as sent.
* **Deleting a pair** (`db/pair_guard.py`) — refused once any result
  references it (`results.qa_id` cascades); retire it instead.
* **`jobs.params`** — the request plus what the launch ran with
  (`report/job_params.py`): the judge panel and policy, the web check gate,
  the article window (`window_days`), the effective settings
  (`settings_snapshot`) and their methodology hash (`settings_hash`), the
  endpoint's search profile and its fingerprint on a measuring launch
  (`search_profile`, `search_profile_fingerprint`, or `search_profile_error`), the
  paths a scoped launch did not find (`documents_missing`), then the cost, the
  build per kind, the timing and, once fixed, `primary_judge`. Reports read
  these, never today's settings. A re-ask holds `reask` (`{jobs, label,
  questions, answers_planned, estimated_usd, arms, models, judges}`) and its
  runs' `settings_hash`. A combined job holds `members`, `origin`
  (`manual`/`auto`), `period`, `period_start`, `title`, `settings_hash`; its
  times span its members'.
* **`writer_calls.dropped`** — `{kind: [drafts]}`: a masking call writes
  several kinds in one reply and is one row; `GET /console/report/runs/{job}/writing`
  lists it once per kind. The system prompt is stored on the first row of a build that carries
  it (`system_digest` finds it).
* **`targets.instrument` / `probe`, `installation_settings.values`** — sparse
  overrides, not snapshots, so a changed default reaches every target.
* **`model_catalog`** — read and written whole. The shipped
  `syft_benchmark/data/models.json` is used for any source with no row.

See [control-api.md](control-api.md) for how the service uses its tables.

---

The database holds corpus text and is protected like the corpus
([privacy.md](privacy.md#3-the-database-is-protected-like-the-corpus)).

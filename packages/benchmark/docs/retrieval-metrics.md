# Retrieval metrics

How search quality is computed, in one place: `src/syft_benchmark/retrieval/`.
The retrieval comparison over a test set and arm C's stored ranks go through
the same code. Every output carries `METRICS_VERSION` (now **1**); a change to
any definition below bumps it, and figures from different versions are not
compared.

## Input

Per question and target: the ranked search results up to depth 20 (file name
and chunk text of each), the gold (source file name(s), supporting answer
passages), the question kind, a control flag and a status.

| Status | Meaning | In the metrics |
| --- | --- | --- |
| `measured` | the search ran | yes |
| `search_error` | the search failed | no, counted as `search_errors` |
| `article_missing` | the gold article is not in the target's dataset | no, counted in `excluded` |
| `article_changed` | the gold article's text changed since the gold was taken | no, counted in `excluded` |
| `not_checked` | arm C only: no retrieval took place (oracle source) | no, counted in `excluded` |

Control questions never enter the metrics and are counted as `control`. None
of the excluded questions is a miss: they leave the denominator.

## Hits

Ranks are 1-based positions among the first `depth` results.

- **By article.** A result from a gold file. File names compare after NFC
  normalization and trimming, case-sensitive. With several gold files, any
  of them counts.
- **By answer.** A result whose text holds a gold passage. Both texts are
  normalized: NFKC, case-folded, format characters (soft hyphen, zero-width)
  dropped, every punctuation, symbol, separator and control character turned
  into a space, whitespace collapsed; then split into words. A chunk holds the
  passage when the passage's words occur in it as one contiguous run. A passage
  split across a chunk boundary also counts when the chunk shares a contiguous
  run of at least `max(min_tokens, ceil(overlap × passage words))` words
  (`MatchRule`, default `overlap = 0.5`, `min_tokens = 8`; `overlap = 1`
  accepts whole passages only). Matching is by whole words, never inside one.
  With several passages, any of them counts. A question without a passage is
  not measured by answer (`no_passage`) but still is by article.

## Metrics

Each question contributes through one number per view: its **first relevant
rank** `r` (none for a miss). Several chunks of the gold article, or several
chunks holding the passage, count once: only the first. This is also all
arm C stores, so both use one calculation.

Over the `N` measured questions of a view, for k in 1, 3, 5, 10, 20 (only
k ≤ depth are reported):

- **Recall@k** (hit rate) = share of questions with `r ≤ k`.
- **MRR** = mean of `1/r` over the questions, 0 for a miss; taken over the
  whole depth.
- **nDCG@k** = mean of `1/log2(r + 1)` if `r ≤ k`, else 0. Relevance is
  binary and each question has one relevant item, so the ideal DCG is 1.

All figures are None when `N = 0`. Each is reported overall and per question
kind.

**Found and shown.** `summarize(..., cutoff=c)` counts only ranks `≤ c` and
reports k ≤ c: with `c = context_docs` it gives what the model was shown,
against what retrieval found within `retrieval_top_k`. `found_and_shown`
gives both flags for one question. Arm C stores the shown flag per answer;
`shown_of` reads it, or derives it for older answers
([04-evaluation.md](04-evaluation.md#what-arm-c-gets-context_source)).

## Statistics

- **Bootstrap intervals.** Questions are resampled with replacement
  (`BootstrapConfig`: `resamples = 2000`, `confidence = 0.95`, `seed = 0`);
  the interval is the percentile one, quantiles by linear interpolation
  (type 7). All figures of a view come from the same resamples.
- **Paired comparison** of variants A and B (`compare_variants`), on the
  questions both measured in the view (a search error or exclusion on either
  side drops the pair; `skipped` counts them):
    - discordant pairs at k: hit by A only, by B only; plus both and neither;
    - exact two-sided McNemar p-value: `min(1, 2 · Σ_{i ≤ min(b, c)} C(n, i) / 2^n)`,
      `n = b + c`, 1 when `n = 0`;
    - A − B on Recall@k, nDCG@k or MRR, with a paired bootstrap interval
      (questions resampled, each pair kept together).

## Arm C

`ranks_from_arm_c(records, depth=retrieval_top_k)` reads `Result.retrieval_hit`
and `Result.retrieval_rank` (the first chunk from the source article) as the
article view's first rank. A NULL hit is `not_checked`, or `search_error` when
the record says the endpoint call failed. A hit without a rank, a rank without
a hit, or a rank outside the depth is refused. There is no answer view for
arm C. One record per question: with several models answering, the caller
picks one row per item.

## Test sets

The questions a comparison measures: a named, versioned, frozen set
(`retrieval/testset.py`, tables in [data-model.md](data-model.md)). Not tied
to a target; hits match by file name, so a set measures any dataset of the
same corpus. Variants are compared on one set only.

Taken from stored questions: a target and/or jobs (a combined job stands for
its members), statuses (default `active`), kinds, a creation date range, and
pair ids to exclude. Left out and counted: excluded ids, repeats (same kind and
question text, the oldest kept), pairs with no file name. The name's next
version unless one is given; an existing name and version is refused.

Each item copies the question, answer, kind, control flag and gold, so the set
measures without its pairs. `gold_level`:

| Level | Gold |
| --- | --- |
| `full` | `meta.gold` written at generation ([02-generation.md](02-generation.md#the-gold)) |
| `derived` | an older question, with `derive_evidence`: the article by `file_name`; for masking and MCQ the answer sentence found verbatim in the stored chunk text (`QaPair.context`); no fingerprint |
| `article_only` | an older question: the article by `file_name`, no evidence, no fingerprint |

`counts` gives the items per level, kind and control, and what was left out.
An `article_only` item counts in the article view only; with no fingerprint,
a changed article goes unnoticed.

Sets move between installations as JSON: `format: "syft-benchmark/test-set"`,
`format_version: 1`, `test_set` (name, version, corpus, notes, source, counts,
`digest`) and `items` (`qa_id`, `job_id`, `kind`, `expected_behavior`,
`control`, `question`, `answer`, `gold_level`, `gold`). Import checks the
digest; the same name and version with the same items is the set already
there, with other items a conflict. The file holds corpus text: handle it like
the database ([privacy.md](privacy.md)).

```bash
syft-benchmark test-set create ladiaria-exp --target ladiaria --status active \
    --exclude-file reviewed-17-11.txt --derive-evidence
syft-benchmark test-set list
syft-benchmark test-set export ladiaria-exp@1 --out ladiaria-exp-v1.json
syft-benchmark test-set import ladiaria-exp-v1.json
syft-benchmark test-set delete ladiaria-exp@1
```

## Search comparison

One test set searched on a list of targets, the first being the baseline
(`runs/comparison.py`, `control/comparisons.py`; tables in
[data-model.md](data-model.md)). No model, no judge, no cost. A job of kind
`comparison` in the worker's main lane: one measurement at a time, so no other
job's load lands in its latencies.

Per target, in order:

1. **Profile.** `GET /search-profile` and the endpoint mode are stored with
   the target's own threshold, `retrieval_top_k`, `context_docs` and
   `endpoint_concurrency`. A profile error is kept; the target is still
   measured. A `summary` endpoint returns no references and is not measured.
2. **File check.** `POST /files/check` for every gold file of the set. An item
   is `article_missing` when any gold article is absent, `article_changed`
   when present but no copy hashes as the gold's fingerprint; an article with
   no fingerprint (`article_only`, `derived`) is only ever missing. Control
   items are `control`. None of them is searched. A failed check leaves the
   target unmeasured.
3. **Search.** The rest through `/preview` with the question text as stored,
   `limit` 20, `similarity_threshold` 0 (so every search reaches the depth),
   `max_tokens` 1; `endpoint_concurrency` searches in flight. On a `both`
   endpoint the latency includes that one-token generation. A failed search
   is `search_error` with its text, never a miss.

Each row keeps every relevant rank and the first ranks by article and by
answer (matched on the whole chunk texts), the latency, and the top 20
results: file name, chunk id, score and chunk text up to 6000 characters
(`chars` gives the length of a longer one). The answer view rests on the
`answer`, `hop` and `key_fact` evidence passages.

**Threshold.** Each threshold the target is configured with (`benchmark`: its
own `similarity_threshold`; `space_default`: the Space's default) is applied
to the stored scores as the Space applies it (kept above the threshold, order
kept): `cut` counts the questions whose hits it would drop, with Recall and
MRR under it.

**Summary** (stored when the job ends; recomputed on another metrics
version), per target: `statuses` (plus `not_run` for items a stop or a failed
target left), `found` (`summarize` at depth 20, CIs and per kind), `shown`
(cut at `context_docs`), `latency_ms` (n, mean, p50, p95), `thresholds`, and
against the baseline: `vs_baseline` (`compare_variants`, Recall@5, by article
and by answer), `corpora_differ` (corpus fingerprints differ) and
`same_settings` (settings fingerprints equal); null when either is unknown.

The job ends `partial` with `search_errors: …` when a search failed and
`target_failed: <key>: …` when a target was not measured (gone, summary-only,
the file check failed); `failed` when no target was measured; `cancelled` when
stopped, keeping what was searched.

```bash
syft-benchmark compare run ladiaria-exp@1 d0 d1 d2        # baseline first
syft-benchmark compare run ladiaria-exp@1 d0 d1 --queue   # for the service's worker
syft-benchmark compare list
syft-benchmark compare show <id>
syft-benchmark compare export <id> --out exp.xlsx
syft-benchmark compare delete <id>
```

The Excel export: Comparison, Summary, Thresholds, By kind, Ranks (question
× target: rank, `miss`, `missing`, `changed`, `error`, `control`,
`no passage`), Results (the top 5 per search and any gold hit below) and
Profiles. It holds question and chunk texts ([privacy.md](privacy.md)).

## Inside a run (`retrieval_eval`)

The same measurement on a run's own questions, with no test set
(`runs/retrieval_eval.py`). On with the `retrieval_eval` setting, the *Measure
search quality* box on *Write questions*, or `--retrieval-eval` on `filter`
and `cycle`.

- **When.** In the screening, after grounding (the text checks before it:
  language, entities, quality, run at writing) and before the archive check,
  which searches the same endpoint and would otherwise grade the search by
  itself. Questions the archive check rejects are measured too
  ([02-generation.md](02-generation.md#retrieval-measurement)).
- **What.** Each non-control question with `meta.gold`, once per run: the
  file check gives `article_missing` / `article_changed`; the rest is searched
  at depth 20, threshold 0, within `endpoint_concurrency`. Without a file check
  on the endpoint every question is searched and `files_checked` is false. A
  `summary` endpoint is not searched. No model call, no cost.
- **Stored.** One `retrieval_evals` row per job: the search profile (the job's
  snapshot, else fetched), its three fingerprints, the run's own threshold,
  `retrieval_top_k`, `context_docs`, concurrency. Per question a
  `retrieval_eval_results` row with the columns of a comparison's rows
  ([data-model.md](data-model.md)). The eval is written on the first measured
  question: a run that measures none has no eval.
- **Summary.** When the screening ends: the comparison's per-target entry
  (`statuses`, `latency_ms`, `found`, `shown`, `thresholds`), recomputed on
  another metrics version. The run report's `retrieval` and the endpoint's
  history give Recall@5 and MRR by article and by answer with intervals,
  counts and fingerprints ([control-api.md](control-api.md#search-quality-over-time)).
  The job's notes carry one line. The setting is outside `settings_hash`: it
  changes no verdict.

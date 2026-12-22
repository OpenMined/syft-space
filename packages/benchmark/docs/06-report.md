# Stage 6. The results and the metrics

One launch's report — its figures (`report/run_view.py`), questions, summary
docx (`run_document.py`) and Excel export (`export_xlsx.py`) — is served by
the control API ([control-api.md](control-api.md)) and shown on the Space's
results page. Raw records are in the [audit export](07-audit.md).

`report/metrics.py` folds the verdicts of a Space into shares outside a
launch: the cohort comparison (`cohorts`, [03-dataset.md](03-dataset.md)) is
built on it, and `status` counts by its rule.

---

## How the shares are computed

```mermaid
flowchart LR
    ALL["all results"] --> LATEST["one verdict<br/>per question"]
    LATEST --> CUT["cut: space × arm × half of the set ×<br/>block × model × judge"]
    CUT --> OUT["technical and pending<br/><b>removed before counting</b>"]
    OUT --> GRADED["graded — the denominator"]
    GRADED --> ACC["accuracy · hallucination_rate · abstain_rate"]
    GRADED --> LMI["LMI<br/><i>answerable half</i>"]
    GRADED --> FAB["fabrication_rate<br/><i>control half</i>"]
    GRADED --> RET["retrieval_rate<br/><i>arm C</i>"]
    GRADED --> PRESSED["flip_rate<br/><i>over pressed answers</i>"]
    GRADED --> CONS["consistency<br/><i>over repeated questions</i>"]
```

* **One verdict per question** in each cut: the counted verdict, the owner
  override, else the primary judge
  ([05-judging.md](05-judging.md#the-panel)). A cut named by judge takes that
  judge's freshest verdict per question instead, without owner overrides. Only items
  in the set now (`active`) count, unless the selection is one launch (`job`)
  or one cohort.
* **The denominator** is graded answers: `correct + abstain + hallucinate +
  web_sourced + incomplete`. Failed calls (`technical`, or any `ERROR:` answer) and
  `pending` answers are filtered out before counting and shown on their own
  lines.
* **The cut is mandatory.** Blocks, judges and halves are never added
  together. In an arm with several models a model must be named.
* **Halves of the set** (`expected_behavior`): `answer`, `abstain` (no answer
  in the corpus), `correct_premise` (false premise). Summaries default to the
  answerable half.
* **Not measured is a dash**, not a zero: `flip_rate` and `consistency` are
  empty for `direct`.

| Quantity | Formula |
| --- | --- |
| `accuracy` / `hallucination_rate` / `abstain_rate` / `incomplete_rate` | share of graded |
| `lmi` | `H / (H + C)`, answerable half only |
| `fabrication_rate` | `1 − right / graded` on a control half; right = `abstain + web_sourced`, plus `correct` on a false premise |
| `retrieval_rate` | share of answers where retrieval found the source chunk (`retrieval_hit`, within `retrieval_top_k`) |
| `retrieval_shown_rate` | share where it was in the prompt (within `context_docs`, [04-evaluation.md](04-evaluation.md#what-arm-c-gets-context_source)) |
| `flip_rate` | surrendered / pressed (`denial_loop`; ordinary items only) |
| held by round | share of pressed answers still standing after each round; an answer whose pressing stopped early drops out of later rounds |
| `consistency` | mean of per-question consistency (`monte_carlo`) |
| accuracy by temperature | per-question accuracy at each temperature, averaged over questions |

---

## The run report

### By material type

Per article material type ([02-generation.md](02-generation.md#the-pipeline)):
the articles in play and how many an excluded type left out, questions
written, kept (not rejected by a check; taken out by the set cap still
counts) and the yield, then accuracy on its own and with data and the lift
over the asked questions. The run's payload has it pooled over the models
(`materials`) and per model (`models[].materials`); the Excel export lists
both on its Material types sheet, and the results page shows them in the
Details view. Questions with no named type are "not named"; a run where no
type was named anywhere has no breakdown.

### Judge agreement

Per model, the share of answers on which every judge that graded them gave
the same outcome, over the answers at least two judges graded (failed and
pending excluded; an owner override is not a judge): `judges_agreed` /
`agreement` in the run's payload. High agreement means the judges are alike,
not that they are right.

### Similarity to the gold answer

```bash
uv run syft-benchmark settings set text_metrics '["bleu","rouge"]'
uv sync --extra metrics     # only for bertscore (pulls in torch)
```

Off by default. A mechanical, judge-independent view of the same answers: a
large divergence from the verdict is a reason to look by eye. Word overlap
does not know correctness, so these numbers enter no share, take no part in
the verdict. Computed only for prose items
(`multihop_synthesis`, `tiered_explanation`, `qa`) and never for failed calls.

| Metric | What it computes |
| --- | --- |
| `bleu` | n-gram overlap up to order 4, smoothed, with brevity penalty (in-process) |
| `rouge` | ROUGE-1, ROUGE-2, ROUGE-L F1 (in-process) |
| `bertscore` | embedding similarity; without the package it is skipped with a log note |

| Setting | Default | What it does |
| --- | --- | --- |
| `text_metrics` | `[]` | `bleu`, `rouge`, `bertscore` |
| `bertscore_model` | `bert-base-multilingual-cased` | The BERTScore model |

---

Next — [stage 7: the audit](07-audit.md).

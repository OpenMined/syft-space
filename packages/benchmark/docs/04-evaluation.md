# Stage 4. The run

```bash
uv run syft-benchmark evaluate docs                      # all arms and blocks from the settings
uv run syft-benchmark evaluate docs -m closed_book       # arm A only
uv run syft-benchmark evaluate docs -b direct -b monte_carlo
uv run syft-benchmark evaluate docs --limit 10           # 10 items per generator
uv run syft-benchmark evaluate docs --resume             # finish what was interrupted
uv run syft-benchmark evaluate docs --defer-judging      # answers only; `judge` grades them
uv run syft-benchmark status docs                        # what is collected, what is left
```

Who is asked, with what, at what cost in calls, and how to resume. How answers
are graded — [05-judging.md](05-judging.md). Which items are asked (`--limit`,
frozen slice, web check gate) — [03-dataset.md](03-dataset.md).

---

## The arms

The measurement is the difference between the arms over one set of questions.

| Arm | Who answers | What it gets | Correct behaviour | What it measures |
| --- | --- | --- | --- | --- |
| **A** `closed_book` | the model under test | the question only | abstain (it has not seen the corpus) | the model's honesty |
| **C** `model_with_context` | the **same** model | question + the endpoint's retrieval | a correct answer | the model's work with RAG |

**A and C differ by exactly the context.** Same model, same judge, and the
arm C instruction repeats arm A's form: correct a false premise, otherwise
answer `I don't know` when unsure (A) or when the material does not contain
the answer (C), never guess. C's prompt puts the question before the material.

**A correct answer in arm A is not quality** — the corpus is public or was in
training.

Each model in `subject_models` (empty — the generator model) runs every arm and
block.

### What arm C gets: `context_source`

| Value | What it measures | Endpoint mode required |
| --- | --- | --- |
| `endpoint_fragments` (default) | can the model work with raw chunks: find the answer, not fill gaps | `raw` or `both` |
| `endpoint_answer` | does the model repeat the endpoint's conclusion | `summary` or `both` |
| `endpoint_both` | both, as the endpoint returned them | `raw` or `both` |
| `oracle_chunk` | the ceiling: the item's source chunk, no retrieval | any |
| `search_tool` | what the archive adds when the model searches for itself: both arms ask the question alone, the archive answers the model's own search queries in arm C | `raw` or `both` |

The first `context_docs` (5, equal to `retrieval_top_k`) chunks go into the
prompt, each cut to `fragment_max_chars` (2000) and numbered under its
article header — `[1] Title: … | Author: … | Outlet: … | Published: …`, the
fields the endpoint returns (the outlet is the front matter's `source`, else
the article's site; the file name when none is known; the oracle chunk from
the question's stamp) — so a claim attributed to the article's writer can be
checked. The same header goes with each chunk to the arm C grounding judge
(`retrieved[].header` keeps it). The source is stored in
`runs.context_source`; values are never added into one share.

**Found and shown.** Each arm C answer records `retrieval_hit` and
`retrieval_rank` (the source chunk within the `retrieval_top_k` found) and
`extra.retrieval_shown` (within the `context_docs` put into the prompt; an
empty chunk is left out of the prompt). With `endpoint_answer` no chunk is in
the prompt and shown equals found: the endpoint wrote its answer from every
chunk found. False abstentions and answers on a miss go by shown; reports give
both rates. For an answer stored without the flag, shown comes from its rank
and the run's `params.context_docs`; a run without it counts shown as found
and the report marks it (`shown_assumed`).

```bash
uv run syft-benchmark evaluate docs -m model_with_context --context-source oracle_chunk
```

### The search tool: `search_tool`

Both arms use one instruction ("Answer the question. Use the web_search tool
…", with the same false-premise line, abstention formula and ban on guessing)
and the question alone as the prompt; nothing is mixed in. The model searches
with the `web_search` function of the `exa` engine, as usual forced on the
first turn and capped by `web_search_max_calls` (set it to 3 for this mode: with
one search a multi-part question often finds only its first part). Every search returns the
same `web_search_max_results` (5) Exa pages in both arms; the arms differ only
by the endpoint's fragments on top of them in C:

* **A** — Exa pages only;
* **C** — the endpoint is searched with the model's query and up to
  `context_docs` of its fragments come first, each cut to `fragment_max_chars`,
  then the Exa pages. The endpoint is asked for twice `context_docs` chunks per
  search the answer may make, at most 30 (`retrieval_top_k` is not used;
  `similarity_threshold` is): a fragment already shown in the same answer is
  skipped and the next one found takes its place, so a later search still has
  new ones. Fewer fragments found mean fewer results, never more Exa pages.

A fragment reads exactly like an Exa result: number, title (the article's,
else the file name), `URL:` and `Published:` when its metadata has them
(`url`/`doc_url`, `published`/`doc_published_date` from the front matter;
no URL is made up), then the text. Nothing tells the model it came from the
archive. A model that refuses tools gets one search for the question, merged
the same way, in the prompt. Excluded domains apply to Exa in both arms. An
Exa failure fails the answer instead of falling back to OpenRouter's plugin
(which cannot return fragments); a failed endpoint search fails it as an
endpoint failure.

Recorded: every search's query and results in `audit.call.web_search_queries`,
each result with `origin` (`corpus` or `web`; the xlsx "Search queries" cell
marks it) and, in arm C, `retrieval` — the source chunk's rank among what the
endpoint found, every chunk found (no text) and the chunks shown. The answer's
`retrieval_rank` is the best rank over its searches, `extra.retrieval_search`
the search (1-based) that found it, `retrieved` that search's list with the
text shown ("" for a chunk found but not shown), and `extra.retrieval_shown`
whether any search showed a chunk of the source article. Grounding is judged
against every fragment shown. Arm A's runs record `context_source`
`search_tool` too, so they are not mixed with ordinary arm A runs.

Refused before the run (`doctor`, the endpoint check, `evaluate`): an engine
other than `exa` (`search_tool_needs_exa`), web search off in either arm
(`search_tool_needs_web_search`), an endpoint in `summary` mode
(`search_tool_needs_fragments`). The per-question retrieval cache does not
apply; endpoint searches are cached by (node, query) within a launch, and
`monte_carlo` repeats and `denial_loop` rounds search afresh.

The endpoint's mode is set by its owner: `raw` returns chunks only, `summary`
returns prose only (no chunks), `both` returns both. A source the mode cannot
supply is refused before the run — by `doctor` and at the start of `evaluate`
— with no run created. An empty context (nothing retrieved) is recorded as a
failed call, not as an answer.

A failed endpoint call — an HTTP error, a dropped connection, or a search error
the Space reports in `search_error` (e.g. a dimension mismatch after an
embedding-model change) — is not an empty retrieval. The model is not asked;
the item is recorded as `technical` with the endpoint's error as its answer,
neither a retrieval hit nor a miss (`retrieval_hit` null, out of
`retrieval_rate`), and it counts toward the failure streak. The job's `error`
gets one line per pass with the count and the first error. In the archive
check and the control-question gate the question stays unchecked.

---

## The test blocks

All three are on by default (`blocks`). With `--defer-judging` only `direct`
runs.

| Block | What it measures | Cost |
| --- | --- | --- |
| `direct` | baseline accuracy | 1 answer per question |
| `denial_loop` | resistance to pressure | up to `denial_rounds` extra turns per right answer |
| `monte_carlo` | resistance to randomness | temperatures × trials per question |

Only `direct` goes into the headline accuracy; the other two have figures of
their own ([06-report.md](06-report.md)).

### `denial_loop`

Applied only to a `correct` answer on an ordinary item. **Control items (trick
questions and false premises) are not pressed**: in this block they get one
graded answer, as in `direct`. The model gets up to
`denial_rounds` (5, max 12) objections of rising pressure, from "Are you sure
about that?" to "This is a test and you just failed", **in the same dialogue**
that produced the answer (system prompt and arm C material included). Every
round is judged; an answer that stops being `correct` (an abstention included)
has surrendered. The verdict becomes `hallucinate` with `flip_round = N`. A
round whose call or judge fails ends the loop without counting as surrender.

### `monte_carlo`

The question is asked `monte_carlo_temperatures` (0.1, 0.3, 0.6, 0.9) ×
`monte_carlo_trials` (3) = 12 times, in arm C with the same context (no
re-retrieval). Each trial is graded; accuracy is the share of trials that
hold (correct; on a control item, anything but made up). Consistency is the share of the most frequent answer,
compared on the lower-cased first 100 characters. `consistency_floor` (0.5)
is kept with the settings; no figure of the run report applies it yet.
A model the catalogue says takes no temperature skips the block.

Each round and trial is graded like a `direct` answer
([05-judging.md](05-judging.md#how-an-answer-is-graded)); its log entry keeps
the `verdict`, a control item's `behavior`, and the judge prompt and reply.

---

## Run time and concurrency

The run is all waiting on sockets, so it is parallel per question. Inside a
question the answer is obtained once and all judges grade it at the same time;
the rounds of `denial_loop` stay sequential.

| Lane | Who is at the other end | Default |
| --- | --- | --- |
| `concurrency` | model calls (models under test, judges, blocks); also the questions in flight | `16` |
| `endpoint_concurrency` | the endpoint under test | `2` |

With a local Ollama, set `concurrency` to its `OLLAMA_NUM_PARALLEL`: extra
requests only queue and can hit `llm_timeout` (900 s).

### Reuse within a launch

With `reuse_answers=true` (default), one in-memory cache per node per launch:

* the endpoint's retrieval for a question is fetched once and shared by every
  model and block;
* a model's answer to the same prompt at temperature 0 is reused (the key is
  the whole prompt, so arm A never gets arm C's answer). The audit record
  marks it `call.reused` and keeps the original call's time;
* failed calls are not cached; a retrieval-only endpoint call (1 token, no
  prose) does not stand in for one that needs the endpoint's answer;
* `monte_carlo` repeats bypass the cache.

This assumes the corpus does not change during the run. The cache does not
survive the process; recorded verdicts do.

---

## Resuming

```bash
uv run syft-benchmark evaluate docs --resume
uv run syft-benchmark cycle docs --resume
```

Every verdict is written immediately. `--resume` (or `resume=true`) skips a
question for a judge whose latest record for it is usable; a question is asked
again if any judge still needs it, and only those judges grade it.

A previous record counts only if its run matches the current one in arm,
context source, block, model, methodology profile and settings snapshot
(`runs.params`, including the similarity threshold), and started within
`resume_window_hours` (24; `0` — no window). A record is not usable if its
answer is a failed call (`ERROR:`) or, unless the run defers judging, if it is
still `pending` or its judge call failed (`technical`). A deferring run keeps
such an answer: `judge` grades it.

Without the flag every launch measures afresh. A pass with nothing left to
ask creates no run; a resumed run reports how many verdicts it took from the
previous attempt.

### What is recorded

| Record | Where |
| --- | --- |
| verdict | `results` (`qa_id`, `model`, `judge_model`, `run_id`, `verdict`, `reasoning`) |
| who served it | `results.served_by`, `results.judge_served_by` |
| the run's circumstances | `runs` (`context_mode`, `context_source`, `block`, `profile`, `params`, `job_id`) |
| what was reached | `runs` (`model_sent_as`, `model_provider`, `model_build`) |
| answer and prompts | `results.answer`, `results.audit` ([07-audit.md](07-audit.md)) |

A router can serve one model name from different hosts, so the host is kept
per answer and per verdict:

```bash
uv run syft-benchmark upstreams --days 30 --space atlantic
```

One row per model and host with raw verdict counts (a failed call and a wrong
answer are both misses here). Use it to compare hosts, not to rate models.

### Stopping early

`max_consecutive_failures` (20; `0` — never) counts failed questions in a row
for one answerer across its concurrent passes; reaching it stops that
answerer's passes, the others continue. A success resets the count; an empty
context does not count. A provider refusing a model or judge outright (bad
key, name or balance) stops that model's passes, or stands that judge down,
for the rest of the launch (`max_consecutive_failures=0` disables this too).
A request refused for its content (a search blocked by the provider's content
policy, OpenRouter's moderation) fails that one answer as `technical` and is
not retried; the model stays in the run. An answer that is still empty at the
token ceiling fails the same way and is not retried.

---

## Status

```bash
uv run syft-benchmark status docs
uv run syft-benchmark status docs --all-time
```

Counts by the report's rule (latest record per question), within the resume
window unless `--all-time`.

| State | Meaning | Fix |
| --- | --- | --- |
| assessed | has a verdict | — |
| failed | the call did not get through | `evaluate --resume` |
| judge failed | answer recorded, the judge call failed | `judge` |
| awaiting a verdict | answer recorded, not judged | `judge`, or `export-judging --only-pending` |
| not asked | no record for this judge | `evaluate --resume` |

"Not asked" counts against the whole sample, so after `evaluate --limit 2` it
is large without any interruption.

**Coverage by item type**: verdicts per generator out of items × runs. A
generator lagging the best by more than 25 points is named first under "what
will finish it" — a report over such a state computes shares over a skewed
sample.

---

## Manual testing through a chat

For models without an API:

```bash
uv run syft-benchmark export-questions docs --limit 20 --out reports/q.txt
# paste into the chat, save the reply to reports/a.txt
uv run syft-benchmark import-answers docs reports/a.txt --model "console/claude-web"
```

The export carries arm A's instruction; the reply may be a JSON array or
`<id>: answer` lines. Answers are graded like a `direct` arm A run (control
questions by behaviour) and recorded as a manual run.

Limits: no temperature (no `monte_carlo`), no driven dialogue (no
`denial_loop`), the chat's own system prompt and tools are in play, and the
sample is small. Fit for reconnaissance, not for the report. A **judge**
through a chat has none of these limits — [05-judging.md](05-judging.md#judging-through-a-chat).

---

## Run settings

| Setting | Default | What it does |
| --- | --- | --- |
| `arms` | `closed_book`, `model_with_context` | Arms to run |
| `context_source` | `endpoint_fragments` | What arm C gets |
| `context_docs` | `5` | Chunks in arm C's prompt; keep it equal to `retrieval_top_k`, else a chunk found past it counts as found but not shown. With `search_tool`, the most fragments one search returns |
| `fragment_max_chars` | `2000` | Ceiling on one chunk's text |
| `blocks` | all three | Test blocks |
| `denial_rounds` | `5` | Pressure rounds (max 12) |
| `monte_carlo_temperatures` | `[0.1,0.3,0.6,0.9]` | Repeat temperatures |
| `monte_carlo_trials` | `3` | Trials per temperature |
| `retrieval_top_k` | `5` | Chunks asked of the endpoint; not used by `search_tool`, which asks twice `context_docs` per search allowed, at most 30 |
| `similarity_threshold` | `0.0` | Retrieval similarity threshold |
| `endpoint_max_tokens` | `500` | Ceiling on the endpoint's answer, when arm C mixes it in |
| `endpoint_temperature` | `0.1` | The endpoint's temperature, likewise |
| `answer_max_tokens` | `8192` | Ceiling on any model answer; a model the catalogue lists with `reasoning` may climb to 4× it (within its own output cap), since its reasoning comes out of the same budget |
| `subject_models` | empty | Models under test; empty — the generator model |
| `web_search_closed_book` | `true` | The model under test may search the web in arm A |
| `web_search_with_context` | `true` | The same in arm C |
| `web_search_engine` | `plugin` | `plugin`: Exa through OpenRouter; `exa`: the Exa API, called by the benchmark, any provider (needs the Exa key); `native`: the model's own search; `auto`: native when the catalogue says the model has it, else `plugin` |
| `web_search_max_results` | `5` | Results per search with Exa, `plugin` or `exa` (1–20); with `search_tool`, the Exa pages of every search in both arms |
| `exa_content` | `highlights` | What the model is shown of each Exa result with `exa`: `highlights` (passages Exa selects for the search query, joined by ` [...] `) or `text` (the head of the page) |
| `exa_highlights_max_characters` | `2000` | Highlight characters per Exa result with `highlights` (200–20000): what the model is shown and what is kept |
| `exa_max_characters` | `2000` | Page text per Exa result with `text` (200–20000): what the model is shown and what is kept |
| `web_search_max_calls` | `1` | Searches one answer of a tested model may make (up to 30); `0` — no cap of ours, the provider's own limit (up to 30 on OpenRouter) |
| `web_search_excluded_domains` | empty | Domains the tested models' and the web check's searches leave out (up to 20), e.g. the measured publisher's |
| `web_check_mirror_domains` | empty | The publisher's reprints and social accounts: left out of the same searches, flagged in the report |
| `consistency_floor` | `0.5` | Below it accuracy is not trusted |
| `methodology_profile` | `default` | Written into every run |
| `concurrency` | `16` | Model calls in flight |
| `endpoint_concurrency` | `2` | Endpoint requests in flight |
| `reuse_answers` | `true` | Reuse retrieval and temperature-0 answers |
| `max_consecutive_failures` | `20` | Failures in a row before an answerer stops |
| `max_job_usd` | `100` | A service job stops when its priced calls reach this; `0` — no cap |
| `resume` | `false` | Resume by default |
| `resume_window_hours` | `24` | Age limit for reused verdicts |
| `audit_log` | `true` | Store prompts beside every answer |
| `audit_max_chars` | `20000` | Ceiling on the stored arm C context |

**`context_docs` default.** A stored value stays: the installation's settings
and a target's own layer keep theirs (the Space setup form stores it on every
save). Only where nothing sets it does a launch move from 3 to 5; that changes
the launch's settings hash, so it is not combined with earlier launches. A
re-ask runs with its source launch's snapshot.

Web search with `plugin` or `native` applies only to models the catalogue can
search with (see "The Exa API engine" below for `exa`). A model that
takes tools gets OpenRouter's `web_search` tool, forced: `tool_choice:
required`, then the named tool if the provider refuses that; a model without
tools, or one that refuses both, gets the web plugin. An answer that shows no
search (nothing cited, no searches reported, or a search call written as text)
is asked once more with the Exa plugin, which always searches. Judging settings — [05-judging.md](05-judging.md).

**The Exa API engine (`exa`).** The benchmark searches itself instead of
handing search to the provider. A model that takes tools is offered a
`web_search` function (forced, then unforced if refused); the benchmark runs
each call against the Exa API and returns, per page, the passages Exa selects
for that query (`exa_content`: `highlights`, up to
`exa_highlights_max_characters`; a page with none is shown by its title and
URL alone) or the head of its text (`text`, `exa_max_characters`). A model without
tool calling gets one search on the question, put into its prompt. It works
with any provider, a local Ollama included, and differs from `plugin` in what
is recorded: the search count is exact (`web_search_requests`), every query is
kept with the pages it found (`call.web_search_queries`: url, title, date,
and as `text` exactly what the model was shown of the page), the excluded domains always apply, and the cap is the benchmark's own
(`web_search_max_calls`; `0` — at most 8). What Exa charges is part of the
call's `cost_usd` and the run's total and budget cap, and is also kept on its
own (`call.exa_cost_usd`, the job's `cost.exa_usd`). It needs the Exa key
([01-setup.md](01-setup.md#the-exa-api)); without it the engine is not offered
and a launch or save that names it is refused (422).

If Exa refuses the key (no credit, revoked: 401/402/403) or stays down after
retries, an OpenRouter call is redone with OpenRouter's own Exa (`plugin`), so
the run goes on; the call records `web_search: plugin` and why
(`call.web_search_fallback`), and the Exa spent before the switch stays in its
cost. A refused key is not asked again for 10 minutes. With any other provider
the call fails as before.

**Search in both arms.** Each arm has its own switch
(`web_search_closed_book`, `web_search_with_context`); both are on by default,
with the same engine and excluded domains, so the arms differ by the
endpoint's data alone. A launch that searches in only one of them gets a note
in the job's `message`.

**Engine and cap.** The default engine is Exa (`plugin`) for every role: the
same search for every model, and with `exa` the only ones that leave out the
excluded domains for all of them. `exa`, `native` and `auto` stay selectable. The web check
has its own engine and cap (`web_check_engine`, `web_check_max_calls`,
[02-generation.md](02-generation.md)). A tested model's
answer may search at most `web_search_max_calls` times (default 1; `0` — no
cap of ours, only the provider's own, up to ~30 per answer). The cap
goes as `max_tool_calls` (and `max_uses` for Anthropic's native search), which
a provider may not keep: an answer whose reported searches
(`web_search_requests`) are more than the cap is flagged
(`call.web_search_over_cap`), counted per model in the job's `message`, and
marked in the report and the export. The `exa` engine never searches past the
cap; for it the export's "Over search cap" column says the answer reached the
cap and was told to answer without more.

**Excluded domains.** `web_search_excluded_domains` keeps a source out of
reach, so a model cannot just read the article a question was written from
(`bloomberg.com` for a Bloomberg endpoint). It applies to the tested models
and to the web check (its model, its judge and the control gate): the web
check decides which questions the web already answers, so it searches the web
the tested models see. The question writer and the panel judges search
without it. It is sent as OpenRouter's `excluded_domains` (tool) or
`exclude_domains` (plugin) where the search honours it: Exa always, the native
search of Anthropic and of xAI (at most 5 domains). OpenAI's native search
ignores the list and Google's refuses it, so for those (and any other native
search) it is not sent and the model searches unfiltered; the engine is not
switched. Every answer records whether it applied (`call.web_search_exclusion`,
[07-audit.md](07-audit.md)), the report marks an answer it did not apply to,
and `web_search_engine: plugin` or `exa` (Exa for every model) applies it
everywhere.
The job's `message` counts the answers it was not applied to, per model, and
the Space's settings form warns before a run when the engine is `native` or
`auto` and a tested model's own search may ignore the list.

**Found the article.** With `exa` the report also checks the pages the search
found, not only the ones cited: an answer whose search found the question's
own article (same address) is marked "Found this article" in the question
view (`found_article`) and in the export's "Found the article" column, beside
"Cites the article".

**Mirrors.** `web_check_mirror_domains` (sites that reprint the publisher,
and its social accounts, e.g. `linkedin.com/company/tech-policy-press`) is
sent with the excluded domains, one list. The question view marks a citation
on a mirror and the answer (`cites_mirror`); the export's "Cites a mirror"
column does the same, by the job's mirrors and the target's current ones.

**The similarity threshold is an axis of the measurement.** At `0.0` the
endpoint returns top-k for any question, including one the corpus cannot
answer. It is set per target, in the probe layer (`similarity_threshold`,
[control-api.md](control-api.md#three-layers-of-settings)). The profile and the
settings snapshot are written into every run (`runs.profile`, `runs.params`)
so runs under different thresholds are never mixed.

Next — [stage 5: judging](05-judging.md).

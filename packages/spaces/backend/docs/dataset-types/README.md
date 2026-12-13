# Dataset Types

A **dataset type** is the answer to *"where does my data live, and where should
it be indexed?"* — one data **source** bound to one **vector store**. You pick a
type when you create a dataset, fill in its form, and tick the items you want.

| Type | Your data lives in | Indexed in | Page |
| --- | --- | --- | --- |
| `local_file` | Files on the machine running Syft Space | ChromaDB (local) | [Local files](./local-file.md) |
| `rss` | Public RSS or Atom feeds | ChromaDB (local) | [RSS / Atom](./rss.md) |
| `wordpress` | A WordPress site you can log in to | ChromaDB (local) | [WordPress](./wordpress.md) |
| `blogspot` | Public Blogger / Blogspot blogs | ChromaDB (local) | [Blogspot](./blogspot.md) |
| `remote_weaviate` | A Weaviate cluster you already populate | Weaviate (remote) | [Remote Weaviate](./remote-weaviate.md) |

## Choosing one

```mermaid
flowchart TB
    Q1{"Is your data already<br/>in a vector database?"}
    Q1 -->|Yes, a Weaviate cluster| RW["<b>remote_weaviate</b><br/>search-only, no ingestion"]
    Q1 -->|No, index it for me| Q2{"Where does it come from?"}
    Q2 -->|Files on this machine| LF["<b>local_file</b>"]
    Q2 -->|A website I publish| Q3{"Which platform?"}
    Q2 -->|Someone else's feed| RSS["<b>rss</b>"]
    Q3 -->|WordPress| WP["<b>wordpress</b>"]
    Q3 -->|Blogger / Blogspot| BS["<b>blogspot</b>"]
```

## How they all work

Every ingesting type follows the same four steps. Only the details inside each
box change from type to type.

```mermaid
flowchart TB
    U([You]) -->|browse| BR["<b>1 · Browse</b><br/>lists your folders, feeds, or posts"]
    BR -->|tick what you want| SEL[("<b>2 · Selection</b><br/>your picks, saved")]
    SEL --> CS["<b>3 · Watch</b><br/>poll on a timer, or watch the filesystem"]
    CS -->|one event per item| SK{"Already indexed,<br/>and unchanged?"}
    SK -->|yes| DROP([skip — no work])
    SK -->|no| JOB[(queued)]
    JOB --> FE["<b>4 · Load</b><br/>download the document"]
    FE --> CH[split into chunks · embed]
    CH --> VS[(Vector store)]
```

**Browse** shows you what's available without saving anything. **Selection** is
what you ticked — stored separately from the dataset's settings, so you can add
and remove picks later without editing the dataset. **Watch** decides *when*
something needs indexing. **Load** fetches the actual document.

## How each type decides something changed

Step 3 above compares a **fingerprint** — a short token the source computes per
item. Same fingerprint as last time means nothing is re-indexed, so a re-check
is cheap. What the token is made of decides whether edits are noticed:

| Type | Fingerprint | Edits to an already-indexed item |
| --- | --- | --- |
| `local_file` | file size + modification time | re-indexed |
| `wordpress` | the post's `modified_gmt` | re-indexed |
| `blogspot` | the post's `updated` | re-indexed |
| `rss` | the item's id | **not** re-indexed — RSS cannot express an edit |
| `remote_weaviate` | — | nothing is indexed by Syft Space |

## What each one picks up

| Type | Credentials | You tick | New items appear later | Deleted items |
| --- | --- | --- | --- | --- |
| `local_file` | none | files and folders | yes, instantly (filesystem events) | removed from the index |
| `rss` | none | whole feeds only | yes, each poll | not detected |
| `wordpress` | username + application password | individual posts and pages | no — only what you ticked | not detected |
| `blogspot` | Google API key | a whole blog, or single posts | yes, for a whole-blog pick | not detected |
| `remote_weaviate` | Weaviate API key | nothing | you manage the cluster | you manage the cluster |

> **"Not detected" means** the item stops appearing in polls, but its already
> indexed copy stays searchable. None of these platforms publish a deletion
> record over their API, so there is nothing to react to. Remove the pick to
> take an item out of the index.

## Index and search settings

The ChromaDB-backed types (`local_file`, `rss`, `wordpress`, `blogspot`) set
how their data is indexed when the dataset is created. Each dataset has its
own collection, so datasets with different settings share one Space and one
ChromaDB. The settings come in two groups: **index** settings shape what is
stored and take a re-ingest to change; **search** settings apply to the next
query.

Index settings:

| Field | Default | What it does |
| --- | --- | --- |
| `embeddingModel` | `BAAI/bge-m3` | Model that embeds chunks and queries; sets the vector size |
| `chunkSize` | 256, or the model's window if smaller | Chunk length in the model's own tokens, overlap included |
| `chunkOverlap` | `0` | Tokens each chunk repeats from the end of the one before it |
| `hnswConstructionEf` | Chroma's (100) | Candidates kept while building the HNSW graph |
| `hnswMaxNeighbors` | Chroma's (16) | Links per node in the graph (HNSW `M`) |

Search settings:

| Field | Default | What it does |
| --- | --- | --- |
| `hnswSearchEf` | Chroma's (100) | Candidates examined per query; higher finds more of the true nearest chunks, slower |
| `hybridMode` | `sparse` for a new dataset whose model has sparse weights (bge-m3), else `off` | `bm25` or `sparse`: adds a word match to the vector search ([Hybrid search](#hybrid-search)) |
| `rrfK` | 60 | Rank constant of the fusion |
| `hybridLexicalWeight` | 1 | Weight of the word match against the vector's 1 |

The result count (`limit`) and `similarity_threshold` are not dataset
settings: each query sends them (defaults 5 and 0.5).

| Model | Vector | Window | Pooling | Prefixes |
| --- | --- | --- | --- | --- |
| `sentence-transformers/all-MiniLM-L6-v2` | 384 | 256 | mean | — |
| `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` | 384 | 128 | mean | — |
| `intfloat/multilingual-e5-small` | 384 | 512 | mean | `query: ` / `passage: ` |
| `Alibaba-NLP/gte-multilingual-base` | 768 | 8192 | CLS | — |
| `intfloat/multilingual-e5-large` | 1024 | 512 | mean | `query: ` / `passage: ` |
| `BAAI/bge-m3` (dense; sparse weights for hybrid search) | 1024 | 8192 | CLS | — |

- A chunk plus the model's prefix must fit the window; a larger `chunkSize`
  is refused. Tables (CSV, XLSX) are sized by an approximate counter.
- Settings left out are written into the dataset at creation, so a later change
  of default does not move it; `hybridMode` too, when the model has sparse weights. A dataset created before these settings existed
  has none stored: it embeds with `intfloat/multilingual-e5-large` and keeps
  the original chunking — 256 tokens of the `all-MiniLM-L6-v2` tokenizer, no
  overlap — so new items match the chunks already in its collection.
- The collection records its model when it is created. Searching or ingesting
  with another model is refused: the query answers with `search_error`, the
  ingest job fails. A collection without a recorded model counts as
  `intfloat/multilingual-e5-large`; its vector size is checked too.
- Models load on first use from the local Hugging Face cache, else are
  downloaded, and stay loaded for the process; `SYFT_EMBEDDING_MODELS_IN_MEMORY`
  caps how many (the least recently used unloads first; 0, the default, keeps
  all). `gte-multilingual-base` runs
  its own modelling code from the Hub (`trust_remote_code`).
- An edited index setting is saved as **pending**: the dataset reports
  `index_state: "reingest_required"` and `pending_index_settings`, and the
  detail page shows a *Re-ingest needed* badge. The stored `configuration`
  keeps the settings the collection was built with, and ingest and search go
  on using them, so the collection never mixes old and new chunks. Editing
  the values back clears the pending state. A [re-ingest](#re-ingest)
  applies them.
- `hnswSearchEf` is written to the collection before the next search;
  nothing is re-ingested.

### Hybrid search

With `hybridMode` set, a query retrieves `max(4 × limit, 50)` chunks from the
vector index and as many word matches, and merges the two rankings by
reciprocal rank fusion: a chunk scores `1/(k + vector rank) + w/(k + word
rank)`; the top `limit` are returned.

- **`bm25`** (any model): SQLite FTS5 over the chunk texts, tokenizer
  `unicode61 remove_diacritics 2` — case and accents are ignored, words are not
  stemmed (FTS5 has no Spanish stemmer). Query words are OR-ed.
- **`sparse`** (`BAAI/bge-m3` only, else `422`): bge-m3's lexical weights,
  computed in the same pass as the vector by the model's `sparse_linear.pt`
  head (ReLU, special tokens dropped, max per token, as FlagEmbedding's
  BGE-M3); a chunk scores the sum of query × chunk weights over shared tokens.
  Weights are written at ingest, so chunks indexed before need a re-ingest.
- `similarity_threshold` filters the vector side only: a chunk below it can
  still come back through the word match. `score` is the fused value over its
  maximum, `(1 + w)/(k + 1)` — 1.0 for a chunk first on both sides; it orders
  results and is not a cosine similarity. Each result also carries
  `vector_similarity` (null when only the word match found it),
  `vector_rank`, `lexical_rank` and `lexical_score`.
- Metadata filters apply to both sides: word matches are read back from
  ChromaDB by id with the query's `where`, in rank order.
- The word index is one SQLite file per collection,
  `~/.syft-space/lexical/<collection>.sqlite3` (the Space home volume). Ingest
  writes it beside the chunks, a re-ingest builds one for the staging
  collection and swaps it in with it, and deleting the dataset deletes it.
  A collection indexed before it existed gets it from its stored chunk texts in
  the background — when hybrid search is switched on, on the first hybrid
  search, or by `POST /datasets/{name}/word-index/build`. Until it is ready, and
  in `sparse` mode while chunks lack weights, search runs vector-only and logs
  why. `GET /datasets/{name}/word-index` reports its state; the Search settings
  dialog shows it.

## Re-ingest

`POST /datasets/{name}/reingest` (the *Re-ingest* button on the detail page)
rebuilds the index with the pending index settings, or with the current ones
when none are pending. A dataset without a stored model (legacy) stays legacy
unless a model was picked.

- The new index is built in a staging collection, `Collection_<name>_reingest`.
  Search keeps the old one until the build is complete, then the staging
  collection is renamed to the dataset's collection name: the name readers
  know never changes. The dataset reads `index_state: "reingesting"`, with
  progress in `reingest` (`done` / `total`), then `current`.
- **Local files are rebuilt.** Every ingestion job is queued again whatever
  its fingerprint, so no file needs touching, and each file is chunked and
  embedded with the new settings into the staging collection. The watch keeps
  running: files changed meanwhile land in the new index. The build is swapped
  in when no job is left, unless more items failed than before the re-ingest:
  then the dataset reads `reingest_failed`, search keeps the old index, and the
  build waits. Retrying the failed items (`POST /ingestion/datasets/{id}/retry`)
  resumes it; a new re-ingest starts over.
- **Feeds and sites are re-embedded** (`rss`, `wordpress`, `blogspot`). The
  Space keeps no copy of fetched items and a feed keeps no archive, so fetching
  again would lose what left the feed. Instead the stored chunks (text,
  metadata, ids) are copied to the staging collection with new vectors; new
  items keep going to the old collection and are carried over before the swap.
  Chunk size and overlap cannot change this way (`409`); a legacy dataset may
  take a model whose default chunk size matches its 256 tokens, and its stored
  chunks keep their boundaries. A failed re-embed drops the staging collection
  and reads `reingest_failed`; search keeps the old index.
- `remote_weaviate` is not built by the Space: `400`.
- One re-ingest per dataset at a time (`409`). While one runs, index settings
  cannot be edited and ingestion cannot be stopped (`409`); other edits and
  selection changes work. Item writes and the swap take a per-dataset lock, so
  nothing is written to a collection being swapped.
- The state is stored in the dataset row, so a restart resumes: queued jobs
  run again, a re-embed continues where it stopped, an interrupted swap
  completes. Deleting the dataset drops the staging collection too.

## Changing a setting on an existing dataset

Credentials rotate, feeds move, a Weaviate cluster gets a new address. You can
change those without recreating the dataset. What is changeable depends on
the type; what identifies the indexed data (the collection) never is.

| Type | You can change | Fixed after creation |
| --- | --- | --- |
| `local_file` | index and search settings (the *selection* changes any time) | file types, collection |
| `rss` | feed URLs, poll interval, index and search settings | collection |
| `wordpress` | site URL, username, application password, poll interval, index and search settings | user agent, collection |
| `blogspot` | blog URLs, API key, poll interval, index and search settings | collection |
| `remote_weaviate` | both URLs, API key, headers, content property, metadata properties | collection, filters |

Send only the keys you want to change:

```http
PATCH /api/v1/datasets/newsroom
{"configuration": {"feedUrls": "https://example.com/feed/, https://other.example/rss"}}
```

What happens next, so you know what to expect:

1. The change is checked before anything is saved. Shape is always checked;
   the live check (fetching a feed, logging into a site) runs only for what
   you changed — a new feed URL is fetched, a new poll interval is not. If it
   fails you get a `422` and nothing is written. `POST /datasets/{name}/health`
   tries every connection on request and reports health, not a refusal.
2. A changed **source** setting restarts that dataset's watch with the new
   values. A changed **connection** reconnects on the next query.
3. A secret you did not send stays as it was. Secrets are never returned by
   the API, so there is nothing to copy back.
4. Endpoints attached to the dataset keep what they advertised. If the change
   affects that (for Weaviate, `metadata_properties`), republish them.
5. A changed **index** setting is saved as pending until a re-ingest; a
   changed **search** setting applies to the next query. See
   [Index and search settings](#index-and-search-settings).

To try a connection before saving it, send the same body to
`POST /datasets/{name}/health`; it reports `healthy` or `unhealthy` and
writes nothing. Each type's page marks its own fields; the full rules
(removing a key, editing one header at a time) are in the
[API reference](../api-reference.md#49-patch-datasetsname).

## Related reading

- [Core Concepts](../concepts.md) — how sources, vector stores, and bindings fit together
- [Extending the Platform](../extending.md) — adding a new source or vector store
- [Getting Started](../getting-started.md) — creating your first dataset

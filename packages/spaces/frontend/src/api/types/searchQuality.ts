/** Search quality: test sets and search comparisons, as the benchmark gives them. */

export type RetrievalView = 'article' | 'answer'

export interface MeasuredEndpoint {
  slug: string
  name: string
  connection_id: string
  connection_name: string
}

export interface TestSetSummary {
  id: string
  name: string
  version: number
  corpus: string
  notes: string
  /** `targets` it was taken from, or `imported`. */
  source: Record<string, unknown>
  item_count: number
  counts: Record<string, unknown>
  digest: string
  created_at: string | null
  connection_id: string
}

/** What `POST /benchmarks/endpoints/{slug}/test-sets` takes. */
export interface TestSetRequest {
  name: string
  version?: number
  statuses?: string[]
  kinds?: string[]
  exclude?: string[]
  notes?: string
}

export interface ComparisonJob {
  id: string
  state: string
  phase: string
  /** Endpoints searched of all. */
  done: number
  total: number
  /** The endpoint being searched. */
  model: string
  /** Questions searched on it of all. */
  step_done: number
  step_total: number
  message: string
  error: string
  started_at: string | null
  finished_at: string | null
}

export interface ComparisonTargetInfo {
  target: string
  title: string
  endpoint: string
  endpoint_mode: string
  profile?: SearchProfile | null
  profile_fingerprint: string | null
  settings_fingerprint: string | null
  profile_error: string
  settings: Record<string, unknown>
  error: string
  started_at: string | null
  finished_at: string | null
}

export interface SearchProfile {
  dataset?: { name?: string; type?: string; vector_store?: string } | null
  index?: {
    embedding_model?: string | null
    chunking?: { chunk_size?: number | null; chunk_overlap?: number | null } | null
  } | null
  search?: {
    top_k_default?: number | null
    similarity_threshold_default?: number | null
    hybrid?: unknown
  } | null
  corpus?: { documents?: number | null; chunks?: number | null; fingerprint?: string } | null
  space_version?: string
  [key: string]: unknown
}

export interface Interval {
  estimate: number
  low: number
  high: number
}

export interface ViewFigures {
  measured: number
  hits: Record<string, number>
  recall: Record<string, number | null>
  mrr: number | null
  ndcg: Record<string, number | null>
  ci: Record<string, Interval>
}

export interface RetrievalFigures {
  depth: number
  total: number
  control: number
  search_errors: number
  excluded: Record<string, number>
  no_passage: number
  by_article: ViewFigures
  by_answer: ViewFigures
  by_kind?: Record<string, RetrievalFigures>
}

export interface PairedFigures {
  questions: number
  both: number
  only_a: number
  only_b: number
  neither: number
  mcnemar_p: number
  difference: Interval | null
}

export interface ThresholdFigures {
  value: number
  sources: string[]
  cut: Record<RetrievalView, number>
}

export interface ComparisonTargetFigures {
  target: string
  title: string
  position: number
  baseline: boolean
  error: string
  statuses: Record<string, number>
  latency_ms: { n: number; mean: number | null; p50: number | null; p95: number | null }
  context_docs: number | null
  found: RetrievalFigures
  shown: RetrievalFigures | null
  thresholds: ThresholdFigures[]
  corpora_differ: boolean | null
  same_settings: boolean | null
  vs_baseline: Record<RetrievalView, PairedFigures> | null
}

export interface ComparisonSummary {
  version: number
  depth: number
  ks: number[]
  compare_k: number
  baseline: string | null
  items: number
  targets: ComparisonTargetFigures[]
}

export interface Comparison {
  id: string
  name: string
  notes: string
  test_set: {
    id: string
    name: string
    version: number
    corpus: string
    item_count: number
    digest: string
  } | null
  targets: ComparisonTargetInfo[]
  depth: number
  metrics_version: number
  created_at: string | null
  finished_at: string | null
  job: ComparisonJob | null
  connection_id: string
  /** List only: Recall@5 per endpoint. */
  headline?: { target: string; 'recall@5': Record<RetrievalView, number | null> }[]
  /** Detail only; null while the job is queued or running. */
  summary?: ComparisonSummary | null
}

export interface ReturnedResult {
  file_name: string
  chunk_id: string
  score: number
  /** Texts only. */
  text?: string
}

export interface MatrixCell {
  status: string
  first_article: number | null
  first_answer: number | null
  latency_ms: number | null
  error: string
  returned?: ReturnedResult[]
}

export interface MatrixItem {
  position: number
  qa_id: string
  kind: string
  control: boolean
  gold_level: string
  gold_files: string[]
  has_passage: boolean
  /** Texts only. */
  question?: string
  answer?: string
  targets: Record<string, MatrixCell | null>
}

export interface ComparisonMatrix {
  id: string
  targets: string[]
  depth: number
  items: MatrixItem[]
}

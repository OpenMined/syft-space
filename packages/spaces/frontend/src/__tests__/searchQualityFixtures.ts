/** Comparisons as the Space's search quality routes return them, for the specs. */
import type {
  Comparison,
  ComparisonJob,
  ComparisonTargetFigures,
  Interval,
} from '@/api/types/searchQuality'

function interval(x: number): Interval {
  return { estimate: x, low: x - 0.1, high: x + 0.1 }
}

export function figures(
  key: string,
  answer: number | null,
  opts: {
    mrr?: number
    p50?: number
    position?: number
    diff?: [number, number, number]
  } = {},
): ComparisonTargetFigures {
  const { mrr = 0.5, p50 = 80, position = 0, diff } = opts
  return {
    target: key,
    title: key.toUpperCase(),
    position,
    baseline: position === 0,
    error: '',
    statuses: { measured: 40, article_missing: 2, not_run: 0 },
    latency_ms: { n: 40, mean: p50, p50, p95: p50 * 2 },
    context_docs: 5,
    found: {
      depth: 20,
      total: 42,
      control: 0,
      search_errors: 0,
      excluded: {},
      no_passage: 0,
      by_answer: {
        measured: answer === null ? 0 : 40,
        hits: {},
        recall: { '5': answer },
        mrr: answer === null ? null : mrr,
        ndcg: {},
        ci: answer === null ? {} : { 'recall@5': interval(answer), mrr: interval(mrr) },
      },
      by_article: {
        measured: 42,
        hits: {},
        recall: { '5': 0.9 },
        mrr: 0.7,
        ndcg: {},
        ci: {},
      },
      by_kind: {
        qa: kind(answer, 30),
        numeric_masking: kind(0.5, 10),
      },
    },
    shown: null,
    thresholds: [{ value: 0.5, sources: ['space_default'], cut: { article: 3, answer: 2 } }],
    corpora_differ: position === 0 ? null : false,
    same_settings: position === 0 ? null : true,
    vs_baseline:
      position === 0 || !diff
        ? null
        : {
            answer: {
              questions: 40,
              both: 20,
              only_a: 6,
              only_b: 1,
              neither: 13,
              mcnemar_p: 0.06,
              difference: { estimate: diff[0], low: diff[1], high: diff[2] },
            },
            article: {
              questions: 40,
              both: 30,
              only_a: 2,
              only_b: 2,
              neither: 6,
              mcnemar_p: 1,
              difference: null,
            },
          },
  }
}

function kind(answer: number | null, measured: number) {
  const view = {
    measured,
    hits: {},
    recall: { '5': answer },
    mrr: null,
    ndcg: {},
    ci: {},
  }
  return {
    depth: 20,
    total: measured,
    control: 0,
    search_errors: 0,
    excluded: {},
    no_passage: 0,
    by_answer: view,
    by_article: { ...view, recall: { '5': 0.8 } },
  }
}

export function job(over: Partial<ComparisonJob> = {}): ComparisonJob {
  return {
    id: 'j1',
    state: 'succeeded',
    phase: 'done',
    done: 2,
    total: 2,
    model: '',
    step_done: 0,
    step_total: 0,
    message: '',
    error: '',
    started_at: null,
    finished_at: null,
    ...over,
  }
}

export function comparison(over: Partial<Comparison> = {}): Comparison {
  return {
    id: 'c1',
    name: 'kb v1',
    notes: '',
    test_set: {
      id: 's1',
      name: 'kb',
      version: 1,
      corpus: 'news',
      item_count: 44,
      digest: 'd',
    },
    targets: [
      {
        target: 'a',
        title: 'A',
        endpoint: 'a',
        endpoint_mode: 'raw',
        profile: {
          index: {
            embedding_model: 'multilingual-e5-large',
            chunking: { chunk_size: 256, chunk_overlap: 32 },
          },
          search: { top_k_default: 5 },
          corpus: { documents: 360 },
        },
        profile_fingerprint: 'abcdef0123456789',
        settings_fingerprint: 's',
        profile_error: '',
        settings: { context_docs: 5 },
        error: '',
        started_at: null,
        finished_at: null,
      },
      {
        target: 'b',
        title: 'B',
        endpoint: 'b',
        endpoint_mode: 'raw',
        profile: null,
        profile_fingerprint: null,
        settings_fingerprint: null,
        profile_error: '',
        settings: {},
        error: '',
        started_at: null,
        finished_at: null,
      },
    ],
    depth: 20,
    metrics_version: 1,
    created_at: '2026-11-20T10:00:00Z',
    finished_at: '2026-11-20T10:05:00Z',
    job: job(),
    connection_id: 'conn',
    headline: [
      { target: 'a', 'recall@5': { answer: 0.6, article: 0.9 } },
      { target: 'b', 'recall@5': { answer: 0.72, article: 0.9 } },
    ],
    summary: {
      version: 1,
      depth: 20,
      ks: [1, 3, 5, 10, 20],
      compare_k: 5,
      baseline: 'a',
      items: 44,
      targets: [
        figures('a', 0.6, { p50: 50 }),
        figures('b', 0.72, { p50: 120, position: 1, diff: [0.12, 0.02, 0.22] }),
      ],
    },
    ...over,
  }
}

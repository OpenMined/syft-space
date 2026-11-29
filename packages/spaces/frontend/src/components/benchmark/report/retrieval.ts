/** The run summary's search-quality line, from the run's retrieval_eval block. */
import type { BenchmarkRetrievalBlock, BenchmarkRetrievalView } from '@/api/types'
import { count, DASH, pct } from './figures'

export interface RetrievalLine {
  article: string
  answer: string | null
  failed: number
  tip: string
}

function share(view: BenchmarkRetrievalView): string {
  const ci = view.recall_ci
  return ci ? `${pct(view.recall)} (${pct(ci[0])}–${pct(ci[1])})` : pct(view.recall)
}

function mrr(view: BenchmarkRetrievalView): string {
  return typeof view.mrr === 'number' ? view.mrr.toFixed(2) : DASH
}

/** Null when the run measured no search. */
export function retrievalLine(
  block: BenchmarkRetrievalBlock | null | undefined,
): RetrievalLine | null {
  if (!block || block.by_article.questions === 0) return null
  const left = block.excluded.article_missing + block.excluded.article_changed
  const tip = [
    `${count(block.measured)} new questions searched on your endpoint, top ${block.depth}.`,
    `MRR by article ${mrr(block.by_article)}, by answer ${mrr(block.by_answer)}.`,
    left ? `${count(left)} left out: their article is missing or changed.` : '',
    'Ranges are 95% intervals.',
  ]
    .filter(Boolean)
    .join(' ')
  return {
    article: share(block.by_article),
    answer: block.by_answer.questions ? share(block.by_answer) : null,
    failed: block.search_errors,
    tip,
  }
}

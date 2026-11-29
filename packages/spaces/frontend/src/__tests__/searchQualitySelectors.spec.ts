import { describe, expect, it } from 'vitest'
import type { ComparisonMatrix } from '@/api/types/searchQuality'
import {
  bestIndex,
  bestRecall,
  cellLabel,
  conclusionText,
  differenceText,
  headlineView,
  kindRows,
  mrrWithCi,
  ms,
  pctWithCi,
  progressShare,
  progressText,
  recallCurves,
  thresholdNotes,
} from '@/components/benchmark/searchQuality/selectors'
import { moveItem, parseIds, testSetLabel } from '@/components/benchmark/searchQuality/form'
import { comparison, figures, job } from './searchQualityFixtures'

describe('search quality selectors', () => {
  it('picks the best by recall, then MRR, then the faster search', () => {
    const targets = [
      figures('a', 0.6, { mrr: 0.4, p50: 50 }),
      figures('b', 0.7, { mrr: 0.4, p50: 90, position: 1 }),
      figures('c', 0.7, { mrr: 0.4, p50: 60, position: 2 }),
    ]
    expect(bestIndex(targets, 'answer')).toBe(2)
    targets[1]!.found.by_answer.mrr = 0.6
    expect(bestIndex(targets, 'answer')).toBe(1)
    expect(bestIndex(targets.slice(0, 1), 'answer')).toBeNull()
  })

  it('reads by article when nothing was measured by answer', () => {
    expect(headlineView([figures('a', null), figures('b', null, { position: 1 })])).toBe('article')
    expect(headlineView([figures('a', 0.5)])).toBe('answer')
  })

  it('words the conclusion with the gain, the search time and the noise', () => {
    expect(
      conclusionText([
        figures('a', 0.6, { p50: 50 }),
        figures('b', 0.72, { p50: 120, position: 1, diff: [0.12, 0.02, 0.22] }),
      ]),
    ).toBe(
      'B finds 12 points more answers in the top 5 than the current A (72% vs 60%), at 120 ms median vs 50 ms.',
    )
    expect(
      conclusionText([
        figures('a', 0.6),
        figures('b', 0.65, { position: 1, diff: [0.05, -0.03, 0.13] }),
      ]),
    ).toMatch(/within the noise\.$/)
    expect(conclusionText([figures('a', 0.8), figures('b', 0.6, { position: 1 })])).toMatch(
      /^The current search, A, is the best: 80% of answers/,
    )
    expect(conclusionText([])).toBe('No question was measured.')
  })

  it('builds the recall curve from measured questions only', () => {
    const matrix: ComparisonMatrix = {
      id: 'c',
      targets: ['a'],
      depth: 3,
      items: [
        item(0, { status: 'measured', first_answer: 1, first_article: 1 }),
        item(1, { status: 'measured', first_answer: 3, first_article: 2 }),
        item(2, { status: 'measured', first_answer: null, first_article: null }),
        item(3, { status: 'search_error', first_answer: null, first_article: null }),
        item(4, { status: 'measured', first_answer: null, first_article: 1 }, false),
      ],
    }
    expect(recallCurves(matrix, 'answer').a).toEqual([1 / 3, 1 / 3, 2 / 3])
    expect(recallCurves(matrix, 'article').a).toEqual([0.5, 0.75, 0.75])
  })

  it('lists kinds with the fill-ins first', () => {
    const rows = kindRows([figures('a', 0.5)], 'answer')
    expect(rows.map((r) => [r.label, r.fillIn])).toEqual([
      ['Numbers', true],
      ['Open questions', false],
    ])
    expect(rows[0]!.cells[0]).toEqual({ value: 0.5, measured: 10 })
  })

  it('labels a matrix cell', () => {
    const measured = {
      status: 'measured',
      first_answer: 7,
      first_article: 2,
      latency_ms: 5,
      error: '',
    }
    expect(cellLabel(measured, 'answer', true)).toMatchObject({ text: '#7', tone: 'miss' })
    expect(cellLabel(measured, 'article', true)).toMatchObject({ text: '#2', tone: 'hit' })
    expect(cellLabel(measured, 'answer', false).text).toBe('—')
    expect(cellLabel({ ...measured, status: 'article_missing' }, 'answer', true).text).toBe(
      'no article',
    )
    expect(cellLabel({ ...measured, first_answer: null }, 'answer', true).text).toBe('miss')
    expect(cellLabel(null, 'answer', true).tip).toBe('Not searched.')
  })

  it('formats figures', () => {
    expect(ms(123.4)).toBe('123 ms')
    expect(ms(null)).toBe('—')
    expect(pctWithCi(0.72, { estimate: 0.72, low: 0.64, high: 0.79 })).toBe('72% (64%–79%)')
    expect(mrrWithCi(0.613, null)).toBe('0.61')
    expect(differenceText({ estimate: 0.08, low: -0.01, high: 0.15 })).toBe('+8 pts (−1 to +15)')
    expect(thresholdNotes(figures('a', 0.5), 'answer')).toEqual([
      'Cut-off 0.5 (Space default) would drop 2 of the answers found.',
    ])
  })

  it('describes progress and the list headline', () => {
    const running = job({
      state: 'running',
      model: 'kb-e5',
      done: 1,
      total: 2,
      step_done: 30,
      step_total: 120,
    })
    expect(progressText(running)).toBe('Searching kb-e5 (2 of 2) · 30 of 120 questions')
    expect(progressShare(running)).toBeCloseTo(0.625)
    expect(progressText(job({ state: 'queued' }))).toBe('Waiting to start')
    expect(bestRecall(comparison())).toBe('72%')
    expect(
      bestRecall(
        comparison({ headline: [{ target: 'a', 'recall@5': { answer: null, article: 0.9 } }] }),
      ),
    ).toBe('90% by article')
  })

  it('parses ids, moves endpoints and labels test sets', () => {
    expect(parseIds('a, b\nc  a')).toEqual(['a', 'b', 'c'])
    expect(moveItem(['a', 'b', 'c'], 2, -1)).toEqual(['a', 'c', 'b'])
    expect(moveItem(['a', 'b'], 0, -1)).toEqual(['a', 'b'])
    expect(
      testSetLabel({
        id: 's',
        name: 'kb',
        version: 2,
        corpus: '',
        notes: '',
        source: { imported: {} },
        item_count: 1200,
        counts: {},
        digest: '',
        created_at: null,
        connection_id: 'x',
      }),
    ).toBe('kb v2 · 1,200 questions · imported')
  })
})

function item(
  position: number,
  cell: { status: string; first_answer: number | null; first_article: number | null },
  hasPassage = true,
) {
  return {
    position,
    qa_id: `q${position}`,
    kind: 'qa',
    control: false,
    gold_level: 'full',
    gold_files: ['a.md'],
    has_passage: hasPassage,
    targets: { a: { ...cell, latency_ms: 10, error: '' } },
  }
}

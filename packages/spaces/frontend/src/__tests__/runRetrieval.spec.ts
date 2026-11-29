import { afterEach, describe, expect, it, vi } from 'vitest'
import { computed, defineComponent, h, shallowRef } from 'vue'
import { mount, RouterLinkStub, type VueWrapper } from '@vue/test-utils'
import type { BenchmarkRetrievalBlock, BenchmarkRunReport } from '@/api/types'
import RunSummaryPage from '@/components/benchmark/report/RunSummaryPage.vue'
import { provideRun, provideRunReport } from '@/components/benchmark/report/context'
import { retrievalLine } from '@/components/benchmark/report/retrieval'
import type { RunReport } from '@/components/benchmark/report/useRunReport'
import { runReport } from './reportFixtures'

vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn() }) }))
vi.mock('vue-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

function block(extra: Partial<BenchmarkRetrievalBlock> = {}): BenchmarkRetrievalBlock {
  return {
    eval_id: 'e1',
    job_id: 'j1',
    measured_at: '2026-11-22T10:00:00+00:00',
    finished_at: '2026-11-22T10:30:00+00:00',
    metrics_version: 1,
    depth: 20,
    k: 5,
    questions: 104,
    measured: 100,
    search_errors: 2,
    excluded: { article_missing: 1, article_changed: 1 },
    by_article: { questions: 100, recall: 0.71, recall_ci: [0.62, 0.8], mrr: 0.55, mrr_ci: null },
    by_answer: { questions: 80, recall: 0.5, recall_ci: null, mrr: 0.4, mrr_ci: null },
    latency_ms: { n: 100, mean: 120, p50: 110, p95: 300 },
    profile_fingerprint: 'p',
    settings_fingerprint: 's',
    corpus_fingerprint: 'c',
    profile_error: '',
    files_checked: true,
    error: '',
    ...extra,
  }
}

let wrapper: VueWrapper | null = null

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
})

function mountSummary(data: BenchmarkRunReport): VueWrapper {
  const Host = defineComponent({
    setup() {
      provideRunReport({} as unknown as RunReport)
      provideRun({
        jobId: 'j1',
        slug: 'ep',
        data: shallowRef(data),
        model: computed(() => null),
        modelReport: computed(() => null),
      })
      return () => h(RunSummaryPage)
    },
  })
  wrapper = mount(Host, { global: { stubs: { RouterLink: RouterLinkStub } } })
  return wrapper
}

describe('the run summary search quality line', () => {
  it('gives Recall@5 with its interval and puts MRR in the tooltip', () => {
    const line = retrievalLine(block())
    expect(line?.article).toBe('71% (62%–80%)')
    expect(line?.answer).toBe('50%')
    expect(line?.failed).toBe(2)
    expect(line?.tip).toContain('MRR by article 0.55, by answer 0.40.')
    expect(line?.tip).toContain('2 left out')
  })

  it('is absent when the run measured no search', () => {
    expect(retrievalLine(null)).toBeNull()
    expect(retrievalLine(block({ by_article: { ...block().by_article, questions: 0 } }))).toBeNull()
  })

  it('shows on the summary page only for a run that measured search', () => {
    const shown = mountSummary(runReport({ retrieval: block() }))
    expect(shown.find('[data-testid="retrieval-article"]').text()).toContain('71% (62%–80%)')
    expect(shown.find('[data-testid="retrieval-answer"]').text()).toContain('50%')
    shown.unmount()
    wrapper = null

    const hidden = mountSummary(runReport())
    expect(hidden.find('[data-testid="run-retrieval"]').exists()).toBe(false)
  })
})

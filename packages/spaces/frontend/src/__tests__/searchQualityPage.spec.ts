import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, RouterLinkStub } from '@vue/test-utils'
import ComparisonReport from '@/components/benchmark/searchQuality/ComparisonReport.vue'
import ComparisonList from '@/components/benchmark/searchQuality/ComparisonList.vue'
import NewComparison from '@/components/benchmark/searchQuality/NewComparison.vue'
import { useDetails } from '@/components/benchmark/report/details/useDetails'
import type { ComparisonMatrix } from '@/api/types/searchQuality'
import { comparison, job } from './searchQualityFixtures'

const toast = vi.hoisted(() => ({ error: vi.fn() }))
vi.mock('vue-sonner', () => ({ toast }))

const api = vi.hoisted(() => ({
  getComparison: vi.fn(),
  getMatrix: vi.fn(),
  getMatrixTexts: vi.fn(),
  cancelComparison: vi.fn(),
  deleteComparison: vi.fn(),
  downloadReport: vi.fn(),
  downloadExport: vi.fn(),
  measuredEndpoints: vi.fn(),
  listTestSets: vi.fn(),
  createTestSet: vi.fn(),
  importTestSet: vi.fn(),
  createComparison: vi.fn(),
}))
vi.mock('@/api/endpoints/searchQuality', () => ({ searchQualityApi: api }))

const MATRIX: ComparisonMatrix = {
  id: 'c1',
  targets: ['a', 'b'],
  depth: 20,
  items: [
    {
      position: 0,
      qa_id: 'q0',
      kind: 'qa',
      control: false,
      gold_level: 'full',
      gold_files: ['a.md'],
      has_passage: true,
      question: 'How much did revenue rise?',
      targets: {
        a: {
          status: 'measured',
          first_answer: 8,
          first_article: 8,
          latency_ms: 10,
          error: '',
          returned: [{ file_name: 'x.md', chunk_id: 'x', score: 0.9, text: 'noise' }],
        },
        b: {
          status: 'measured',
          first_answer: 1,
          first_article: 1,
          latency_ms: 10,
          error: '',
          returned: [{ file_name: 'a.md', chunk_id: 'a', score: 0.8, text: 'Revenue rose' }],
        },
      },
    },
  ],
}

const global = { global: { stubs: { RouterLink: RouterLinkStub } } }

beforeEach(() => {
  vi.clearAllMocks()
  useDetails().value = false
  api.getMatrix.mockResolvedValue(MATRIX)
  api.getMatrixTexts.mockResolvedValue(MATRIX)
})

describe('ComparisonReport', () => {
  it('shows the conclusion, the summary with current and best, and the charts', async () => {
    api.getComparison.mockResolvedValue(comparison())
    const wrapper = mount(ComparisonReport, { props: { id: 'c1' }, ...global })
    await flushPromises()

    expect(wrapper.get('[data-testid="conclusion"]').text()).toBe(
      'B finds 12 points more answers in the top 5 than the current A (72% vs 60%), at 120 ms median vs 50 ms.',
    )
    const rows = wrapper.findAll('[data-testid="summary-row"]')
    expect(rows[0]!.find('[data-testid="baseline-badge"]').exists()).toBe(true)
    expect(rows[1]!.find('[data-testid="best-badge"]').exists()).toBe(true)
    expect(rows[1]!.text()).toContain('72% (62%–82%)')
    expect(wrapper.findAll('[data-testid="curve-line"]')).toHaveLength(2)
    expect(wrapper.findAll('[data-testid="latency-point"]')).toHaveLength(2)
    expect(wrapper.findAll('[data-testid="kind-row"]').map((r) => r.text())[0]).toContain('Numbers')
    expect(wrapper.get('[data-testid="method-test-set"]').text()).toContain('kb v1')
    expect(wrapper.findAll('[data-testid="threshold-note"]')).toHaveLength(2)
    // The matrix, the profiles and Excel are details.
    expect(wrapper.find('[data-testid="question-matrix"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="profiles"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="download-excel"]').exists()).toBe(false)
    expect(api.getMatrixTexts).not.toHaveBeenCalled()
  })

  it('opens what each search returned behind Details', async () => {
    useDetails().value = true
    api.getComparison.mockResolvedValue(comparison())
    const wrapper = mount(ComparisonReport, { props: { id: 'c1' }, ...global })
    await flushPromises()

    expect(wrapper.find('[data-testid="profiles"]').text()).toContain('multilingual-e5-large')
    const cells = wrapper.findAll('[data-testid="matrix-cell"]').map((c) => c.text())
    expect(cells).toEqual(['#8', '#1'])
    await wrapper.get('[data-testid="matrix-row"]').trigger('click')
    const returned = wrapper.findAll('[data-testid="returned"]')
    expect(returned[1]!.text()).toContain('a.md')
    expect(returned[0]!.text()).toContain('noise')
  })

  it('shows progress and stops a running comparison', async () => {
    api.getComparison.mockResolvedValue(
      comparison({
        summary: null,
        job: job({ state: 'running', model: 'b', done: 1, total: 2, step_total: 10 }),
      }),
    )
    api.cancelComparison.mockResolvedValue({})
    const wrapper = mount(ComparisonReport, { props: { id: 'c1' }, ...global })
    await flushPromises()

    expect(wrapper.get('[data-testid="comparison-progress"]').text()).toContain(
      'Searching b (2 of 2)',
    )
    expect(wrapper.find('[data-testid="conclusion"]').exists()).toBe(false)
    await wrapper.get('[data-testid="comparison-progress"] button').trigger('click')
    await flushPromises()
    expect(api.cancelComparison).toHaveBeenCalledWith('c1')
    wrapper.unmount()
  })
})

describe('ComparisonList', () => {
  it('lists comparisons with the current endpoint and the best recall', () => {
    const wrapper = mount(ComparisonList, {
      props: { comparisons: [comparison()] },
      ...global,
    })
    const row = wrapper.get('[data-testid="comparison-row"]')
    expect(row.text()).toContain('A · current')
    expect(row.get('[data-testid="best-recall"]').text()).toBe('72%')
    expect(row.find('[data-testid="delete-comparison"]').exists()).toBe(true)
  })
})

describe('NewComparison', () => {
  it('runs a comparison on an existing test set with the endpoints in order', async () => {
    api.measuredEndpoints.mockResolvedValue([
      { slug: 'a', name: 'A', connection_id: 'conn', connection_name: 'local' },
      { slug: 'b', name: 'B', connection_id: 'conn', connection_name: 'local' },
    ])
    api.listTestSets.mockResolvedValue([
      {
        id: 's1',
        name: 'kb',
        version: 1,
        source: { targets: ['a'] },
        item_count: 44,
        connection_id: 'conn',
      },
    ])
    api.createComparison.mockResolvedValue(comparison())
    const wrapper = mount(NewComparison, global)
    await flushPromises()

    await wrapper.get('[data-testid="test-set"]').setValue('s1')
    await wrapper.get('[data-testid="pick-a"]').trigger('click')
    await wrapper.get('[data-testid="pick-b"]').trigger('click')
    await wrapper.get('[data-testid="up-b"]').trigger('click')
    await wrapper.get('[data-testid="run-comparison"]').trigger('click')
    await flushPromises()

    expect(api.createComparison).toHaveBeenCalledWith({
      test_set_id: 's1',
      targets: ['b', 'a'],
      name: undefined,
    })
    expect(wrapper.emitted('started')).toHaveLength(1)
  })

  it('freezes an endpoint’s questions into a test set first', async () => {
    api.measuredEndpoints.mockResolvedValue([
      { slug: 'a', name: 'A', connection_id: 'conn', connection_name: 'local' },
    ])
    api.listTestSets.mockResolvedValue([])
    api.createTestSet.mockResolvedValue({ id: 's2' })
    api.createComparison.mockResolvedValue(comparison())
    const wrapper = mount(NewComparison, global)
    await flushPromises()

    await wrapper.get('[data-testid="from-endpoint"]').setValue('a')
    await wrapper.get('[data-testid="set-name"]').setValue('kb')
    await wrapper.get('[data-testid="exclude"]').setValue('q1, q2')
    await wrapper.get('[data-testid="run-comparison"]').trigger('click')
    await flushPromises()

    expect(api.createTestSet).toHaveBeenCalledWith('a', {
      name: 'kb',
      statuses: ['active'],
      kinds: [],
      exclude: ['q1', 'q2'],
    })
    expect(api.createComparison).toHaveBeenCalledWith(
      expect.objectContaining({ test_set_id: 's2', targets: ['a'] }),
    )
  })
})

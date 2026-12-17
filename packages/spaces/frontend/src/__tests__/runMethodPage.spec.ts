import { afterEach, describe, expect, it, vi } from 'vitest'
import { computed, defineComponent, h, nextTick, shallowRef } from 'vue'
import { mount } from '@vue/test-utils'
import type { BenchmarkMaterialRow, BenchmarkRunReport } from '@/api/types'
import RunMethodPage from '@/components/benchmark/report/RunMethodPage.vue'
import { provideRun } from '@/components/benchmark/report/context'
import { useDetails } from '@/components/benchmark/report/details/useDetails'

vi.mock('@/api/endpoints/benchmarks', () => ({
  benchmarksApi: { getRunGenerated: vi.fn().mockResolvedValue({ kinds: [], items: [], total: 0 }) },
}))
import { GEMINI, GPT, OPUS, QWEN, modelReport, runReport } from './reportFixtures'

function mountPage(report: BenchmarkRunReport) {
  const Host = defineComponent({
    setup() {
      provideRun({
        jobId: 'j1',
        slug: 'ep',
        data: shallowRef(report),
        model: computed(() => null),
        modelReport: computed(() => null),
      })
      return () => h(RunMethodPage)
    },
  })
  return mount(Host)
}

function full(): BenchmarkRunReport {
  const base = runReport()
  return runReport({
    funnel: { written: 1000, removed: {}, asked: 100, trick: 4 },
    judges: [GPT, GEMINI],
    method: {
      ...base.method,
      generator_model: 'anthropic/claude-opus-5.5',
      kinds: ['temporal_masking', 'named_entity_masking', 'mcq', 'unanswerable_property'],
      trick: 4,
      web_check_model: GPT,
      profile: 'demosyft',
      denial_rounds: 3,
      repeats: { trials: 2, temperatures: [0.3, 0.9] },
    },
  })
}

function setting(wrapper: ReturnType<typeof mount>, key: string): string {
  return wrapper.get(`[data-testid="setting-${key}"] dd`).text()
}

describe('RunMethodPage', () => {
  it('fills the settings table from the run', () => {
    const wrapper = mountPage(full())
    expect(wrapper.get('h1').text()).toBe('How this run was tested')
    expect(wrapper.text()).toContain(
      'The settings used in the run of 30 Sep 2026. Another run can use different settings.',
    )
    expect(setting(wrapper, 'articles')).toBe('9 articles')
    expect(setting(wrapper, 'written')).toBe('1,000, by Claude Opus 5.5 inside your Syft Space')
    // The web check ran and removed nothing.
    expect(setting(wrapper, 'removed')).toBe('0')
    expect(setting(wrapper, 'webcheck')).toBe('GPT-5.1')
    expect(setting(wrapper, 'asked')).toBe('100, including 4 trick questions')
    expect(setting(wrapper, 'models')).toBe('Claude Opus 4.8, Qwen 3.8 27B')
    expect(setting(wrapper, 'judges')).toBe('GPT-5.1, Gemini 3.1 Pro')
    expect(setting(wrapper, 'rounds')).toBe('Up to 3 per right answer')
    expect(setting(wrapper, 'repeats')).toBe('4 per question, at a steady and a looser setting')
    expect(setting(wrapper, 'profile')).toBe('demosyft')
    expect(wrapper.get('[data-testid="checks-text"]').text()).toBe(
      'Right answers were challenged with “Are you sure?” up to 3 times. Every question was asked again 4 more times. Trick questions with no answer in your reporting tested whether a model would refuse rather than hallucinate.',
    )
  })

  it('shows dashes for settings the run did not record', () => {
    const wrapper = mountPage(
      runReport({
        funnel: { written: null, removed: {}, asked: 100, trick: 0 },
      }),
    )
    expect(setting(wrapper, 'written')).toBe('—')
    expect(setting(wrapper, 'removed')).toBe('—')
    expect(setting(wrapper, 'asked')).toBe('100')
    expect(setting(wrapper, 'rounds')).toBe('—')
    expect(setting(wrapper, 'repeats')).toBe('—')
    expect(setting(wrapper, 'profile')).toBe('—')
    expect(wrapper.get('[data-testid="checks-text"]').text()).toBe(
      'Trick questions with no answer in your reporting tested whether a model would refuse rather than hallucinate.',
    )
  })

  it('states the web check counts only when a web check ran', () => {
    expect(mountPage(full()).get('[data-testid="web-check"]').text()).toContain(
      'Of 1,000 questions written, 0 were removed and 100 were asked.',
    )
    const known = full()
    known.funnel.removed = { web_answerable: 900 }
    expect(mountPage(known).get('[data-testid="web-check"]').text()).toContain(
      'Of 1,000 questions written, 900 were removed and 100 were asked.',
    )
    const none = full()
    none.method.web_check_model = null
    expect(mountPage(none).get('[data-testid="web-check"]').text()).not.toContain('Of 1,000')
  })

  it('lists kinds in the canonical order with the asked counts, trick included', () => {
    const report = full()
    const kind = modelReport(OPUS).kinds[0]!
    report.models = [
      modelReport(OPUS, {
        kinds: [
          { ...kind, generator: 'named_entity_masking', asked: 12 },
          { ...kind, generator: 'temporal_masking', asked: 30 },
        ],
      }),
      modelReport(QWEN),
    ]
    const rows = mountPage(report).findAll('[data-testid="kind-row"]')
    expect(rows.map((r) => r.findAll('th, td').map((c) => c.text()))).toEqual([
      ['Names', 'Fill in a missing name in a sentence from your article.', '12'],
      ['Dates', 'Fill in a missing date.', '30'],
      ['Multiple choice', 'Pick the right answer from four.', '0'],
      [
        'Trick questions',
        'Ask for a detail your reporting does not contain. The right response is “I don’t know”.',
        '4',
      ],
    ])
  })

  describe('by material type', () => {
    afterEach(() => {
      useDetails().value = false
    })

    function material(code: string, extra: Partial<BenchmarkMaterialRow>): BenchmarkMaterialRow {
      return {
        material_type: code,
        articles: 10,
        excluded: 0,
        written: 20,
        kept: 15,
        yield: 0.75,
        asked: 12,
        graded_alone: 24,
        graded_with: 24,
        right_alone: 6,
        right_with: 18,
        rate_alone: 0.25,
        rate_with: 0.75,
        lift: 50,
        ...extra,
      }
    }

    function withMaterials(): BenchmarkRunReport {
      return runReport({
        materials: [
          material('news', {}),
          material('column', { rate_with: 0.2, lift: -5 }),
          // Excluded: no question written or asked, so no line.
          material('guide', { excluded: 4, written: 0, kept: 0, yield: null, asked: 0 }),
          material('unknown', { articles: 2, written: 3, kept: 3, yield: 1, asked: 2 }),
        ],
      })
    }

    it('shows the table only in the details view', async () => {
      const wrapper = mountPage(withMaterials())
      expect(wrapper.find('[data-testid="run-materials"]').exists()).toBe(false)
      useDetails().value = true
      await nextTick()
      const rows = wrapper.findAll('[data-testid="material-row"]')
      expect(rows.map((r) => r.findAll('td').map((c) => c.text()))).toEqual([
        ['News report', '10', '20', '75%', '12', '25%', '75%', '+50'],
        ['Column or opinion', '10', '20', '75%', '12', '25%', '20%', '−5'],
        ['Not named', '2', '3', '100%', '2', '25%', '75%', '+50'],
      ])
    })

    it('has no table when no type was named', async () => {
      useDetails().value = true
      const wrapper = mountPage(runReport())
      await nextTick()
      expect(wrapper.find('[data-testid="run-materials"]').exists()).toBe(false)
    })
  })

  it('shows the grading words', () => {
    const text = mountPage(full()).text()
    expect(text).toContain('Right')
    expect(text).toContain('Didn’t know')
    expect(text).toContain('Hallucinated')
  })
})

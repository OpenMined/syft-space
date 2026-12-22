import { afterEach, describe, expect, it } from 'vitest'
import { computed, defineComponent, h, nextTick, ref } from 'vue'
import { mount, RouterLinkStub } from '@vue/test-utils'
import type { BenchmarkRunReport } from '@/api/types'
import ModelPage from '@/components/benchmark/report/ModelPage.vue'
import { provideRun, type RunContext } from '@/components/benchmark/report/context'
import { useDetails } from '@/components/benchmark/report/details/useDetails'
import { hintText } from './hint'
import { modelReport, OPUS, runReport } from './reportFixtures'

function mountPage(data: BenchmarkRunReport, model: string) {
  const dataRef = ref<BenchmarkRunReport | null>(data)
  const run: RunContext = {
    jobId: 'j1',
    slug: 'ep',
    data: dataRef,
    model: computed(() => model),
    modelReport: computed(() => dataRef.value?.models.find((m) => m.model === model) ?? null),
  }
  const Host = defineComponent({
    setup() {
      provideRun(run)
      return () => h(ModelPage)
    },
  })
  return mount(Host, { global: { stubs: { RouterLink: RouterLinkStub } } })
}

describe('ModelPage', () => {
  afterEach(() => {
    useDetails().value = false
  })

  it('shows the title, subtitle and the three stats', () => {
    const wrapper = mountPage(runReport(), OPUS)
    expect(wrapper.get('h1').text()).toBe('Claude Opus 4.8')
    expect(wrapper.get('[data-testid="model-subtitle"]').text()).toBe(
      'Anthropic · asked the same 100 questions twice: on its own, and with your data',
    )
    const stats = wrapper.get('[data-testid="model-stats"]').text()
    expect(stats).toContain('80 of 97')
    expect(stats).toContain('right with your data')
    expect(stats).toContain('30 of 100')
    expect(stats).toContain('right on its own')
    expect(stats).toContain('+50 points')
    expect(stats).toContain('added by your data')
  })

  it('stacks the answers of both arms and says how hallucinations changed', () => {
    const wrapper = mountPage(runReport(), OPUS)
    expect(wrapper.get('[data-testid="answered-with"]').text()).toMatch(
      /With your data\s*80\s*right \(80%\)\s*12\s*didn’t know \(12%\)\s*8\s*hallucinated \(8%\)/,
    )
    expect(wrapper.get('[data-testid="answered-alone"]').text()).toMatch(
      /On its own\s*30\s*right \(30%\)\s*45\s*didn’t know \(45%\)\s*25\s*hallucinated \(25%\)/,
    )
    expect(wrapper.find('[data-testid="answered-ungraded"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="answered-foot"]').text()).toBe(
      'Hallucinations fell from 25 to 8 when the model had your data.',
    )
  })

  it('sizes the bars on the graded answers and sets the ungraded apart', async () => {
    const report = runReport({
      models: [
        modelReport(OPUS, {
          asked: 10,
          graded_with: 8,
          right_with: 6,
          rate_with: 0.75,
          tally: {
            alone: { correct: 3, abstain: 5, hallucinate: 2, pending: 0, technical: 0, graded: 10 },
            with: { correct: 6, abstain: 1, hallucinate: 1, pending: 1, technical: 1, graded: 8 },
          },
        }),
      ],
    })
    const wrapper = mountPage(report, OPUS)
    const stats = wrapper.get('[data-testid="model-stats"]')
    expect(stats.text()).toContain('6 of 8')
    expect(await hintText(stats.get('b'))).toMatch(/^2 of 10 not counted\. Left out of the rates/)
    const arm = wrapper.get('[data-testid="answered-with"]')
    expect(arm.text()).toMatch(/6\s*right \(75%\)/)
    const right = arm.find('[role="img"] span.bg-primary')
    expect(right.attributes('style')).toContain('width: 75%')
    expect(arm.get('[data-testid="answered-ungraded"]').text()).toMatch(/^2\s*not counted$/)
    expect(arm.get('[data-testid="answered-ungraded-bar"]').attributes('style')).toContain(
      'width: 20%',
    )
    expect(arm.get('[role="img"]').attributes('aria-label')).toBe(
      'With your data: 6 right, 1 didn’t know, 1 hallucinated, 2 not counted',
    )
    expect(
      wrapper.find('[data-testid="answered-alone"] [data-testid="answered-ungraded"]').exists(),
    ).toBe(false)
  })

  it('keeps a trick answer from the web out of the graded part', () => {
    const report = runReport({
      models: [
        modelReport(OPUS, {
          asked: 4,
          tally: {
            alone: { correct: 1, abstain: 1, hallucinate: 1, pending: 0, technical: 0, graded: 4 },
            // One web answer graded, one a trick question left out.
            with: {
              correct: 2,
              abstain: 0,
              hallucinate: 0,
              web_sourced: 2,
              pending: 0,
              technical: 0,
              graded: 3,
            },
          },
        }),
      ],
    })
    const arm = mountPage(report, OPUS).get('[data-testid="answered-with"]')
    expect(arm.text()).toMatch(/1\s*from the web \(33%\)/)
    expect(arm.get('[data-testid="answered-ungraded"]').text()).toMatch(/^1\s*not counted$/)
  })

  it('shows the likely range of the lift with what it means', async () => {
    const base = modelReport(OPUS)
    const [names, dates] = base.kinds
    const report = runReport({
      models: [
        modelReport(OPUS, {
          lift_low: 38,
          lift_high: 61,
          kinds: [{ ...names!, lift_low: 52, lift_high: 93 }, dates!],
        }),
      ],
    })
    const wrapper = mountPage(report, OPUS)
    const range = wrapper.get('[data-testid="model-stats"] [data-testid="lift-range"]')
    expect(range.text()).toBe('likely +38 to +61')
    expect(await hintText(range)).toMatch(/^With this many questions, the true lift likely lies/)
    const rows = wrapper.findAll('[data-testid="kind-row"]')
    expect(rows[0]!.get('[data-testid="lift-range"]').text()).toBe('likely +52 to +93')
    expect(rows[1]!.find('[data-testid="lift-range"]').exists()).toBe(false)
  })

  it('shows no range where none was computed', () => {
    const wrapper = mountPage(runReport(), OPUS)
    expect(wrapper.find('[data-testid="lift-range"]').exists()).toBe(false)
  })

  it('says "went" when hallucinations did not fall', () => {
    const base = modelReport(OPUS)
    const report = runReport({
      models: [
        modelReport(OPUS, {
          tally: { alone: { ...base.tally.alone, hallucinate: 4 }, with: base.tally.with },
        }),
      ],
    })
    expect(mountPage(report, OPUS).get('[data-testid="answered-foot"]').text()).toBe(
      'Hallucinations went from 4 to 8 when the model had your data.',
    )
  })

  it('lists kinds in the order the server returns them, without sorting by lift', () => {
    const base = modelReport(OPUS)
    const [names, dates] = base.kinds
    const report = runReport({
      models: [
        modelReport(OPUS, {
          kinds: [
            { ...names!, lift: 10 },
            { ...dates!, lift: 70 },
          ],
        }),
      ],
    })
    const wrapper = mountPage(report, OPUS)
    expect(wrapper.text()).toContain('Right answers by kind of question.')
    expect(wrapper.text()).not.toContain('biggest difference first')
    const rows = wrapper.findAll('[data-testid="kind-row"]')
    expect(rows.map((r) => r.find('td').text())).toEqual(['Names', 'Dates'])
    const cells = rows[0]!.findAll('td').map((td) => td.text())
    expect(cells).toEqual(['Names', '10', '10%', '90%', '+10'])
    expect(rows[1]!.get('[data-testid="kind-bar"]').attributes('style')).toContain('width: 70%')
  })

  it('shows a dash and no bar for a kind without a lift', () => {
    const [names] = modelReport(OPUS).kinds
    const report = runReport({
      models: [
        modelReport(OPUS, {
          kinds: [{ ...names!, rate_alone: null, rate_with: null, lift: null }],
        }),
      ],
    })
    const row = mountPage(report, OPUS).get('[data-testid="kind-row"]')
    expect(row.findAll('td').map((td) => td.text())).toEqual(['Names', '10', '—', '—', '—'])
    expect(row.find('[data-testid="kind-bar"]').exists()).toBe(false)
  })

  it('shows the guessing rate next to the choice kinds only', async () => {
    const [names] = modelReport(OPUS).kinds
    const report = runReport({
      models: [
        modelReport(OPUS, {
          kinds: [
            names!,
            { ...names!, generator: 'mcq' },
            { ...names!, generator: 'two_truths_one_lie' },
          ],
        }),
      ],
    })
    const wrapper = mountPage(report, OPUS)
    expect(wrapper.findAll('[data-testid="kind-row"]')).toHaveLength(3)
    const guesses = wrapper.findAll('[data-testid="kind-guess"]')
    expect(guesses.map((g) => g.text()).sort()).toEqual(['guess 25%', 'guess 33%'])
    expect(guesses[0]!.attributes('tabindex')).toBe('0')
    expect(await hintText(guesses[0]!)).toBe('What picking an option at random would score.')
  })

  it('lists trick questions with what counts as right', async () => {
    const [names] = modelReport(OPUS).kinds
    const report = runReport({
      models: [
        modelReport(OPUS, { kinds: [{ ...names!, generator: 'unanswerable_property' }, names!] }),
      ],
    })
    const wrapper = mountPage(report, OPUS)
    const rows = wrapper.findAll('[data-testid="kind-row"]')
    expect(rows.map((r) => r.find('td').text())).toEqual(['Names', 'Trick questions'])
    expect(await hintText(wrapper.get('[data-testid="kind-trick"]'))).toMatch(/I don’t know/)
  })

  it('marks a drop and names the counted answers where some are left out', async () => {
    const [names] = modelReport(OPUS).kinds
    const trick = {
      ...names!,
      generator: 'unanswerable_property',
      asked: 9,
      graded_alone: 9,
      graded_with: 8,
      right_alone: 9,
      right_with: 7,
      rate_alone: 1,
      rate_with: 0.875,
      lift: -12,
    }
    const report = runReport({ models: [modelReport(OPUS, { kinds: [trick] })] })
    const wrapper = mountPage(report, OPUS)
    const row = wrapper.get('[data-testid="kind-row"]')
    expect(row.get('[data-testid="kind-lift"]').text()).toBe('−12')
    expect(row.get('[data-testid="kind-lift"]').classes()).toContain('text-amber-700')
    expect(row.get('[data-testid="kind-bar"]').classes()).toContain('bg-warning')
    expect(row.get('[data-testid="kind-bar"]').attributes('style')).toContain('width: 12%')
    expect(row.find('[data-testid="kind-alone-counted"]').exists()).toBe(false)
    expect(await hintText(row.get('[data-testid="kind-with-counted"]'))).toBe(
      '7 right of 8 counted; the others are left out',
    )
  })

  it('shows its figures by material type in the details view', async () => {
    const figures = {
      asked: 8,
      graded_alone: 8,
      graded_with: 8,
      right_alone: 2,
      right_with: 6,
      rate_alone: 0.25,
      rate_with: 0.75,
      lift: 50,
    }
    const report = runReport({
      models: [
        modelReport(OPUS, {
          materials: [
            { material_type: 'review', ...figures, lift_low: 12, lift_high: 80 },
            { material_type: 'unknown', ...figures, lift: -10 },
          ],
        }),
      ],
    })
    const wrapper = mountPage(report, OPUS)
    expect(wrapper.find('[data-testid="model-materials"]').exists()).toBe(false)
    useDetails().value = true
    await nextTick()
    const rows = wrapper.findAll('[data-testid="material-row"]')
    expect(rows.map((r) => r.findAll('td').map((c) => c.text()))).toEqual([
      ['Review', '8', '25%', '75%', '+50 likely +12 to +80'],
      ['Not named', '8', '25%', '75%', '−10'],
    ])
    expect(wrapper.find('[data-testid="material-yield"]').exists()).toBe(false)
  })

  it('links to the questions and the checks of this model', () => {
    const wrapper = mountPage(runReport(), OPUS)
    const links = wrapper.findAllComponents(RouterLinkStub)
    expect(links.map((l) => l.props('to'))).toEqual([
      { query: { tab: 'results', job: 'j1', model: OPUS, screen: 'questions' } },
      { query: { tab: 'results', job: 'j1', model: OPUS, screen: 'checks' } },
    ])
    expect(wrapper.get('[data-testid="link-questions"]').text()).toContain(
      'All 100 questions, both of the model’s answers, and what each judge decided and why',
    )
    expect(wrapper.get('[data-testid="link-checks"]').text()).toContain('Reliability checks')
  })
})

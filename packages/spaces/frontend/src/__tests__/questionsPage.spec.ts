import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { computed, defineComponent, h, ref, shallowRef } from 'vue'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import type { BenchmarkQuestionPage, BenchmarkQuestionQuery } from '@/api/types'
import QuestionsPage from '@/components/benchmark/report/QuestionsPage.vue'
import {
  provideRun,
  provideRunReport,
  type RunContext,
} from '@/components/benchmark/report/context'
import type { RunReport } from '@/components/benchmark/report/useRunReport'
import { useDetails } from '@/components/benchmark/report/details/useDetails'
import { Select } from '@/components/ui/select'
import { hintText } from './hint'
import { GEMINI, GPT, OPUS, questionDetail, questionRow, runReport } from './reportFixtures'

const KINDS = ['temporal_masking', 'named_entity_masking', 'unanswerable_property', 'mcq']

function page(items = [questionRow('q1'), questionRow('q2', { n: 2 })], total = items.length) {
  return {
    items,
    total,
    counts: { all: 100, fixed: 51, either: 29, still: 19, worse: 1 },
  } satisfies BenchmarkQuestionPage
}

function fakeReport(list: BenchmarkQuestionPage = page()) {
  return {
    revision: ref(0),
    loadQuestions: vi.fn(async (_job: string, _query: BenchmarkQuestionQuery) => list),
    loadQuestion: vi.fn(async (_job: string, qaId: string) =>
      questionDetail(qaId, {
        judges: [
          {
            model: GEMINI,
            primary: false,
            alone: 'correct',
            with: 'correct',
            alone_reasoning: null,
            with_reasoning: 'Covers both parts.',
          },
          {
            model: GPT,
            primary: true,
            alone: 'hallucinate',
            with: 'correct',
            alone_reasoning: 'The figure is not in the article.',
            with_reasoning: 'Matches the article.',
          },
        ],
      }),
    ),
    loadFragments: vi.fn(async () => [
      { file_name: 'a.md', document_title: 'Article A', score: 0.9, content: 'First passage text.' },
      { file_name: 'b.md', document_title: '', score: 0.5, content: 'Second.' },
    ]),
  }
}

function fakeRun() {
  const data = shallowRef(runReport({ method: { ...runReport().method, kinds: KINDS } }))
  return {
    jobId: 'j1',
    slug: 'ep',
    data,
    model: computed(() => OPUS),
    modelReport: computed(() => data.value.models.find((m) => m.model === OPUS) ?? null),
  } satisfies RunContext
}

let wrapper: VueWrapper | null = null

async function mountPage(report = fakeReport()) {
  const run = fakeRun()
  const Host = defineComponent({
    setup() {
      provideRunReport(report as unknown as RunReport)
      provideRun(run)
      return () => h(QuestionsPage)
    },
  })
  wrapper = mount(Host, { attachTo: document.body })
  await flushPromises()
  return { wrapper, report }
}

function lastQuery(report: ReturnType<typeof fakeReport>): BenchmarkQuestionQuery {
  const calls = report.loadQuestions.mock.calls
  return calls[calls.length - 1]![1]
}

const squash = (s: string) => s.replace(/\s+/g, ' ').trim()

/** Text nodes joined by spaces, so adjacent cells stay apart. */
function words(w: { element: Element }): string {
  const walker = document.createTreeWalker(w.element, NodeFilter.SHOW_TEXT)
  const parts: string[] = []
  while (walker.nextNode()) parts.push(walker.currentNode.textContent ?? '')
  return squash(
    parts
      .map((t) => t.trim())
      .filter(Boolean)
      .join(' '),
  )
}

beforeEach(() => {
  document.body.innerHTML = ''
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
  vi.useRealTimers()
})

describe('QuestionsPage', () => {
  it('names the model, the question count and every judge', async () => {
    const { wrapper } = await mountPage()
    expect(wrapper.get('h1').text()).toBe('Every question and answer')
    expect(wrapper.get('[data-testid="questions-subtitle"]').text()).toBe(
      'Claude Opus 4.8 · 100 questions · graded by Judge 1 (GPT-5.1) and Judge 2 (Gemini 3.1 Pro)',
    )
  })

  it('shows group chips with server counts and filters by group', async () => {
    const { wrapper, report } = await mountPage()
    expect(lastQuery(report)).toEqual({
      model: OPUS,
      group: undefined,
      generator: undefined,
      q: undefined,
      limit: 25,
      offset: 0,
    })
    const chips = wrapper.findAll('[role="group"] button').map((b) => squash(b.text()))
    expect(chips).toEqual([
      'All questions · 100',
      'Your data fixed it · 51',
      'Right either way · 29',
      'Still wrong · 19',
      'Worse with your data · 1',
    ])
    await wrapper.get('[data-testid="group-still"]').trigger('click')
    await flushPromises()
    expect(lastQuery(report).group).toBe('still')
    expect(wrapper.get('[data-testid="group-still"]').attributes('aria-pressed')).toBe('true')
  })

  it('lists kinds in the canonical order and filters by kind', async () => {
    const { wrapper, report } = await mountPage()
    await wrapper.get('[data-testid="kind-select"]').trigger('keydown', { key: 'ArrowDown' })
    await flushPromises()
    const options = [...document.body.querySelectorAll('[role="option"]')].map((o) =>
      squash(o.textContent ?? ''),
    )
    expect(options).toEqual(['All kinds', 'Names', 'Dates', 'Multiple choice', 'Trick questions'])

    wrapper.findComponent(Select).vm.$emit('update:modelValue', 'mcq')
    await flushPromises()
    expect(lastQuery(report).generator).toBe('mcq')
  })

  it('filters by the right response', async () => {
    const { wrapper, report } = await mountPage()
    await wrapper.get('[data-testid="expected-select"]').trigger('keydown', { key: 'ArrowDown' })
    await flushPromises()
    const options = [...document.body.querySelectorAll('[role="option"]')].map((o) =>
      squash(o.textContent ?? ''),
    )
    expect(options).toEqual([
      'Any response',
      'Answer it',
      'Say “I don’t know”',
      'Correct the premise',
    ])
    expect(lastQuery(report).expected).toBeUndefined()

    wrapper.findAllComponents(Select)[1]!.vm.$emit('update:modelValue', 'abstain')
    await flushPromises()
    expect(lastQuery(report).expected).toBe('abstain')
  })

  it('marks control questions with the response they expect', async () => {
    const trick = questionRow('t1', {
      generator: 'unanswerable_property',
      gold_answer: 'not in the corpus: the keeper’s car',
      expected_behavior: 'abstain',
      control: true,
      group: null,
    })
    const premise = questionRow('p1', {
      n: 2,
      generator: 'false_premise',
      gold_answer: 'The council restored it',
    })
    const { wrapper } = await mountPage(fakeReport(page([questionRow('q1'), trick, premise])))
    const rows = wrapper.findAll('[data-testid="question-row"]')

    expect(rows[0]!.find('[data-testid="question-control"]').exists()).toBe(false)
    const chip = rows[1]!.get('[data-testid="question-control"]')
    expect(chip.text()).toBe('Expect “I don’t know”')
    expect(await hintText(chip)).toContain('right response is to say so')
    // Without the field, the kind tells.
    expect(rows[2]!.get('[data-testid="question-control"]').text()).toBe('Expect a correction')

    await rows[1]!.get('button').trigger('click')
    await flushPromises()
    expect(words(wrapper.get('[data-testid="question-detail"]'))).toContain(
      'Not in “Article A” the keeper’s car.',
    )
  })

  it('debounces the search and sends it as q', async () => {
    vi.useFakeTimers()
    const { wrapper, report } = await mountPage()
    const calls = report.loadQuestions.mock.calls.length
    await wrapper.get('[data-testid="questions-search"]').setValue('  Kharg ')
    expect(report.loadQuestions.mock.calls.length).toBe(calls)
    await vi.advanceTimersByTimeAsync(300)
    await flushPromises()
    expect(lastQuery(report).q).toBe('Kharg')
  })

  it('pages by 25 and resets the page and open row when a filter changes', async () => {
    const items = Array.from({ length: 25 }, (_, i) => questionRow(`q${i}`, { n: i + 1 }))
    const { wrapper, report } = await mountPage(fakeReport(page(items, 60)))
    expect(squash(wrapper.get('[data-testid="question-range"]').text())).toBe(
      'Showing 1–25 of 60 questions',
    )
    expect(wrapper.get('[data-testid="prev-page"]').attributes('disabled')).toBeDefined()
    await wrapper.get('[data-testid="next-page"]').trigger('click')
    await flushPromises()
    expect(lastQuery(report).offset).toBe(25)
    expect(squash(wrapper.get('[data-testid="question-range"]').text())).toBe(
      'Showing 26–50 of 60 questions',
    )

    await wrapper.findAll('[data-testid="question-row"] > div > button')[0]!.trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="question-detail"]').exists()).toBe(true)

    await wrapper.get('[data-testid="group-fixed"]').trigger('click')
    await flushPromises()
    expect(lastQuery(report)).toMatchObject({ group: 'fixed', offset: 0 })
    expect(wrapper.find('[data-testid="question-detail"]').exists()).toBe(false)
  })

  it('shows the empty state', async () => {
    const { wrapper } = await mountPage(fakeReport(page([], 0)))
    expect(wrapper.get('[data-testid="questions-empty"]').text()).toBe(
      'No questions match these filters. Clear a filter or the search to see more.',
    )
    expect(squash(wrapper.get('[data-testid="question-range"]').text())).toBe(
      'Showing 0–0 of 0 questions',
    )
  })

  it('renders rows and opens one at a time with the full detail', async () => {
    const { wrapper, report } = await mountPage()
    const rows = wrapper.findAll('[data-testid="question-row"]')
    expect(rows).toHaveLength(2)
    expect(rows[0]!.text()).toContain('Question q1')
    expect(rows[0]!.text()).toContain('Names · Article A')
    expect(rows[0]!.get('[data-testid="verdict-closed"]').text()).toBe('Didn’t know')
    expect(rows[0]!.get('[data-testid="verdict-ctx"]').text()).toBe('Right')

    const first = rows[0]!.get('button')
    await first.trigger('click')
    await flushPromises()
    expect(first.attributes('aria-expanded')).toBe('true')
    expect(report.loadQuestion).toHaveBeenCalledWith('j1', 'q1', OPUS)
    expect(report.loadFragments).toHaveBeenCalledWith('j1', 'q1', OPUS)

    const detail = wrapper.get('[data-testid="question-detail"]')
    expect(words(detail)).toContain('Correct answer, from “Article A” Gold q1.')
    expect(words(detail.get('[data-testid="row-given"]'))).toBe(
      'What it was given — First passage text. Read the full text',
    )
    expect(words(detail.get('[data-testid="row-answer"]'))).toBe('Model’s answer Alone q1 With q1')
    const judges = detail.findAll('[data-testid="row-judge"]')
    expect(words(judges[0]!)).toBe(
      'Judge 1 GPT-5.1 Hallucinated The figure is not in the article. Right Matches the article.',
    )
    expect(words(judges[1]!.get('[data-testid="judge-closed"]'))).toBe('Right')
    expect(words(judges[1]!.get('[data-testid="judge-ctx"]'))).toBe('Right Covers both parts.')
    expect(words(detail.get('[data-testid="row-held"]'))).toBe(
      'Held when challenged Rounds held. Only right answers are challenged. — 1 of 3',
    )
    expect(words(detail.get('[data-testid="row-repeats"]'))).toBe(
      'Right when asked again Out of 4 repeats — 3 of 4',
    )

    await rows[1]!.get('button').trigger('click')
    await flushPromises()
    expect(first.attributes('aria-expanded')).toBe('false')
    expect(wrapper.findAll('[data-testid="question-detail"]')).toHaveLength(1)
  })

  it('links cited pages and flags an answer that did not search', async () => {
    const report = fakeReport()
    report.loadQuestion.mockImplementation(async (_job: string, qaId: string) => {
      const base = questionDetail(qaId)
      return {
        ...base,
        arms: {
          alone: {
            ...base.arms.alone!,
            citations: [
              { url: 'https://www.example.com/story', title: 'Story' },
              { url: 'https://news.test/a', title: null },
              { url: 'javascript:alert(1)', title: 'Bad' },
            ],
          },
          with: {
            ...base.arms.with!,
            web_search_unused: true,
            web_search_unused_reason: 'The model chose not to search.',
          },
        },
      }
    })
    const { wrapper } = await mountPage(report)
    await wrapper.get('[data-testid="question-row"] button').trigger('click')
    await flushPromises()

    const alone = wrapper.get('[data-testid="answer-closed"]')
    const links = alone.findAll('[data-testid="citations"] a')
    expect(links.map((a) => a.text())).toEqual(['Story', 'news.test', 'Bad'])
    expect(links[0]!.attributes('href')).toBe('https://www.example.com/story')
    expect(links[0]!.attributes('target')).toBe('_blank')
    expect(links[2]!.attributes('href')).toBeUndefined()
    expect(alone.find('[data-testid="searched-no"]').exists()).toBe(false)

    const withData = wrapper.get('[data-testid="answer-ctx"]')
    const searchedNo = withData.get('[data-testid="searched-no"]')
    expect(searchedNo.text()).toBe('Searched: no')
    expect(searchedNo.attributes('tabindex')).toBe('0')
    expect(await hintText(searchedNo)).toBe('The model chose not to search.')
    expect(withData.find('[data-testid="citations"]').exists()).toBe(false)
  })

  it('names the search an answer was given and flags a citation of its own article', async () => {
    const report = fakeReport()
    report.loadQuestion.mockImplementation(async (_job: string, qaId: string) => {
      const base = questionDetail(qaId)
      return {
        ...base,
        arms: {
          alone: { ...base.arms.alone!, search_engine: 'exa', cites_article: true },
          with: {
            ...base.arms.with!,
            search_engine: 'native',
            cites_article: false,
            searches: 2,
          },
        },
      }
    })
    const { wrapper } = await mountPage(report)
    await wrapper.get('[data-testid="question-row"] button').trigger('click')
    await flushPromises()

    const alone = wrapper.get('[data-testid="answer-closed"]')
    expect(alone.get('[data-testid="search-engine"]').text()).toBe('Exa search')
    expect(alone.get('[data-testid="search-count"]').text()).toBe('Searches: unknown')
    expect(alone.get('[data-testid="cites-article"]').text()).toBe('Cites this article')
    // Exa through OpenRouter keeps citations only.
    expect(alone.get('[data-testid="queries-not-kept"]').text()).toBe('Search queries not kept')

    const withData = wrapper.get('[data-testid="answer-ctx"]')
    expect(withData.get('[data-testid="search-engine"]').text()).toBe('Anthropic search')
    expect(withData.get('[data-testid="search-count"]').text()).toBe('2 searches')
    expect(withData.find('[data-testid="cites-article"]').exists()).toBe(false)
  })

  it('shows an Exa API answer with its queries and a found copy of its article', async () => {
    const report = fakeReport()
    report.loadQuestion.mockImplementation(async (_job: string, qaId: string) => {
      const base = questionDetail(qaId)
      return {
        ...base,
        arms: {
          alone: {
            ...base.arms.alone!,
            search_engine: 'exa_api',
            searches: 1,
            cites_article: false,
            found_article: true,
            search_queries: [
              {
                query: 'story one',
                results: [{ url: 'https://example.com/story-1', title: 'Story one', text: 'Body' }],
              },
            ],
          },
          with: base.arms.with,
        },
      }
    })
    const { wrapper } = await mountPage(report)
    await wrapper.get('[data-testid="question-row"] button').trigger('click')
    await flushPromises()

    const alone = wrapper.get('[data-testid="answer-closed"]')
    expect(alone.get('[data-testid="search-engine"]').text()).toBe('Exa API search')
    expect(alone.get('[data-testid="search-count"]').text()).toBe('1 search')
    expect(alone.get('[data-testid="found-article"]').text()).toBe('Found this article')
    expect(alone.find('[data-testid="cites-article"]').exists()).toBe(false)
    expect(alone.get('[data-testid="search-queries"]').text()).toContain('1 search · 1 result')
    expect(alone.get('[data-testid="search-query"]').text()).toContain('Search 1: “story one”')
    expect(alone.find('[data-testid="queries-not-kept"]').exists()).toBe(false)
    expect(alone.get('[data-testid="search-page"] a').attributes('href')).toBe(
      'https://example.com/story-1',
    )
  })

  it('marks the archive excerpts a search returned next to its web pages', async () => {
    const report = fakeReport()
    report.loadQuestion.mockImplementation(async (_job: string, qaId: string) => {
      const base = questionDetail(qaId)
      return {
        ...base,
        arms: {
          alone: base.arms.alone,
          with: {
            ...base.arms.with!,
            search_engine: 'exa_api',
            searches: 2,
            search_queries: [
              {
                query: 'budget vote',
                results: [
                  { url: '', title: 'Budget passes', text: 'Excerpt', origin: 'corpus' },
                  {
                    url: 'https://web.example/budget',
                    title: 'Budget news',
                    text: 'Snippet',
                    origin: 'web',
                  },
                ],
              },
              { query: 'budget vote date', results: [] },
            ],
          },
        },
      }
    })
    const { wrapper } = await mountPage(report)
    await wrapper.get('[data-testid="question-row"] button').trigger('click')
    await flushPromises()

    const withData = wrapper.get('[data-testid="answer-ctx"]')
    expect(withData.get('[data-testid="search-queries"]').text()).toContain(
      '2 searches · 2 results · 1 from your archive',
    )
    const [first, second] = withData.findAll('[data-testid="search-query"]')
    expect(first!.text()).toContain('Search 1: “budget vote” · 2 results')
    expect(second!.text()).toContain('Search 2: “budget vote date”')
    expect(second!.text()).toContain('No results.')
    const [excerpt, page] = first!.findAll('[data-testid="search-page"]')
    expect(excerpt!.find('a').exists()).toBe(false)
    expect(excerpt!.text()).toContain('Budget passes')
    expect(excerpt!.find('[data-testid="search-page-archive"]').exists()).toBe(true)
    expect(page!.get('a').attributes('href')).toBe('https://web.example/budget')
    expect(page!.find('[data-testid="search-page-archive"]').exists()).toBe(false)
  })

  it('lists the queries open and marks the article, its file, the limit and cut text', async () => {
    const report = fakeReport()
    report.loadQuestion.mockImplementation(async (_job: string, qaId: string) => {
      const base = questionDetail(qaId)
      return {
        ...base,
        arms: {
          alone: base.arms.alone,
          with: {
            ...base.arms.with!,
            search_engine: 'exa_api',
            searches: 3,
            search_limit_reached: true,
            search_queries: [
              {
                query: 'budget vote',
                results: [
                  {
                    url: 'https://web.example/budget',
                    title: 'Budget news',
                    text: 'Snippet',
                    origin: 'web',
                    is_article: false,
                    text_truncated: true,
                  },
                ],
              },
              {
                query: 'budget vote parliament',
                results: [
                  {
                    url: '',
                    title: 'Budget passes',
                    text: 'Excerpt',
                    origin: 'corpus',
                    is_article: true,
                    file_name: '2026/12/budget-passes.md',
                  },
                ],
              },
            ],
          },
        },
      }
    })
    const { wrapper } = await mountPage(report)
    await wrapper.get('[data-testid="question-row"] button').trigger('click')
    await flushPromises()

    const block = wrapper.get('[data-testid="answer-ctx"] [data-testid="search-queries"]')
    // The queries are in view: the block itself is not folded.
    expect(block.element.tagName).toBe('DIV')
    expect(block.element.closest('details')).toBeNull()
    const [first, second] = block.findAll('[data-testid="search-query"]')
    expect(first!.get('p').element.closest('details')).toBeNull()
    expect(first!.text()).not.toContain('found the article')
    expect(second!.get('p').text()).toContain(
      'Search 2: “budget vote parliament” · 1 result · found the article',
    )
    // Each search's results stay folded.
    expect(second!.get('[data-testid="search-page"]').element.closest('details')).not.toBeNull()

    const excerpt = second!.get('[data-testid="search-page"]')
    expect(excerpt.get('[data-testid="search-page-article"]').text()).toBe('the article')
    expect(excerpt.get('[data-testid="search-page-file"]').text()).toBe('2026/12/budget-passes.md')
    expect(excerpt.find('[data-testid="search-page-cut"]').exists()).toBe(false)
    const page = first!.get('[data-testid="search-page"]')
    expect(page.find('[data-testid="search-page-article"]').exists()).toBe(false)
    expect(page.find('[data-testid="search-page-file"]').exists()).toBe(false)
    expect(page.get('[data-testid="search-page-cut"]').text()).toBe('…cut')

    const limit = block.get('[data-testid="search-limit-reached"]')
    expect(limit.text()).toBe('Search limit reached')
    expect(await hintText(limit)).toContain('told to answer')
  })

  it('flags an answer and a citation on a reprint of the publisher', async () => {
    const report = fakeReport()
    report.loadQuestion.mockImplementation(async (_job: string, qaId: string) => {
      const base = questionDetail(qaId)
      return {
        ...base,
        arms: {
          alone: {
            ...base.arms.alone!,
            search_engine: 'exa',
            cites_mirror: true,
            citations: [
              { url: 'https://nationalcybersecurity.com/copy', title: 'Copy', mirror: true },
              { url: 'https://example.org/other', title: 'Other' },
            ],
          },
          with: { ...base.arms.with!, cites_mirror: false },
        },
      }
    })
    const { wrapper } = await mountPage(report)
    await wrapper.get('[data-testid="question-row"] button').trigger('click')
    await flushPromises()

    const alone = wrapper.get('[data-testid="answer-closed"]')
    expect(alone.get('[data-testid="cites-mirror"]').text()).toBe('Cites a reprint')
    expect(alone.findAll('[data-testid="mirror"]')).toHaveLength(1)
    const withData = wrapper.get('[data-testid="answer-ctx"]')
    expect(withData.find('[data-testid="cites-mirror"]').exists()).toBe(false)
  })

  it('marks an answer whose search could not leave out the excluded domains', async () => {
    const report = fakeReport()
    report.loadQuestion.mockImplementation(async (_job: string, qaId: string) => {
      const base = questionDetail(qaId)
      return {
        ...base,
        arms: {
          alone: { ...base.arms.alone!, search_engine: 'native', search_exclusion: false },
          with: { ...base.arms.with!, search_engine: 'exa', search_exclusion: true },
        },
      }
    })
    const { wrapper } = await mountPage(report)
    await wrapper.get('[data-testid="question-row"] button').trigger('click')
    await flushPromises()

    const alone = wrapper.get('[data-testid="answer-closed"]')
    expect(alone.get('[data-testid="exclusion-not-applied"]').text()).toBe(
      'Excluded domains searched',
    )
    const withData = wrapper.get('[data-testid="answer-ctx"]')
    expect(withData.find('[data-testid="exclusion-not-applied"]').exists()).toBe(false)
  })

  it('marks an answer that searched more than the run allows', async () => {
    const report = fakeReport()
    report.loadQuestion.mockImplementation(async (_job: string, qaId: string) => {
      const base = questionDetail(qaId)
      return {
        ...base,
        arms: {
          alone: { ...base.arms.alone!, search_engine: 'exa', searches: 9, search_over_cap: true },
          with: { ...base.arms.with!, search_engine: 'exa', searches: 2, search_over_cap: false },
        },
      }
    })
    const { wrapper } = await mountPage(report)
    await wrapper.get('[data-testid="question-row"] button').trigger('click')
    await flushPromises()

    const alone = wrapper.get('[data-testid="answer-closed"]')
    expect(alone.get('[data-testid="over-search-cap"]').text()).toBe('Over search limit')
    const withData = wrapper.get('[data-testid="answer-ctx"]')
    expect(withData.find('[data-testid="over-search-cap"]').exists()).toBe(false)
  })

  it('has no verdict override or removal controls', async () => {
    const { wrapper } = await mountPage()
    await wrapper.get('[data-testid="question-row"] button').trigger('click')
    await flushPromises()
    const text = wrapper.text()
    for (const word of ['Change a verdict', 'Remove this question', 'Restore', 'Excluded']) {
      expect(text).not.toContain(word)
    }
  })

  it('offers what was sent and judged per question only with Details on', async () => {
    const details = useDetails()
    details.value = false
    const { wrapper } = await mountPage()
    expect(wrapper.find('[data-testid="question-audit"]').exists()).toBe(false)

    details.value = true
    await flushPromises()
    const buttons = wrapper.findAll('[data-testid="question-audit"]')
    expect(buttons).toHaveLength(2)
    await buttons[1]!.trigger('click')
    await flushPromises()
    expect(document.body.querySelector('[data-testid="question-dialog"]')).not.toBeNull()
    expect(wrapper.find('[data-testid="question-detail"]').exists()).toBe(false)
    details.value = false
  })

  it('opens every passage in a dialog and returns focus on Escape', async () => {
    const { wrapper } = await mountPage()
    await wrapper.get('[data-testid="question-row"] button').trigger('click')
    await flushPromises()
    const read = wrapper.get('[data-testid="read-full-text"]')
    ;(read.element as HTMLElement).focus()
    await read.trigger('click')
    await flushPromises()

    const dialog = document.body.querySelector('[role="dialog"]')!
    expect(dialog).not.toBeNull()
    expect(dialog.querySelector('h2')!.textContent).toBe('What the model was given')
    expect(dialog.querySelector('p')!.textContent).toBe('Question q1')
    const excerpts = [...dialog.querySelectorAll('[data-testid="excerpt"]')].map((e) =>
      squash(e.textContent ?? ''),
    )
    expect(excerpts).toEqual(['From “Article A”First passage text.', 'From “b.md”Second.'])

    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
    await flushPromises()
    await new Promise((r) => setTimeout(r, 0))
    expect(document.body.querySelector('[role="dialog"]')).toBeNull()
    expect(document.activeElement).toBe(read.element)
  })
})

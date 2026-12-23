<template>
  <section class="space-y-6" data-testid="screen-QuestionsPage">
    <div class="space-y-0.5">
      <h1 class="heading-3">Every question and answer</h1>
      <p class="text-sm text-muted-foreground" data-testid="questions-subtitle">{{ subtitle }}</p>
    </div>

    <div class="flex flex-wrap gap-2" role="group" aria-label="Filter by outcome">
      <Button
        v-for="chip in chips"
        :key="chip.key"
        size="sm"
        :variant="group === chip.key ? 'default' : 'outline'"
        :aria-pressed="group === chip.key"
        :data-testid="`group-${chip.key}`"
        @click="group = chip.key"
      >
        {{ chip.label }} · {{ chip.count }}
      </Button>
    </div>

    <div class="flex flex-wrap items-end gap-3">
      <div class="max-w-full space-y-1.5">
        <Label for="questions-kind" class="text-xs text-muted-foreground">Kind of question</Label>
        <Select v-model="kind">
          <SelectTrigger id="questions-kind" class="w-56 max-w-full" data-testid="kind-select">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="all">All kinds</SelectItem>
            <SelectItem v-for="k in kinds" :key="k" :value="k">{{ kindLabel(k) }}</SelectItem>
          </SelectContent>
        </Select>
      </div>
      <div class="max-w-full space-y-1.5">
        <Label for="questions-expected" class="text-xs text-muted-foreground">Right response</Label>
        <Select v-model="expected">
          <SelectTrigger
            id="questions-expected"
            class="w-56 max-w-full"
            data-testid="expected-select"
          >
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="all">Any response</SelectItem>
            <SelectItem v-for="e in EXPECTED_OPTIONS" :key="e" :value="e">{{
              EXPECTED_FILTER_LABEL[e]
            }}</SelectItem>
          </SelectContent>
        </Select>
      </div>
      <div class="min-w-0 flex-[1_1_280px] space-y-1.5">
        <Label for="questions-search" class="text-xs text-muted-foreground">Search questions</Label>
        <Input
          id="questions-search"
          v-model="search"
          type="search"
          placeholder="A name, a number, an article…"
          data-testid="questions-search"
        />
      </div>
    </div>

    <Alert v-if="listError" variant="destructive" data-testid="questions-error">
      <AlertDescription class="flex flex-wrap items-center justify-between gap-3">
        <span>{{ listError }}</span>
        <Button variant="outline" size="sm" @click="fetchPage">Try again</Button>
      </AlertDescription>
    </Alert>

    <div
      class="overflow-x-auto rounded-lg border border-border bg-card text-sm"
      :aria-busy="listLoading"
    >
      <div
        class="flex items-center gap-4 border-b border-border bg-muted/40 px-4 py-2.5 text-xs font-medium text-muted-foreground"
        :class="minWidth"
      >
        <span class="w-7 shrink-0">#</span>
        <span class="flex-[1_1_420px]">Question</span>
        <span v-if="combined" class="w-[110px] shrink-0" data-testid="run-column">Run</span>
        <span class="w-[110px] shrink-0">On its own</span>
        <span class="w-[110px] shrink-0">With your data</span>
        <span class="w-[18px] shrink-0" />
        <span v-if="details" class="-ml-2 w-7 shrink-0" />
      </div>

      <div
        v-for="q in rows"
        :key="q.qa_id"
        class="border-b border-border last:border-b-0"
        data-testid="question-row"
      >
        <div class="flex items-center" :class="[minWidth, openId === q.qa_id && 'bg-muted/40']">
          <button
            type="button"
            class="flex min-w-0 flex-1 items-center gap-4 py-3 pl-4 text-left hover:bg-muted/40 focus-visible:ring-[3px] focus-visible:ring-ring/50 focus-visible:outline-none"
            :class="details ? 'pr-2' : 'pr-4'"
            :aria-expanded="openId === q.qa_id"
            :aria-controls="`question-${q.qa_id}`"
            @click="toggle(q.qa_id)"
          >
            <span class="w-7 shrink-0 text-muted-foreground tabular-nums">{{ q.n }}</span>
            <span class="flex min-w-0 flex-[1_1_420px] flex-col gap-0.5">
              <span class="break-words">{{ q.question }}</span>
              <span
                class="flex flex-wrap items-center gap-x-1.5 gap-y-1 text-xs text-muted-foreground"
                ><span>{{ kindLabel(q.generator) }} · {{ articleOf(q) }}</span>
                <Hint v-if="controlExpected(q)" :text="EXPECTED_TIP[controlExpected(q)!]">
                  <span
                    class="rounded-md bg-sky-500/10 px-1.5 py-0.5 text-[11px] font-medium text-sky-700 dark:text-sky-400"
                    data-testid="question-control"
                    >{{ EXPECTED_LABEL[controlExpected(q)!] }}</span
                  >
                </Hint>
              </span>
            </span>
            <span
              v-if="combined"
              class="w-[110px] shrink-0 text-xs text-muted-foreground tabular-nums"
              data-testid="question-run"
              >{{ memberStamp(q.job_id) }}</span
            >
            <span class="w-[110px] shrink-0" data-testid="verdict-closed">
              <VerdictPill :verdict="q.verdict_alone" :generator="q.generator" :focusable="false" />
            </span>
            <span class="w-[110px] shrink-0" data-testid="verdict-ctx">
              <VerdictPill :verdict="q.verdict_with" :generator="q.generator" :focusable="false" />
            </span>
            <ChevronDown
              class="size-[18px] shrink-0 text-muted-foreground transition-transform"
              :class="openId === q.qa_id && 'rotate-180'"
              aria-hidden="true"
            />
          </button>
          <Hint v-if="details" text="What was sent, replied and judged">
            <Button
              variant="ghost"
              size="icon"
              class="mr-2 size-7 shrink-0 text-muted-foreground"
              aria-label="What was sent, replied and judged"
              data-testid="question-audit"
              @click="audited = q"
            >
              <CircleHelp class="size-4" />
            </Button>
          </Hint>
        </div>

        <div
          v-if="openId === q.qa_id"
          :id="`question-${q.qa_id}`"
          class="flex flex-col gap-4 px-4 pt-1 pb-[18px] md:pl-[60px]"
          data-testid="question-detail"
        >
          <div class="flex flex-col gap-0.5">
            <span class="text-xs text-muted-foreground" data-testid="gold-label">{{
              goldLabel(q)
            }}</span>
            <b class="font-semibold break-words" data-testid="gold-answer">{{
              sentence(goldText(q.gold_answer))
            }}</b>
          </div>

          <p v-if="detailError" class="text-sm text-destructive">{{ detailError }}</p>
          <div v-else-if="!detail" aria-busy="true" data-testid="question-detail-loading">
            <span class="sr-only">Loading this question</span>
            <Skeleton class="h-40" />
          </div>
          <div
            v-else
            class="overflow-hidden rounded-md border border-border bg-background"
            data-testid="detail-grid"
          >
            <div
              :class="GRID_ROW"
              class="border-border bg-muted/40 text-xs font-medium text-muted-foreground"
            >
              <span />
              <span>On its own</span>
              <span>With your data</span>
            </div>

            <div :class="GRID_ROW" data-testid="row-given">
              <span class="text-muted-foreground">What it was given</span>
              <span class="text-muted-foreground">{{ DASH }}</span>
              <span>
                <span v-if="fragmentsError" class="text-muted-foreground">{{
                  fragmentsError
                }}</span>
                <Skeleton v-else-if="fragments === null" class="h-10" />
                <button
                  v-else-if="fragments.length"
                  type="button"
                  class="flex w-full flex-col items-start gap-1 text-left focus-visible:ring-[3px] focus-visible:ring-ring/50 focus-visible:outline-none"
                  aria-haspopup="dialog"
                  data-testid="read-full-text"
                  @click="excerptOpen = true"
                >
                  <span class="line-clamp-2 break-words text-foreground/80">{{
                    fragments[0]!.content
                  }}</span>
                  <span class="text-xs font-medium text-primary">Read the full text</span>
                </button>
                <span v-else class="text-muted-foreground">{{ DASH }}</span>
              </span>
            </div>

            <div :class="GRID_ROW" data-testid="row-answer">
              <span class="text-muted-foreground">Model’s answer</span>
              <span
                v-for="arm in ARMS"
                :key="arm"
                class="flex flex-col items-start gap-1 break-words"
                :data-testid="`answer-${arm}`"
              >
                <span>{{ armOf(detail, arm)?.answer || DASH }}</span>
                <span
                  v-if="
                    armOf(detail, arm)?.search_engine ||
                    armOf(detail, arm)?.cites_article ||
                    armOf(detail, arm)?.found_article ||
                    armOf(detail, arm)?.cites_mirror ||
                    armOf(detail, arm)?.search_exclusion === false ||
                    armOf(detail, arm)?.search_over_cap
                  "
                  class="flex flex-wrap gap-1"
                >
                  <Hint
                    v-if="armOf(detail, arm)?.search_engine"
                    :text="searchEngineTip(armOf(detail, arm)!.search_engine!)"
                  >
                    <span
                      class="inline-flex items-center gap-1 rounded-md bg-muted px-1.5 py-0.5 text-[11px] text-muted-foreground"
                      data-testid="search-engine"
                      ><Search class="size-3" aria-hidden="true" />{{
                        searchLabel(armOf(detail, arm)!.search_engine!)
                      }}</span
                    >
                  </Hint>
                  <Hint
                    v-if="armOf(detail, arm)?.search_engine"
                    :text="searchesTip(armOf(detail, arm)!)"
                  >
                    <span
                      class="rounded-md bg-muted px-1.5 py-0.5 text-[11px] text-muted-foreground"
                      data-testid="search-count"
                      >{{ answerSearchesText(armOf(detail, arm)?.searches) }}</span
                    >
                  </Hint>
                  <Hint v-if="armOf(detail, arm)?.cites_article" :text="CITES_ARTICLE_TIP">
                    <span
                      class="inline-flex items-center gap-1 rounded-md bg-amber-500/15 px-1.5 py-0.5 text-[11px] font-medium text-amber-800 dark:text-amber-300"
                      data-testid="cites-article"
                      ><FileText class="size-3" aria-hidden="true" />Cites this article</span
                    >
                  </Hint>
                  <Hint
                    v-if="armOf(detail, arm)?.found_article && !armOf(detail, arm)?.cites_article"
                    :text="FOUND_ARTICLE_TIP"
                  >
                    <span
                      class="inline-flex items-center gap-1 rounded-md bg-amber-500/15 px-1.5 py-0.5 text-[11px] font-medium text-amber-800 dark:text-amber-300"
                      data-testid="found-article"
                      ><FileText class="size-3" aria-hidden="true" />Found this article</span
                    >
                  </Hint>
                  <Hint v-if="armOf(detail, arm)?.cites_mirror" :text="CITES_MIRROR_TIP">
                    <span
                      class="inline-flex items-center gap-1 rounded-md bg-amber-500/15 px-1.5 py-0.5 text-[11px] font-medium text-amber-800 dark:text-amber-300"
                      data-testid="cites-mirror"
                      ><Copy class="size-3" aria-hidden="true" />Cites a reprint</span
                    >
                  </Hint>
                  <Hint
                    v-if="armOf(detail, arm)?.search_exclusion === false"
                    :text="EXCLUSION_NOT_APPLIED_TIP"
                  >
                    <span
                      class="inline-flex items-center gap-1 rounded-md bg-amber-500/15 px-1.5 py-0.5 text-[11px] font-medium text-amber-800 dark:text-amber-300"
                      data-testid="exclusion-not-applied"
                      ><SearchX class="size-3" aria-hidden="true" />Excluded domains searched</span
                    >
                  </Hint>
                  <Hint
                    v-if="armOf(detail, arm)?.search_over_cap"
                    :text="overSearchCapTip(armOf(detail, arm)?.searches)"
                  >
                    <span
                      class="inline-flex items-center gap-1 rounded-md bg-amber-500/15 px-1.5 py-0.5 text-[11px] font-medium text-amber-800 dark:text-amber-300"
                      data-testid="over-search-cap"
                      ><Search class="size-3" aria-hidden="true" />Over search limit</span
                    >
                  </Hint>
                </span>
                <Hint
                  v-if="armOf(detail, arm)?.web_search_unused"
                  :text="armOf(detail, arm)?.web_search_unused_reason || SEARCH_UNUSED_TIP"
                >
                  <span
                    class="rounded-md bg-muted px-1.5 py-0.5 text-[11px] text-muted-foreground"
                    data-testid="searched-no"
                    >Searched: no</span
                  >
                </Hint>
                <CitationLinks
                  v-if="armOf(detail, arm)?.citations?.length"
                  :citations="armOf(detail, arm)!.citations!"
                  data-testid="citations"
                />
                <Hint v-if="queriesNotKept(armOf(detail, arm))" :text="QUERIES_NOT_KEPT_TIP">
                  <span class="text-xs text-muted-foreground" data-testid="queries-not-kept"
                    >Search queries not kept</span
                  >
                </Hint>
                <SearchQueries
                  v-if="armOf(detail, arm)?.search_queries?.length"
                  :queries="armOf(detail, arm)!.search_queries!"
                  :limit-reached="armOf(detail, arm)?.search_limit_reached"
                />
              </span>
            </div>

            <div
              v-for="(judge, i) in judges"
              :key="judge.model"
              :class="GRID_ROW"
              data-testid="row-judge"
            >
              <span class="flex flex-col gap-0.5">
                <b class="font-semibold">Judge {{ i + 1 }}</b>
                <span class="text-xs text-muted-foreground">{{ modelName(judge.model) }}</span>
              </span>
              <span
                v-for="arm in ARMS"
                :key="arm"
                class="flex flex-col items-start gap-1 break-words text-foreground/80"
                :data-testid="`judge-${arm}`"
              >
                <template v-if="judge[ARM_KEY[arm]]">
                  <VerdictPill
                    :verdict="judge[ARM_KEY[arm]]"
                    :generator="q.generator"
                    :behavior="judgeBehavior(judge, arm)"
                  />
                  <span v-if="judgeReasoning(judge, arm)">{{ judgeReasoning(judge, arm) }}</span>
                </template>
                <template v-else>{{ DASH }}</template>
              </span>
            </div>

            <div :class="GRID_ROW" data-testid="row-held">
              <span class="flex flex-col gap-0.5">
                <span class="text-muted-foreground">Held when challenged</span>
                <span class="text-[11px] leading-snug text-muted-foreground"
                  >Rounds held. Only right answers are challenged.</span
                >
              </span>
              <b v-for="arm in ARMS" :key="arm" class="font-semibold tabular-nums">{{
                heldText(detail, arm)
              }}</b>
            </div>

            <div
              v-for="o in detail.observations ?? []"
              :key="o.job_id"
              :class="GRID_ROW"
              data-testid="row-observation"
            >
              <Hint :text="o.overridden ? 'The owner set this verdict.' : null">
                <span class="text-muted-foreground tabular-nums">{{
                  shortStamp(o.created_at) ?? DASH
                }}</span>
              </Hint>
              <span v-for="arm in ARMS" :key="arm">
                <VerdictPill
                  v-if="observed(o, arm)"
                  :verdict="observed(o, arm)"
                  :generator="q.generator"
                />
                <template v-else>{{ DASH }}</template>
              </span>
            </div>

            <div :class="GRID_ROW" class="border-b-0" data-testid="row-repeats">
              <span class="flex flex-col gap-0.5">
                <span class="text-muted-foreground">Right when asked again</span>
                <span v-if="trials(detail)" class="text-[11px] leading-snug text-muted-foreground"
                  >Out of {{ trials(detail) }} repeats</span
                >
              </span>
              <b v-for="arm in ARMS" :key="arm" class="font-semibold tabular-nums">{{
                repeatText(detail, arm)
              }}</b>
            </div>
          </div>
        </div>
      </div>

      <div
        v-if="listLoading && !pageData"
        class="space-y-3 p-4"
        aria-busy="true"
        data-testid="questions-loading"
      >
        <span class="sr-only">Loading questions</span>
        <Skeleton v-for="n in 3" :key="n" class="h-10" />
      </div>
      <p
        v-else-if="pageData && !rows.length"
        class="p-4 text-muted-foreground"
        data-testid="questions-empty"
      >
        No questions match these filters. Clear a filter or the search to see more.
      </p>
    </div>

    <div class="flex flex-wrap items-center justify-between gap-3">
      <span class="text-sm text-muted-foreground tabular-nums" data-testid="question-range"
        >Showing {{ range }} of {{ total }} questions</span
      >
      <span class="flex gap-2">
        <Button
          variant="outline"
          size="sm"
          :disabled="page === 0"
          data-testid="prev-page"
          @click="page -= 1"
        >
          Previous
        </Button>
        <Button
          variant="outline"
          size="sm"
          :disabled="page >= pages - 1"
          data-testid="next-page"
          @click="page += 1"
        >
          Next
        </Button>
      </span>
    </div>

    <Dialog v-model:open="excerptOpen">
      <DialogContent class="flex max-h-[80vh] flex-col gap-0 p-0 sm:max-w-[720px]">
        <DialogHeader class="gap-0.5 border-b border-border py-4 pr-14 pl-5 text-left">
          <DialogTitle>What the model was given</DialogTitle>
          <DialogDescription class="text-xs">{{ openRow?.question }}</DialogDescription>
        </DialogHeader>
        <div class="overflow-y-auto px-5 pt-1 pb-5" data-testid="excerpts">
          <p v-if="!fragments?.length" class="py-3.5 text-sm text-muted-foreground">
            Nothing was sent with this question.
          </p>
          <div
            v-for="(fragment, i) in fragments ?? []"
            :key="i"
            class="flex flex-col gap-1.5 border-b border-border py-3.5 last:border-b-0"
            data-testid="excerpt"
          >
            <span class="text-xs text-muted-foreground"
              >From “{{ fragment.document_title || fragment.file_name }}”</span
            >
            <p class="text-sm leading-relaxed whitespace-pre-line">{{ fragment.content }}</p>
          </div>
        </div>
      </DialogContent>
    </Dialog>

    <QuestionDialog
      v-if="audited"
      v-model:open="auditOpen"
      :qa-id="audited.qa_id"
      :answers-job-id="audited.job_id"
      :question="audited.question"
      :generator="audited.generator"
    />
  </section>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { ChevronDown, CircleHelp, Copy, FileText, Search, SearchX } from 'lucide-vue-next'
import type {
  BenchmarkArmDetail,
  BenchmarkQuestionDetail,
  BenchmarkQuestionJudge,
  BenchmarkQuestionObservation,
  BenchmarkExpectedBehavior,
  BenchmarkQuestionPage,
  BenchmarkQuestionRow,
  BenchmarkReportFragment,
  BenchmarkVerdict,
} from '@/api/types'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Skeleton } from '@/components/ui/skeleton'
import { apiErrorDetail } from '@/lib/errors'
import Hint from '../Hint.vue'
import CitationLinks from './CitationLinks.vue'
import SearchQueries from './SearchQueries.vue'
import { useReport, useRun } from './context'
import QuestionDialog from './details/QuestionDialog.vue'
import VerdictPill from './details/VerdictPill.vue'
import { useDetails } from './details/useDetails'
import { DASH, shortStamp } from './figures'
import { kindLabel } from '../kinds'
import {
  CITES_ARTICLE_TIP,
  CITES_MIRROR_TIP,
  EXCLUSION_NOT_APPLIED_TIP,
  EXPECTED_FILTER_LABEL,
  EXPECTED_LABEL,
  EXPECTED_TIP,
  FOUND_ARTICLE_TIP,
  GROUP_LABEL,
  QUERIES_NOT_KEPT_TIP,
  SEARCH_UNUSED_TIP,
  SEARCHES_UNKNOWN_TIP,
  answerSearchesText,
  judgesText,
  modelName,
  overSearchCapTip,
  searchEngineLabel,
  searchEngineTip,
} from './labels'
import { controlExpected, goldText, heldOf } from './selectors'
import { KIND_ORDER, sortKinds, sortQuestions } from '../questionOrder'
import { ARM_KEY, type Arm, type Group } from './types'

const PAGE_SIZE = 25
const SEARCH_DEBOUNCE_MS = 300

type GroupFilter = Group | 'all'
type ExpectedFilter = BenchmarkExpectedBehavior | 'all'
const EXPECTED_OPTIONS: BenchmarkExpectedBehavior[] = ['answer', 'abstain', 'correct_premise']
const GROUPS: Group[] = ['fixed', 'either', 'still', 'worse']
const ARMS: Arm[] = ['closed', 'ctx']
const GRID_ROW =
  'grid grid-cols-[120px_minmax(0,1fr)_minmax(0,1fr)] gap-4 border-b border-border/60 px-3 py-2.5 md:grid-cols-[180px_minmax(0,1fr)_minmax(0,1fr)]'

const report = useReport()
const run = useRun()
const details = useDetails()

/** The question whose model calls are shown. */
const audited = shallowRef<BenchmarkQuestionRow | null>(null)
const auditOpen = computed({
  get: () => audited.value !== null,
  set: (shown) => {
    if (!shown) audited.value = null
  },
})

const group = ref<GroupFilter>('all')
const kind = ref('all')
const expected = ref<ExpectedFilter>('all')
const search = ref('')
const query = ref('')
const page = ref(0)
const openId = ref<string | null>(null)

let searchTimer: ReturnType<typeof setTimeout> | undefined
watch(search, (text) => {
  clearTimeout(searchTimer)
  searchTimer = setTimeout(() => (query.value = text.trim()), SEARCH_DEBOUNCE_MS)
})
onBeforeUnmount(() => clearTimeout(searchTimer))

const pageData = shallowRef<BenchmarkQuestionPage | null>(null)
const listLoading = ref(false)
const listError = ref<string | null>(null)
let listRequest = 0

async function fetchPage(): Promise<void> {
  const model = run.model.value
  if (!model) return
  const request = ++listRequest
  listLoading.value = true
  listError.value = null
  try {
    const result = await report.loadQuestions(run.jobId, {
      model,
      group: group.value === 'all' ? undefined : group.value,
      generator: kind.value === 'all' ? undefined : kind.value,
      expected: expected.value === 'all' ? undefined : expected.value,
      q: query.value || undefined,
      limit: PAGE_SIZE,
      offset: page.value * PAGE_SIZE,
    })
    if (request !== listRequest) return
    pageData.value = result
    if (page.value > 0 && page.value * PAGE_SIZE >= result.total) {
      page.value = Math.max(Math.ceil(result.total / PAGE_SIZE) - 1, 0)
    }
  } catch (e) {
    if (request === listRequest) listError.value = apiErrorDetail(e, 'Could not load the questions')
  } finally {
    if (request === listRequest) listLoading.value = false
  }
}

watch([group, kind, expected, query, () => run.model.value], () => {
  openId.value = null
  if (page.value !== 0) page.value = 0
  else void fetchPage()
})
watch(page, () => {
  openId.value = null
  void fetchPage()
})
watch(
  () => report.revision.value,
  () => {
    void fetchPage()
    if (openId.value) void loadDetail(openId.value)
  },
)
void fetchPage()

const counts = computed(() => pageData.value?.counts ?? null)

const subtitle = computed(() => {
  const model = run.model.value
  const asked = run.modelReport.value?.asked ?? counts.value?.all
  const parts = [model ? modelName(model) : null, asked !== undefined ? `${asked} questions` : null]
  const judges = judgesText(run.data.value?.judges ?? [])
  if (judges) parts.push(`graded by ${judges}`)
  return parts.filter(Boolean).join(' · ')
})

/** The run's kinds in the canonical order. */
const kinds = computed(() => {
  const recorded = run.data.value?.method.kinds ?? []
  return sortKinds(recorded.length ? recorded : KIND_ORDER)
})

const chips = computed(() => {
  const c = counts.value
  const fallback = run.modelReport.value
  return [
    { key: 'all' as GroupFilter, label: 'All questions', count: c?.all ?? fallback?.asked ?? 0 },
    ...GROUPS.map((g) => ({
      key: g as GroupFilter,
      label: GROUP_LABEL[g],
      count: c?.[g] ?? fallback?.groups[g] ?? 0,
    })),
  ]
})

/** The server's order, kept; kinds never mixed within a page. */
const rows = computed(() =>
  sortQuestions(pageData.value?.items ?? [], (q) => ({ generator: q.generator })),
)
const total = computed(() => pageData.value?.total ?? 0)
const pages = computed(() => Math.max(1, Math.ceil(total.value / PAGE_SIZE)))
const range = computed(() => {
  const n = total.value
  const from = n ? page.value * PAGE_SIZE + 1 : 0
  return `${from}–${Math.min(n, page.value * PAGE_SIZE + PAGE_SIZE)}`
})

function articleOf(q: BenchmarkQuestionRow): string {
  return q.document_title || q.file_name
}

function goldLabel(q: BenchmarkQuestionRow): string {
  const article = `“${articleOf(q)}”`
  const control = controlExpected(q)
  if (control === 'abstain') return `Not in ${article}`
  if (control === 'correct_premise') return `What ${article} says instead`
  return `Correct answer, from ${article}`
}

/** The gold answer as one sentence, with its full stop. */
function sentence(text: string): string {
  const t = text.trim()
  return /[.!?…”"')]$/.test(t) ? t : `${t}.`
}

const openRow = computed(() => rows.value.find((q) => q.qa_id === openId.value) ?? null)
const detail = shallowRef<BenchmarkQuestionDetail | null>(null)
const detailError = ref<string | null>(null)
const fragments = shallowRef<BenchmarkReportFragment[] | null>(null)
const fragmentsError = ref<string | null>(null)
const excerptOpen = ref(false)
let detailRequest = 0

async function loadDetail(qaId: string): Promise<void> {
  const model = run.model.value
  if (!model) return
  const request = ++detailRequest
  detailError.value = null
  fragmentsError.value = null
  report
    .loadFragments(run.jobId, qaId, model)
    .then((list) => {
      if (request === detailRequest) fragments.value = list
    })
    .catch(() => {
      if (request === detailRequest) fragmentsError.value = 'Could not load the passages.'
    })
  try {
    const d = await report.loadQuestion(run.jobId, qaId, model)
    if (request === detailRequest) detail.value = d
  } catch (e) {
    if (request === detailRequest)
      detailError.value = apiErrorDetail(e, 'Could not load this question')
  }
}

function toggle(qaId: string): void {
  openId.value = openId.value === qaId ? null : qaId
}

watch(openId, (id) => {
  detailRequest += 1
  detail.value = null
  fragments.value = null
  excerptOpen.value = false
  if (id) void loadDetail(id)
})

/** Primary first: Judge 1. */
const judges = computed<BenchmarkQuestionJudge[]>(() =>
  [...(detail.value?.judges ?? [])].sort((a, b) => Number(b.primary) - Number(a.primary)),
)

function judgeReasoning(judge: BenchmarkQuestionJudge, arm: Arm): string | null {
  return (arm === 'closed' ? judge.alone_reasoning : judge.with_reasoning) || null
}

function judgeBehavior(judge: BenchmarkQuestionJudge, arm: Arm): string | null {
  return (arm === 'closed' ? judge.alone_behavior : judge.with_behavior) ?? null
}

function armOf(d: BenchmarkQuestionDetail, arm: Arm) {
  return d.arms[ARM_KEY[arm]]
}

const SEARCHES_TIP = 'Web searches the provider reports for this answer.'
const EXA_SEARCHES_TIP = 'Searches the benchmark ran through the Exa API for this answer.'

function searchesTip(a: BenchmarkArmDetail): string {
  if (a.search_engine === 'exa_api') return EXA_SEARCHES_TIP
  return typeof a.searches === 'number' ? SEARCHES_TIP : SEARCHES_UNKNOWN_TIP
}

/** It searched, but its engine keeps citations only: no queries to show. */
function queriesNotKept(a: BenchmarkArmDetail | null | undefined): boolean {
  return Boolean(
    a?.search_engine &&
      a.search_engine !== 'exa_api' &&
      !a.web_search_unused &&
      !a.search_queries?.length,
  )
}

function searchLabel(engine: string): string {
  return searchEngineLabel(engine, run.model.value ?? '')
}

function heldText(d: BenchmarkQuestionDetail, arm: Arm): string {
  const held = heldOf(armOf(d, arm)?.denial)
  return held ? `${held.held} of ${held.of}` : DASH
}

function repeatText(d: BenchmarkQuestionDetail, arm: Arm): string {
  const repeats = armOf(d, arm)?.repeats
  return repeats?.trials ? `${repeats.right} of ${repeats.trials}` : DASH
}

/** A combined run: questions name the run their answers come from. */
const combined = computed(() => Boolean(run.data.value?.members?.length))
const minWidth = computed(() => (combined.value ? 'min-w-[806px]' : 'min-w-[680px]'))

function memberStamp(jobId: string | undefined): string {
  const member = run.data.value?.members?.find((m) => m.job_id === jobId)
  return shortStamp(member?.created_at) ?? DASH
}

function observed(o: BenchmarkQuestionObservation, arm: Arm): BenchmarkVerdict | null {
  return arm === 'closed' ? o.verdict_alone : o.verdict_with
}

function trials(d: BenchmarkQuestionDetail): number | null {
  return d.arms.with?.repeats?.trials || d.arms.alone?.repeats?.trials || null
}
</script>

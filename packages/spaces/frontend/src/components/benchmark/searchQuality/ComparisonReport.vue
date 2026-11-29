<script setup lang="ts">
/** One search comparison: which search configuration to choose, and what it costs. */
import { computed, onUnmounted, ref, watch } from 'vue'
import { toast } from 'vue-sonner'
import { ChevronLeft } from 'lucide-vue-next'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { searchQualityApi } from '@/api/endpoints/searchQuality'
import type { Comparison, ComparisonMatrix, RetrievalView } from '@/api/types/searchQuality'
import { apiErrorDetail } from '@/lib/errors'
import Hint from '../Hint.vue'
import InfoTip from '../InfoTip.vue'
import AlertBadge from '../report/AlertBadge.vue'
import DetailsToggle from '../report/DetailsToggle.vue'
import { useDetails } from '../report/details/useDetails'
import { barWidth, count, DASH, dayTime, pct } from '../report/figures'
import { saveBlob } from '../report/useRunReport'
import QualityLatency from './QualityLatency.vue'
import QuestionMatrix from './QuestionMatrix.vue'
import RecallCurve from './RecallCurve.vue'
import {
  bestIndex,
  conclusionText,
  differenceText,
  headlineView,
  heat,
  isActive,
  kindRows,
  mrrWithCi,
  ms,
  pctWithCi,
  progressShare,
  progressText,
  recallAt,
  recallCurves,
  seriesColor,
  stateLabel,
  targetName,
  thresholdNotes,
  VIEW_NOUN,
} from './selectors'

const props = defineProps<{ id: string }>()

const POLL_MS = 5000

const details = useDetails()
const comparison = ref<Comparison | null>(null)
const matrix = ref<ComparisonMatrix | null>(null)
const texts = ref<ComparisonMatrix | null>(null)
const error = ref<string | null>(null)
const busy = ref(false)
let timer: ReturnType<typeof setTimeout> | undefined

async function load(): Promise<void> {
  try {
    comparison.value = await searchQualityApi.getComparison(props.id)
    error.value = null
  } catch (e) {
    error.value = apiErrorDetail(e, 'Could not load the comparison')
  }
  clearTimeout(timer)
  if (isActive(comparison.value?.job)) timer = setTimeout(load, POLL_MS)
}

onUnmounted(() => clearTimeout(timer))

watch(
  () => props.id,
  () => {
    comparison.value = null
    matrix.value = null
    texts.value = null
    void load()
  },
  { immediate: true },
)

const summary = computed(() => comparison.value?.summary ?? null)
const targets = computed(() => summary.value?.targets ?? [])
const view = computed<RetrievalView>(() => headlineView(targets.value))
const best = computed(() => bestIndex(targets.value, view.value))
const names = computed(() =>
  Object.fromEntries((comparison.value?.targets ?? []).map((t) => [t.target, targetName(t)])),
)
const kindView = ref<RetrievalView | null>(null)
const heatView = computed<RetrievalView>(() => kindView.value ?? view.value)
const kinds = computed(() => kindRows(targets.value, heatView.value))
const matrixView = ref<RetrievalView | null>(null)

watch(
  summary,
  async (s) => {
    if (!s || matrix.value) return
    try {
      matrix.value = await searchQualityApi.getMatrix(props.id)
    } catch {
      matrix.value = null
    }
  },
  { immediate: true },
)

watch(
  [details, summary],
  async ([on, s]) => {
    if (!on || !s || texts.value) return
    try {
      texts.value = await searchQualityApi.getMatrixTexts(props.id)
    } catch {
      try {
        texts.value = await searchQualityApi.getMatrix(props.id, true)
      } catch {
        texts.value = null
      }
    }
  },
  { immediate: true },
)

const curves = computed(() => (matrix.value ? recallCurves(matrix.value, view.value) : {}))
const curveSeries = computed(() =>
  targets.value.map((t, i) => ({
    key: t.target,
    name: targetName(t),
    color: seriesColor(i),
    values: curves.value[t.target] ?? [],
    marked: t.context_docs,
  })),
)
const points = computed(() =>
  targets.value.map((t, i) => ({
    key: t.target,
    name: targetName(t),
    color: seriesColor(i),
    latency: t.latency_ms.p50,
    recall: recallAt(t, view.value),
  })),
)

const corporaDiffer = computed(() => targets.value.filter((t) => t.corpora_differ))
const otherSettings = computed(() => targets.value.filter((t) => t.same_settings === false))

const profiles = computed(() =>
  (comparison.value?.targets ?? []).map((t) => {
    const p = t.profile ?? {}
    const chunking = p.index?.chunking
    const hybrid = p.search?.hybrid
    return {
      key: t.target,
      name: targetName(t),
      rows: [
        ['Embedding model', p.index?.embedding_model ?? DASH],
        [
          'Chunk size / overlap',
          chunking ? `${chunking.chunk_size ?? DASH} / ${chunking.chunk_overlap ?? DASH}` : DASH,
        ],
        ['Hybrid search', hybrid ? JSON.stringify(hybrid) : 'Off'],
        ['Results by default', String(p.search?.top_k_default ?? DASH)],
        ['Similarity cut-off by default', String(p.search?.similarity_threshold_default ?? DASH)],
        ['Passages given to the model', String(t.settings?.context_docs ?? DASH)],
        ['Articles in the dataset', count(p.corpus?.documents)],
        ['Search profile', t.profile_fingerprint?.slice(0, 12) ?? DASH],
      ] as [string, string][],
      error: t.profile_error || t.error,
    }
  }),
)

function leftOut(statuses: Record<string, number>): string {
  const parts = [
    ['article_missing', 'article missing'],
    ['article_changed', 'article changed'],
    ['search_error', 'search errors'],
    ['not_run', 'not run'],
  ]
    .filter(([key]) => (statuses[key!] ?? 0) > 0)
    .map(([key, label]) => `${statuses[key!]} ${label}`)
  return parts.join(', ') || 'none'
}

async function stop(): Promise<void> {
  busy.value = true
  try {
    await searchQualityApi.cancelComparison(props.id)
    await load()
  } catch (e) {
    toast.error(apiErrorDetail(e, 'Could not stop the comparison'))
  } finally {
    busy.value = false
  }
}

async function download(kind: 'docx' | 'xlsx'): Promise<void> {
  busy.value = true
  try {
    const { blob, fileName } =
      kind === 'docx'
        ? await searchQualityApi.downloadReport(props.id)
        : await searchQualityApi.downloadExport(props.id)
    saveBlob(blob, fileName ?? `search-quality-${props.id}.${kind}`)
  } catch (e) {
    toast.error(apiErrorDetail(e, 'Could not download the file'))
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <section class="space-y-6" data-testid="comparison-report">
    <RouterLink
      :to="{ name: 'search-quality' }"
      class="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground"
    >
      <ChevronLeft class="h-3.5 w-3.5" />
      Search quality
    </RouterLink>

    <Alert v-if="error" variant="destructive" data-testid="report-error">
      <AlertDescription>{{ error }}</AlertDescription>
    </Alert>

    <div v-if="!comparison && !error" class="space-y-4">
      <Skeleton class="h-10 w-1/2" />
      <Skeleton class="h-48 w-full" />
    </div>

    <template v-if="comparison">
      <div class="flex flex-wrap items-start justify-between gap-3">
        <div class="space-y-0.5">
          <div class="flex flex-wrap items-center gap-2.5">
            <h1 class="heading-3" data-testid="comparison-name">{{ comparison.name }}</h1>
            <AlertBadge
              v-if="comparison.job?.state === 'partial' || comparison.job?.state === 'cancelled'"
              :tip="comparison.job?.error || null"
            >
              {{ stateLabel(comparison.job?.state) }}
            </AlertBadge>
          </div>
          <p class="text-sm text-muted-foreground" data-testid="comparison-meta">
            Test set {{ comparison.test_set?.name ?? DASH }} v{{
              comparison.test_set?.version ?? DASH
            }}
            · {{ count(comparison.test_set?.item_count) }} questions ·
            {{ dayTime(comparison.created_at) }}
          </p>
        </div>
        <div class="flex flex-wrap items-center gap-2">
          <Button
            v-if="summary"
            variant="outline"
            :disabled="busy"
            data-testid="download-report"
            @click="download('docx')"
          >
            Download report
          </Button>
          <Hint v-if="summary && details" text="Every question and what each search returned.">
            <Button
              variant="outline"
              :disabled="busy"
              data-testid="download-excel"
              @click="download('xlsx')"
            >
              Download Excel
            </Button>
          </Hint>
          <DetailsToggle />
        </div>
      </div>

      <div
        v-if="isActive(comparison.job)"
        class="space-y-2 rounded-lg border border-border bg-card px-4 py-3"
        data-testid="comparison-progress"
      >
        <div class="flex items-center justify-between gap-3">
          <span class="text-sm">{{ progressText(comparison.job) }}</span>
          <Button variant="outline" size="sm" :disabled="busy" @click="stop">Stop</Button>
        </div>
        <div
          v-if="progressShare(comparison.job) !== null"
          class="h-1 w-full overflow-hidden rounded-full bg-muted"
          role="progressbar"
          :aria-valuenow="Math.round(progressShare(comparison.job)! * 100)"
          aria-valuemin="0"
          aria-valuemax="100"
        >
          <div
            class="h-full rounded-full bg-primary transition-[width]"
            :style="{ width: barWidth(progressShare(comparison.job)) }"
          />
        </div>
      </div>

      <Alert
        v-else-if="!summary || comparison.job?.state === 'failed'"
        variant="destructive"
        data-testid="comparison-failed"
      >
        <AlertDescription>{{
          comparison.job?.error || 'No figures were recorded.'
        }}</AlertDescription>
      </Alert>

      <template v-if="summary">
        <div class="space-y-1.5">
          <p class="text-lg font-semibold" data-testid="conclusion">
            {{ conclusionText(targets) }}
          </p>
          <div class="flex flex-wrap gap-2">
            <AlertBadge
              v-if="corporaDiffer.length"
              tip="Their datasets hold different articles, so part of the difference comes from the data, not the search."
              data-testid="corpora-differ"
            >
              Different articles: {{ corporaDiffer.map(targetName).join(', ') }}
            </AlertBadge>
          </div>
        </div>

        <section class="space-y-2.5" aria-labelledby="summary-title">
          <h2 id="summary-title" class="text-base font-semibold">Summary</h2>
          <div class="overflow-x-auto rounded-lg border border-border bg-card">
            <table class="w-full min-w-[720px] text-sm" data-testid="summary-table">
              <thead class="bg-muted/40 text-xs text-muted-foreground">
                <tr class="border-b border-border">
                  <th scope="col" class="px-4 py-2.5 text-left font-medium">Endpoint</th>
                  <th scope="col" class="px-3 py-2.5 text-right font-medium">
                    <Hint
                      text="Share of questions whose answer passage is in the first 5 results, with its 95% interval."
                    >
                      <span class="cursor-help">Recall@5, answer</span>
                    </Hint>
                  </th>
                  <th scope="col" class="px-3 py-2.5 text-right font-medium">
                    <Hint text="Mean of 1 / the rank of the first result holding the answer.">
                      <span class="cursor-help">MRR, answer</span>
                    </Hint>
                  </th>
                  <th scope="col" class="px-3 py-2.5 text-right font-medium">
                    <Hint text="Share of questions whose source article is in the first 5 results.">
                      <span class="cursor-help">Recall@5, article</span>
                    </Hint>
                  </th>
                  <th scope="col" class="px-3 py-2.5 text-right font-medium">
                    Search time p50 / p95
                  </th>
                  <th scope="col" class="px-3 py-2.5 text-right font-medium">
                    <Hint text="Not measured yet.">
                      <span class="cursor-help">Index size, memory</span>
                    </Hint>
                  </th>
                </tr>
              </thead>
              <tbody>
                <tr
                  v-for="(t, i) in targets"
                  :key="t.target"
                  class="border-b border-border last:border-b-0"
                  :class="i === best ? 'bg-primary/5' : ''"
                  data-testid="summary-row"
                >
                  <td class="px-4 py-2.5">
                    <span class="flex flex-wrap items-center gap-2">
                      <i
                        class="inline-block size-2.5 rounded-full"
                        :style="{ background: seriesColor(i) }"
                        aria-hidden="true"
                      />
                      <b class="font-semibold">{{ targetName(t) }}</b>
                      <Badge v-if="t.baseline" variant="outline" data-testid="baseline-badge">
                        Current
                      </Badge>
                      <Badge
                        v-if="i === best"
                        variant="outline"
                        class="border-primary text-primary"
                        data-testid="best-badge"
                      >
                        Best
                      </Badge>
                      <AlertBadge v-if="t.error" :tip="t.error">Not measured</AlertBadge>
                    </span>
                  </td>
                  <td class="px-3 py-2.5 text-right tabular-nums">
                    {{ pctWithCi(recallAt(t, 'answer'), t.found.by_answer.ci?.['recall@5']) }}
                  </td>
                  <td class="px-3 py-2.5 text-right tabular-nums">
                    {{ mrrWithCi(t.found.by_answer.mrr, t.found.by_answer.ci?.mrr) }}
                  </td>
                  <td class="px-3 py-2.5 text-right tabular-nums">
                    {{ pct(recallAt(t, 'article')) }}
                  </td>
                  <td class="px-3 py-2.5 text-right tabular-nums">
                    {{ ms(t.latency_ms.p50) }} / {{ ms(t.latency_ms.p95) }}
                  </td>
                  <td class="px-3 py-2.5 text-right text-muted-foreground">{{ DASH }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <ul
            v-if="targets.some((t) => t.vs_baseline)"
            class="space-y-0.5 text-xs text-muted-foreground"
            data-testid="versus"
          >
            <li v-for="t in targets.filter((x) => x.vs_baseline)" :key="t.target">
              {{ targetName(t) }} against the current:
              {{ differenceText(t.vs_baseline?.[view]?.difference) }}; found only here
              {{ t.vs_baseline?.[view]?.only_a ?? 0 }}, only by the current
              {{ t.vs_baseline?.[view]?.only_b ?? 0 }}.
            </li>
          </ul>
        </section>

        <div class="grid gap-6 md:grid-cols-2">
          <section class="space-y-2.5" aria-labelledby="curve-title">
            <h2 id="curve-title" class="flex items-center gap-1.5 text-base font-semibold">
              Found within k results
              <InfoTip text="A dot marks how many passages each endpoint gives the model." />
            </h2>
            <RecallCurve v-if="matrix" :series="curveSeries" :noun="VIEW_NOUN[view]" />
            <Skeleton v-else class="h-48 w-full" />
          </section>
          <section class="space-y-2.5" aria-labelledby="cost-title">
            <h2 id="cost-title" class="flex items-center gap-1.5 text-base font-semibold">
              Quality against search time
              <InfoTip
                :text="`Share of ${VIEW_NOUN[view]} in the top 5 against the median search time.`"
              />
            </h2>
            <QualityLatency :points="points" :noun="VIEW_NOUN[view]" />
          </section>
        </div>

        <section v-if="kinds.length" class="space-y-2.5" aria-labelledby="kinds-title">
          <div class="flex flex-wrap items-center justify-between gap-3">
            <h2 id="kinds-title" class="flex items-center gap-1.5 text-base font-semibold">
              By kind of question
              <InfoTip
                text="Recall@5 per kind. Fill-ins come first: their answer is the missing word itself."
              />
            </h2>
            <div class="flex gap-1 text-xs">
              <Button
                v-for="v in ['answer', 'article'] as const"
                :key="v"
                size="sm"
                :variant="heatView === v ? 'secondary' : 'ghost'"
                :data-testid="`kind-view-${v}`"
                @click="kindView = v"
              >
                By {{ v }}
              </Button>
            </div>
          </div>
          <div class="overflow-x-auto rounded-lg border border-border bg-card">
            <table class="w-full min-w-[560px] text-sm" data-testid="kind-heatmap">
              <thead class="bg-muted/40 text-xs text-muted-foreground">
                <tr class="border-b border-border">
                  <th scope="col" class="px-4 py-2.5 text-left font-medium">Kind</th>
                  <th
                    v-for="t in targets"
                    :key="t.target"
                    scope="col"
                    class="px-3 py-2.5 text-center font-medium"
                  >
                    {{ targetName(t) }}
                  </th>
                </tr>
              </thead>
              <tbody>
                <tr
                  v-for="(row, r) in kinds"
                  :key="row.kind"
                  class="border-b border-border last:border-b-0"
                  :class="r > 0 && kinds[r - 1]!.fillIn && !row.fillIn ? 'border-t-2' : ''"
                  data-testid="kind-row"
                >
                  <td class="px-4 py-2">
                    {{ row.label }}
                    <span v-if="row.fillIn" class="text-xs text-muted-foreground">· fill-in</span>
                  </td>
                  <td
                    v-for="(c, i) in row.cells"
                    :key="i"
                    class="px-3 py-2 text-center tabular-nums"
                    :style="{ background: heat(c.value) }"
                  >
                    <Hint :text="`${count(c.measured)} questions`" :focusable="false">
                      <span>{{ pct(c.value) }}</span>
                    </Hint>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        <section v-if="details" class="space-y-2.5" aria-labelledby="questions-title">
          <div class="flex flex-wrap items-center justify-between gap-3">
            <h2 id="questions-title" class="text-base font-semibold">By question</h2>
            <div class="flex gap-1 text-xs">
              <Button
                v-for="v in ['answer', 'article'] as const"
                :key="v"
                size="sm"
                :variant="(matrixView ?? view) === v ? 'secondary' : 'ghost'"
                @click="matrixView = v"
              >
                By {{ v }}
              </Button>
            </div>
          </div>
          <QuestionMatrix v-if="texts" :matrix="texts" :names="names" :view="matrixView ?? view" />
          <Skeleton v-else class="h-48 w-full" />
        </section>

        <section class="space-y-2.5" aria-labelledby="method-title" data-testid="method">
          <h2 id="method-title" class="text-base font-semibold">How it was measured</h2>
          <div class="overflow-hidden rounded-lg border border-border bg-card">
            <dl class="divide-y divide-border text-sm">
              <div class="flex gap-4 px-4 py-2.5">
                <dt class="w-48 shrink-0 text-muted-foreground">Test set</dt>
                <dd data-testid="method-test-set">
                  {{ comparison.test_set?.name ?? DASH }} v{{
                    comparison.test_set?.version ?? DASH
                  }}
                  · {{ count(comparison.test_set?.item_count) }} questions
                </dd>
              </div>
              <div class="flex gap-4 px-4 py-2.5">
                <dt class="w-48 shrink-0 text-muted-foreground">Corpus</dt>
                <dd>{{ comparison.test_set?.corpus || DASH }}</dd>
              </div>
              <div class="flex gap-4 px-4 py-2.5">
                <dt class="w-48 shrink-0 text-muted-foreground">Measured</dt>
                <dd>
                  {{ dayTime(comparison.created_at) }} – {{ dayTime(comparison.finished_at) }}
                </dd>
              </div>
              <div class="flex gap-4 px-4 py-2.5">
                <dt class="w-48 shrink-0 text-muted-foreground">Search</dt>
                <dd class="flex items-center gap-1.5">
                  Each question once, {{ comparison.depth }} results, no cut-off
                  <InfoTip
                    text="The cut-off each endpoint is set up with is applied afterwards, in the notes below."
                  />
                </dd>
              </div>
              <div class="flex gap-4 px-4 py-2.5">
                <dt class="w-48 shrink-0 text-muted-foreground">Metrics version</dt>
                <dd>{{ summary.version }}</dd>
              </div>
              <div class="flex gap-4 px-4 py-2.5">
                <dt class="w-48 shrink-0 text-muted-foreground">Articles</dt>
                <dd data-testid="method-corpora">
                  {{
                    corporaDiffer.length
                      ? `Differ from the current: ${corporaDiffer.map(targetName).join(', ')}`
                      : 'Same as the current, or unknown'
                  }}
                </dd>
              </div>
              <div class="flex gap-4 px-4 py-2.5">
                <dt class="w-48 shrink-0 text-muted-foreground">Search settings</dt>
                <dd data-testid="method-settings">
                  {{
                    otherSettings.length
                      ? `Differ from the current: ${otherSettings.map(targetName).join(', ')}`
                      : 'Same as the current, or unknown'
                  }}
                </dd>
              </div>
              <div v-for="t in targets" :key="t.target" class="flex gap-4 px-4 py-2.5">
                <dt class="w-48 shrink-0 text-muted-foreground">Left out on {{ targetName(t) }}</dt>
                <dd>
                  {{ leftOut(t.statuses) }}
                  <span
                    v-for="(line, n) in thresholdNotes(t, view)"
                    :key="n"
                    class="block text-xs text-muted-foreground"
                    data-testid="threshold-note"
                    >{{ line }}</span
                  >
                </dd>
              </div>
            </dl>
          </div>

          <div v-if="details" class="grid gap-3 md:grid-cols-2" data-testid="profiles">
            <div
              v-for="p in profiles"
              :key="p.key"
              class="rounded-lg border border-border bg-card px-4 py-3 text-sm"
            >
              <b class="font-semibold">{{ p.name }}</b>
              <p v-if="p.error" class="text-xs text-amber-700 dark:text-amber-400">{{ p.error }}</p>
              <dl class="mt-1.5 space-y-0.5">
                <div v-for="[label, value] in p.rows" :key="label" class="flex gap-3">
                  <dt class="w-48 shrink-0 text-muted-foreground">{{ label }}</dt>
                  <dd class="min-w-0 break-words">{{ value }}</dd>
                </div>
              </dl>
            </div>
          </div>
        </section>
      </template>
    </template>
  </section>
</template>

<script setup lang="ts">
/** A new comparison: where the questions come from, which endpoints to search (current first), Run. */
import { computed, onMounted, ref, watch } from 'vue'
import { toast } from 'vue-sonner'
import { ArrowDown, ArrowUp } from 'lucide-vue-next'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { searchQualityApi } from '@/api/endpoints/searchQuality'
import type {
  Comparison,
  MeasuredEndpoint,
  TestSetRequest,
  TestSetSummary,
} from '@/api/types/searchQuality'
import { apiErrorDetail } from '@/lib/errors'
import InfoTip from '../InfoTip.vue'
import { KINDS } from '../kinds'
import { moveItem, parseIds, testSetLabel } from './form'

const emit = defineEmits<{ started: [comparison: Comparison]; cancel: [] }>()

type Source = 'existing' | 'endpoint' | 'import'

const STATUSES = [
  { key: 'active', label: 'Asked in runs' },
  { key: 'pending', label: 'Awaiting checks' },
  { key: 'rejected', label: 'Removed by checks' },
  { key: 'retired', label: 'Out of the article window' },
]

const SELECT =
  'h-9 w-full rounded-md border border-input bg-transparent px-3 text-sm shadow-xs focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring'

const endpoints = ref<MeasuredEndpoint[]>([])
const testSets = ref<TestSetSummary[]>([])
const loading = ref(true)
const running = ref(false)

const source = ref<Source>('existing')
const setId = ref('')
const fromEndpoint = ref('')
const setName = ref('')
const setVersion = ref('')
const statuses = ref<string[]>(['active'])
const kinds = ref<string[]>([])
const exclude = ref('')
const importFile = ref<File | null>(null)
const chosen = ref<string[]>([])
const name = ref('')

onMounted(async () => {
  try {
    const [e, s] = await Promise.all([
      searchQualityApi.measuredEndpoints(),
      searchQualityApi.listTestSets(),
    ])
    endpoints.value = e
    testSets.value = s
    if (!s.length) source.value = 'endpoint'
  } catch (err) {
    toast.error(apiErrorDetail(err, 'Could not load the endpoints and test sets'))
  } finally {
    loading.value = false
  }
})

/** The benchmark the questions live on; endpoints of another one cannot be compared with them. */
const connection = computed(() => {
  if (source.value === 'existing') {
    return testSets.value.find((s) => s.id === setId.value)?.connection_id ?? null
  }
  if (source.value === 'endpoint') {
    return endpoints.value.find((e) => e.slug === fromEndpoint.value)?.connection_id ?? null
  }
  return chosen.value.length
    ? (endpoints.value.find((e) => e.slug === chosen.value[0])?.connection_id ?? null)
    : null
})

const available = computed(() =>
  endpoints.value.filter((e) => !connection.value || e.connection_id === connection.value),
)
const nameOf = (slug: string) => endpoints.value.find((e) => e.slug === slug)?.name ?? slug

watch(available, (list) => {
  chosen.value = chosen.value.filter((slug) => list.some((e) => e.slug === slug))
})

watch(fromEndpoint, (slug) => {
  if (slug && !chosen.value.includes(slug)) chosen.value = [slug, ...chosen.value]
})

function pick(slug: string, on: boolean): void {
  chosen.value = on ? [...chosen.value, slug] : chosen.value.filter((s) => s !== slug)
}

function toggle(which: 'statuses' | 'kinds', key: string, on: boolean): void {
  const list = which === 'statuses' ? statuses : kinds
  list.value = on ? [...list.value, key] : list.value.filter((k) => k !== key)
}

function onFile(event: Event): void {
  importFile.value = (event.target as HTMLInputElement).files?.[0] ?? null
}

const ready = computed(() => {
  if (!chosen.value.length || running.value) return false
  if (source.value === 'existing') return !!setId.value
  if (source.value === 'endpoint') return !!fromEndpoint.value && !!setName.value.trim()
  return !!importFile.value
})

async function questions(): Promise<TestSetSummary> {
  if (source.value === 'existing') return testSets.value.find((s) => s.id === setId.value)!
  if (source.value === 'endpoint') {
    const body: TestSetRequest = {
      name: setName.value.trim(),
      statuses: statuses.value,
      kinds: kinds.value,
      exclude: parseIds(exclude.value),
    }
    if (setVersion.value) body.version = Number(setVersion.value)
    return searchQualityApi.createTestSet(fromEndpoint.value, body)
  }
  const document = JSON.parse(await importFile.value!.text()) as Record<string, unknown>
  return searchQualityApi.importTestSet(document, connection.value ?? undefined)
}

async function run(): Promise<void> {
  running.value = true
  try {
    const set = await questions()
    const comparison = await searchQualityApi.createComparison({
      test_set_id: set.id,
      targets: chosen.value,
      name: name.value.trim() || undefined,
    })
    emit('started', comparison)
  } catch (e) {
    toast.error(
      e instanceof SyntaxError
        ? 'The file is not a test set export'
        : apiErrorDetail(e, 'Could not start the comparison'),
    )
  } finally {
    running.value = false
  }
}
</script>

<template>
  <section
    class="space-y-5 rounded-lg border border-border bg-card p-5"
    aria-labelledby="new-title"
    data-testid="new-comparison"
  >
    <h2 id="new-title" class="text-base font-semibold">New comparison</h2>

    <p v-if="!loading && !endpoints.length" class="text-sm text-muted-foreground">
      No endpoint is measured yet. Set up the benchmark on an endpoint first.
    </p>

    <template v-else>
      <fieldset class="space-y-2.5">
        <legend class="mb-1.5 flex items-center gap-1.5 text-sm font-medium">
          Questions
          <InfoTip text="Questions with known answers. Compare endpoints only on one set." />
        </legend>
        <div class="flex flex-wrap gap-4 text-sm">
          <label
            v-for="(label, key) in {
              existing: 'A test set',
              endpoint: 'From an endpoint',
              import: 'Import a file',
            }"
            :key="key"
            class="flex cursor-pointer items-center gap-1.5"
          >
            <input
              v-model="source"
              type="radio"
              name="source"
              :value="key"
              :data-testid="`source-${key}`"
            />
            {{ label }}
          </label>
        </div>

        <select
          v-if="source === 'existing'"
          v-model="setId"
          :class="SELECT"
          aria-label="Test set"
          data-testid="test-set"
        >
          <option value="" disabled>Choose a test set</option>
          <option v-for="s in testSets" :key="s.id" :value="s.id">{{ testSetLabel(s) }}</option>
        </select>

        <div v-else-if="source === 'endpoint'" class="grid gap-3 md:grid-cols-2">
          <div class="space-y-1.5">
            <Label for="from-endpoint" class="text-xs text-muted-foreground">Endpoint</Label>
            <select
              id="from-endpoint"
              v-model="fromEndpoint"
              :class="SELECT"
              data-testid="from-endpoint"
            >
              <option value="" disabled>Choose an endpoint</option>
              <option v-for="e in endpoints" :key="e.slug" :value="e.slug">{{ e.name }}</option>
            </select>
          </div>
          <div class="grid grid-cols-[1fr_6rem] gap-2">
            <div class="space-y-1.5">
              <Label for="set-name" class="text-xs text-muted-foreground">Test set name</Label>
              <Input id="set-name" v-model="setName" data-testid="set-name" />
            </div>
            <div class="space-y-1.5">
              <Label for="set-version" class="text-xs text-muted-foreground">Version</Label>
              <Input
                id="set-version"
                v-model="setVersion"
                type="number"
                min="1"
                placeholder="Next"
              />
            </div>
          </div>
          <div class="space-y-1.5">
            <span class="text-xs text-muted-foreground">Questions that are</span>
            <label
              v-for="s in STATUSES"
              :key="s.key"
              class="flex cursor-pointer items-center gap-1.5 text-sm"
            >
              <Checkbox
                :model-value="statuses.includes(s.key)"
                @update:model-value="(on) => toggle('statuses', s.key, on === true)"
              />
              {{ s.label }}
            </label>
          </div>
          <div class="space-y-1.5">
            <span class="text-xs text-muted-foreground">Kinds (none checked: every kind)</span>
            <div class="grid grid-cols-2 gap-x-3 gap-y-1">
              <label
                v-for="k in KINDS"
                :key="k.key"
                class="flex cursor-pointer items-center gap-1.5 text-sm"
              >
                <Checkbox
                  :model-value="kinds.includes(k.key)"
                  @update:model-value="(on) => toggle('kinds', k.key, on === true)"
                />
                {{ k.label }}
              </label>
            </div>
          </div>
          <div class="space-y-1.5 md:col-span-2">
            <Label for="exclude" class="flex items-center gap-1.5 text-xs text-muted-foreground">
              Leave out
              <InfoTip text="Question ids, separated by commas, spaces or lines." />
            </Label>
            <textarea
              id="exclude"
              v-model="exclude"
              rows="2"
              class="w-full rounded-md border border-input bg-transparent px-3 py-2 text-sm"
              data-testid="exclude"
            />
          </div>
        </div>

        <div v-else class="space-y-1.5">
          <input
            type="file"
            accept="application/json,.json"
            class="text-sm"
            aria-label="Test set file"
            data-testid="import-file"
            @change="onFile"
          />
          <p class="text-xs text-muted-foreground">A test set exported from a benchmark (.json).</p>
        </div>
      </fieldset>

      <fieldset class="space-y-2">
        <legend class="mb-1.5 flex items-center gap-1.5 text-sm font-medium">
          Endpoints
          <InfoTip text="The first is the current search; the others are compared with it." />
        </legend>
        <div class="flex flex-wrap gap-x-4 gap-y-1">
          <label
            v-for="e in available"
            :key="e.slug"
            class="flex cursor-pointer items-center gap-1.5 text-sm"
          >
            <Checkbox
              :model-value="chosen.includes(e.slug)"
              :data-testid="`pick-${e.slug}`"
              @update:model-value="(on) => pick(e.slug, on === true)"
            />
            {{ e.name }}
          </label>
        </div>
        <ol v-if="chosen.length" class="space-y-1" data-testid="chosen">
          <li
            v-for="(slug, i) in chosen"
            :key="slug"
            class="flex items-center gap-2 rounded-md border border-border px-3 py-1.5 text-sm"
          >
            <span class="w-5 text-muted-foreground tabular-nums">{{ i + 1 }}</span>
            <span class="flex-1">{{ nameOf(slug) }}</span>
            <span v-if="i === 0" class="text-xs text-muted-foreground">Current</span>
            <Button
              variant="ghost"
              size="icon"
              class="h-7 w-7"
              :disabled="i === 0"
              :aria-label="`Move ${nameOf(slug)} up`"
              :data-testid="`up-${slug}`"
              @click="chosen = moveItem(chosen, i, -1)"
            >
              <ArrowUp class="h-3.5 w-3.5" />
            </Button>
            <Button
              variant="ghost"
              size="icon"
              class="h-7 w-7"
              :disabled="i === chosen.length - 1"
              :aria-label="`Move ${nameOf(slug)} down`"
              @click="chosen = moveItem(chosen, i, 1)"
            >
              <ArrowDown class="h-3.5 w-3.5" />
            </Button>
          </li>
        </ol>
      </fieldset>

      <div class="flex flex-wrap items-end gap-3">
        <div class="min-w-64 flex-1 space-y-1.5">
          <Label for="comparison-name" class="text-xs text-muted-foreground">
            Name (empty: the test set's)
          </Label>
          <Input id="comparison-name" v-model="name" data-testid="comparison-name-input" />
        </div>
        <Button variant="ghost" @click="emit('cancel')">Cancel</Button>
        <Button :disabled="!ready" data-testid="run-comparison" @click="run">Run</Button>
      </div>
    </template>
  </section>
</template>

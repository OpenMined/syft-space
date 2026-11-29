<template>
  <Dialog v-model:open="isOpen">
    <DialogContent class="sm:max-w-[480px]">
      <DialogHeader>
        <DialogTitle class="heading-3">Search settings</DialogTitle>
        <DialogDescription v-if="dataset">{{ dataset.name }}</DialogDescription>
      </DialogHeader>

      <div class="mt-2 space-y-4">
        <div class="flex items-center gap-1.5">
          <h4 class="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
            Search
          </h4>
          <InfoTip :text="SEARCH_HINT" />
        </div>
        <IndexNumberInput
          v-for="field in basic"
          :key="field.name"
          :field="field"
          :value="draft[field.name] ?? ''"
          placeholder="Default"
          :error="errors[field.name]"
          @update="set(field.name, $event)"
        />

        <div v-if="hybrid" class="space-y-2" data-testid="hybrid-settings">
          <div class="flex items-center gap-1.5">
            <Label for="search-hybridMode" class="text-sm font-medium">{{ hybrid.label }}</Label>
            <InfoTip :text="HYBRID_HINT" />
          </div>
          <Select
            :model-value="draft[hybrid.name] ?? 'off'"
            @update:model-value="set(hybrid.name, String($event))"
          >
            <SelectTrigger id="search-hybridMode" class="w-full">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem
                v-for="choice in hybrid.choices"
                :key="choice"
                :value="choice"
                :disabled="choice === 'sparse' && !sparseAllowed"
                :title="choice === 'sparse' && !sparseAllowed ? SPARSE_HINT : undefined"
                :data-testid="`hybrid-${choice}`"
              >
                {{ HYBRID_LABELS[choice] ?? choice }}
              </SelectItem>
            </SelectContent>
          </Select>
          <div
            v-if="status"
            class="flex items-center gap-1.5 text-xs text-muted-foreground"
            data-testid="word-index-status"
          >
            <span>BM25 index: {{ BM25_LABELS[status.bm25] }}</span>
            <InfoTip :text="bm25Hint" />
            <button
              v-if="status.bm25 === 'missing' || status.bm25 === 'stale'"
              type="button"
              class="ml-auto underline hover:text-foreground"
              data-testid="word-index-build"
              @click="build"
            >
              Build now
            </button>
          </div>
          <p
            v-if="status && draft[hybrid.name] === 'sparse' && !status.sparse_ready"
            class="text-xs text-amber-700 dark:text-amber-400"
            data-testid="sparse-status"
          >
            Sparse weights for {{ status.sparse_chunks }} of {{ status.chunks }} chunks. Re-ingest
            to compute them; until then search runs vector-only.
          </p>
        </div>

        <details v-if="advanced.length > 0" class="group/adv">
          <summary
            class="flex cursor-pointer list-none items-center gap-1.5 text-[13px] font-medium text-muted-foreground select-none hover:text-foreground [&::-webkit-details-marker]:hidden"
          >
            <ChevronRight class="size-4 transition-transform group-open/adv:rotate-90" />
            Advanced
          </summary>
          <div class="mt-3 space-y-4">
            <IndexNumberInput
              v-for="field in advanced"
              :key="field.name"
              :field="field"
              :value="draft[field.name] ?? ''"
              placeholder="Default"
              :error="errors[field.name]"
              @update="set(field.name, $event)"
            />
          </div>
        </details>
      </div>

      <Alert v-if="serverError" variant="destructive" class="mt-4">
        <AlertCircle class="h-4 w-4" />
        <AlertDescription>{{ serverError }}</AlertDescription>
      </Alert>

      <DialogFooter class="mt-6">
        <Button variant="outline" @click="isOpen = false">Cancel</Button>
        <Button :disabled="!canSave" @click="save">
          <Loader2 v-if="isSaving" class="h-3.5 w-3.5 mr-1.5 animate-spin" />
          Save
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>

<script setup lang="ts">
/** Edits a dataset's search settings; they apply to the next query. */
import { computed, ref, watch } from 'vue'
import { AlertCircle, ChevronRight, Loader2 } from 'lucide-vue-next'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Label } from '@/components/ui/label'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import InfoTip from '@/components/benchmark/InfoTip.vue'
import IndexNumberInput from '@/components/IndexNumberInput.vue'
import { datasetsApi } from '@/api/endpoints/datasets'
import type { DatasetResponse, WordIndexStatus } from '@/api/types'
import { apiErrorMessage } from '@/lib/apiError'
import {
  HYBRID_LABELS,
  draftPatch,
  numberDraftFromStored,
  numberErrors,
  type HybridField,
  type IndexDraft,
  type IndexNumberField,
} from '@/lib/indexSettings'

const SEARCH_HINT = 'Applied to the next query; no re-ingest needed.'
const HYBRID_HINT =
  'Adds a word match to the vector search and merges both rankings (reciprocal rank fusion). The similarity threshold filters only the vector side.'
const SPARSE_HINT = 'Needs a dataset indexed with bge-m3.'
const BM25_LABELS: Record<WordIndexStatus['bm25'], string> = {
  ready: 'ready',
  building: 'building',
  missing: 'not built',
  stale: 'out of date',
}

const props = defineProps<{
  open: boolean
  fields: IndexNumberField[]
  dataset: Pick<DatasetResponse, 'name' | 'configuration'> | null
  hybrid?: HybridField | null
  // The model the dataset's index is built with.
  model?: string
}>()

const emit = defineEmits<{
  'update:open': [value: boolean]
  updated: [dataset: DatasetResponse]
}>()

const isOpen = computed({
  get: () => props.open,
  set: (value) => emit('update:open', value),
})

const start = ref<IndexDraft>({})
const draft = ref<IndexDraft>({})
const isSaving = ref(false)
const serverError = ref<string | null>(null)
const status = ref<WordIndexStatus | null>(null)

const basic = computed(() => props.fields.filter((f) => !f.advanced))
const advanced = computed(() => props.fields.filter((f) => f.advanced))
const sparseAllowed = computed(
  () => !!props.hybrid && !!props.model && props.hybrid.sparseModels.includes(props.model),
)
const bm25Hint = computed(() => {
  switch (status.value?.bm25) {
    case 'ready':
      return `Word index of ${status.value.chunks} chunks, kept up to date at ingest.`
    case 'building':
      return 'Being built from the stored chunks; hybrid search runs vector-only until it is ready.'
    default:
      return 'Built from the stored chunks on the first hybrid search, or now.'
  }
})

const names = computed(() => [
  ...props.fields.map((f) => f.name),
  ...(props.hybrid ? [props.hybrid.name] : []),
])
const errors = computed(() => numberErrors(props.fields, draft.value))
const patch = computed(() => draftPatch(names.value, start.value, draft.value))
const canSave = computed(
  () =>
    !isSaving.value &&
    Object.keys(patch.value).length > 0 &&
    Object.keys(errors.value).length === 0,
)

const set = (name: string, value: string) => {
  draft.value = { ...draft.value, [name]: value }
  serverError.value = null
}

const loadStatus = async () => {
  if (!props.hybrid || !props.dataset) return
  try {
    status.value = await datasetsApi.wordIndex(props.dataset.name)
  } catch {
    status.value = null
  }
}

const build = async () => {
  if (!props.dataset) return
  try {
    status.value = await datasetsApi.buildWordIndex(props.dataset.name)
  } catch (err) {
    serverError.value = apiErrorMessage(err, 'Failed to build the word index')
  }
}

const save = async () => {
  if (!props.dataset) return
  isSaving.value = true
  serverError.value = null
  try {
    const updated = await datasetsApi.update(props.dataset.name, { configuration: patch.value })
    emit('updated', updated)
    isOpen.value = false
  } catch (err) {
    serverError.value = apiErrorMessage(err, 'Failed to save search settings')
  } finally {
    isSaving.value = false
  }
}

watch(
  () => [props.open, props.dataset] as const,
  ([open, dataset]) => {
    serverError.value = null
    status.value = null
    if (!open || !dataset) return
    start.value = {
      ...numberDraftFromStored(props.fields, dataset.configuration),
      ...(props.hybrid
        ? { [props.hybrid.name]: String(dataset.configuration[props.hybrid.name] ?? 'off') }
        : {}),
    }
    draft.value = { ...start.value }
    void loadStatus()
  },
  { immediate: true },
)
</script>

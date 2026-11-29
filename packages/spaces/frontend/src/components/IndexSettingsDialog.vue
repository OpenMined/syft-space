<template>
  <Dialog v-model:open="isOpen">
    <DialogContent class="sm:max-w-[560px] max-h-[90vh] flex flex-col">
      <DialogHeader>
        <DialogTitle class="heading-3">
          {{ confirming ? 'Re-ingest needed' : 'Index settings' }}
        </DialogTitle>
        <DialogDescription v-if="dataset">{{ dataset.name }}</DialogDescription>
      </DialogHeader>

      <div v-if="confirming" class="space-y-3 mt-2 body-sm" data-testid="index-confirm">
        <p>
          The new settings are saved as pending. They apply once every file is re-ingested with
          them.
        </p>
        <p class="text-muted-foreground">
          Until then, search and new files keep using the current settings, so the index never mixes
          the two.
        </p>
      </div>

      <div v-else class="mt-2 flex-1 overflow-y-auto min-h-0 -mx-1 px-1">
        <IndexSettingsFields :schema="schema" :draft="draft" :errors="errors" @update="setDraft" />
      </div>

      <Alert v-if="serverError" variant="destructive" class="mt-4">
        <AlertCircle class="h-4 w-4" />
        <AlertDescription>{{ serverError }}</AlertDescription>
      </Alert>

      <DialogFooter class="mt-6 flex-shrink-0">
        <Button variant="outline" @click="confirming ? (confirming = false) : (isOpen = false)">
          {{ confirming ? 'Back' : 'Cancel' }}
        </Button>
        <Button v-if="!confirming" :disabled="!canSave" @click="confirming = true">Save</Button>
        <Button v-else :disabled="isSaving" data-testid="index-confirm-save" @click="save">
          <Loader2 v-if="isSaving" class="h-3.5 w-3.5 mr-1.5 animate-spin" />
          Save as pending
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>

<script setup lang="ts">
/** Edits a dataset's index settings; a change is saved as pending until a re-ingest. */
import { computed, ref, watch } from 'vue'
import { AlertCircle, Loader2 } from 'lucide-vue-next'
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
import IndexSettingsFields from '@/components/IndexSettingsFields.vue'
import { datasetsApi } from '@/api/endpoints/datasets'
import type { DatasetResponse } from '@/api/types'
import { apiErrorMessage } from '@/lib/apiError'
import {
  CHUNK_SIZE_KEY,
  MODEL_KEY,
  desiredConfiguration,
  draftPatch,
  indexDraftErrors,
  indexDraftFromStored,
  type IndexDraft,
  type IndexSchema,
} from '@/lib/indexSettings'

const props = defineProps<{
  open: boolean
  schema: IndexSchema
  dataset: Pick<DatasetResponse, 'name' | 'configuration' | 'pending_index_settings'> | null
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
const confirming = ref(false)
const isSaving = ref(false)
const serverError = ref<string | null>(null)

const errors = computed(() => indexDraftErrors(props.schema, draft.value))
const patch = computed(() =>
  draftPatch([MODEL_KEY, ...props.schema.numbers.map((f) => f.name)], start.value, draft.value),
)
const canSave = computed(
  () => Object.keys(patch.value).length > 0 && Object.keys(errors.value).length === 0,
)

// A new model starts from its own default chunk size, not the old model's.
const setDraft = (next: IndexDraft) => {
  if (next[MODEL_KEY] !== draft.value[MODEL_KEY]) next = { ...next, [CHUNK_SIZE_KEY]: '' }
  draft.value = next
  serverError.value = null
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
    serverError.value = apiErrorMessage(err, 'Failed to save index settings')
    confirming.value = false
  } finally {
    isSaving.value = false
  }
}

watch(
  () => [props.open, props.dataset] as const,
  ([open, dataset]) => {
    confirming.value = false
    serverError.value = null
    if (!open || !dataset) return
    start.value = indexDraftFromStored(
      props.schema,
      desiredConfiguration(dataset.configuration, dataset.pending_index_settings),
    )
    draft.value = { ...start.value }
  },
  { immediate: true },
)
</script>

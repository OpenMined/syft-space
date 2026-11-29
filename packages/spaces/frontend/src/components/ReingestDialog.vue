<template>
  <Dialog v-model:open="isOpen">
    <DialogContent class="sm:max-w-[480px]">
      <DialogHeader>
        <DialogTitle class="heading-3">Re-ingest</DialogTitle>
        <DialogDescription v-if="dataset">{{ dataset.name }}</DialogDescription>
      </DialogHeader>

      <div class="space-y-3 mt-2 body-sm" data-testid="reingest-confirm">
        <p class="flex items-center gap-1.5">
          {{ what }}
          <InfoTip :text="howHint" />
        </p>
        <p class="text-muted-foreground">
          Search keeps using the current index until the new one is ready.
        </p>
      </div>

      <Alert v-if="serverError" variant="destructive" class="mt-4">
        <AlertCircle class="h-4 w-4" />
        <AlertDescription>{{ serverError }}</AlertDescription>
      </Alert>

      <DialogFooter class="mt-6">
        <Button variant="outline" @click="isOpen = false">Cancel</Button>
        <Button :disabled="isStarting" data-testid="reingest-start" @click="start">
          <Loader2 v-if="isStarting" class="h-3.5 w-3.5 mr-1.5 animate-spin" />
          Re-ingest
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>

<script setup lang="ts">
/** Confirms and starts a dataset's re-ingest. */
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
import InfoTip from '@/components/benchmark/InfoTip.vue'
import { datasetsApi } from '@/api/endpoints/datasets'
import type { DatasetResponse } from '@/api/types'
import { apiErrorMessage } from '@/lib/apiError'
import { reingestModeFor } from '@/lib/reingest'

const props = defineProps<{
  open: boolean
  dataset: Pick<DatasetResponse, 'name' | 'dtype' | 'pending_index_settings'> | null
}>()

const emit = defineEmits<{
  'update:open': [value: boolean]
  started: [dataset: DatasetResponse]
}>()

const isOpen = computed({
  get: () => props.open,
  set: (value: boolean) => emit('update:open', value),
})

const isStarting = ref(false)
const serverError = ref<string | null>(null)

watch(
  () => props.open,
  (open) => {
    if (open) serverError.value = null
  },
)

const what = computed(() =>
  props.dataset?.pending_index_settings
    ? 'The index is rebuilt with the pending settings.'
    : 'The index is rebuilt with the current settings.',
)

const howHint = computed(() =>
  props.dataset && reingestModeFor(props.dataset.dtype) === 'rebuild'
    ? 'Every file is chunked and embedded again; this takes about as long as the first ingestion. Files changed meanwhile go into the new index.'
    : 'The Space keeps no copy of feed items, so the stored chunks are embedded again and nothing is fetched. Chunk size and overlap cannot change.',
)

const start = async () => {
  if (!props.dataset) return
  isStarting.value = true
  serverError.value = null
  try {
    const updated = await datasetsApi.reingest(props.dataset.name)
    emit('started', updated)
    isOpen.value = false
  } catch (err) {
    serverError.value = apiErrorMessage(err, 'Failed to start the re-ingest')
  } finally {
    isStarting.value = false
  }
}
</script>

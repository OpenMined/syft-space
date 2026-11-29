<template>
  <div class="space-y-4" data-testid="index-settings">
    <div class="flex items-center gap-1.5">
      <h4 class="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Index</h4>
      <InfoTip :text="INDEX_HINT" />
    </div>

    <div class="space-y-2">
      <div class="flex items-center gap-1.5">
        <Label for="index-embeddingModel" class="text-sm font-medium">Embedding model</Label>
        <InfoTip v-if="schema.modelDescription" :text="schema.modelDescription" />
      </div>
      <Select :model-value="draft[MODEL_KEY]" @update:model-value="set(MODEL_KEY, String($event))">
        <SelectTrigger id="index-embeddingModel" class="w-full">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem v-for="model in schema.models" :key="model.value" :value="model.value">
            {{ model.label }}
            <span class="text-muted-foreground">· {{ model.dimension }}d</span>
          </SelectItem>
        </SelectContent>
      </Select>
      <p v-if="errors[MODEL_KEY]" class="text-xs text-destructive">{{ errors[MODEL_KEY] }}</p>
    </div>

    <div class="grid grid-cols-1 gap-4 sm:grid-cols-2">
      <IndexNumberInput
        v-for="field in basic"
        :key="field.name"
        :field="field"
        :value="draft[field.name] ?? ''"
        :placeholder="placeholder(field)"
        :error="errors[field.name]"
        @update="set(field.name, $event)"
      />
    </div>

    <details v-if="advanced.length > 0" class="group/adv">
      <summary
        class="flex cursor-pointer list-none items-center gap-1.5 text-[13px] font-medium text-muted-foreground select-none hover:text-foreground [&::-webkit-details-marker]:hidden"
      >
        <ChevronRight class="size-4 transition-transform group-open/adv:rotate-90" />
        Advanced
      </summary>
      <div class="mt-3 grid grid-cols-1 gap-4 sm:grid-cols-2">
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
</template>

<script setup lang="ts">
/** The index settings of a dataset: model, chunking, and HNSW under Advanced. */
import { computed } from 'vue'
import { ChevronRight } from 'lucide-vue-next'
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
import {
  CHUNK_SIZE_KEY,
  MODEL_KEY,
  OVERLAP_KEY,
  modelChoice,
  type IndexDraft,
  type IndexNumberField,
  type IndexSchema,
} from '@/lib/indexSettings'

const INDEX_HINT =
  'Shape what is stored. Changing them on an existing data source means re-ingesting every file.'

const props = defineProps<{
  schema: IndexSchema
  draft: IndexDraft
  errors: Record<string, string>
}>()

const emit = defineEmits<{ update: [draft: IndexDraft] }>()

const set = (name: string, value: string) => emit('update', { ...props.draft, [name]: value })

const basic = computed(() => props.schema.numbers.filter((f) => !f.advanced))
const advanced = computed(() => props.schema.numbers.filter((f) => f.advanced))

const placeholder = (field: IndexNumberField): string => {
  if (field.name === CHUNK_SIZE_KEY) {
    const model = modelChoice(props.schema, props.draft[MODEL_KEY] ?? '')
    return model ? String(model.defaultChunkSize) : ''
  }
  if (field.name === OVERLAP_KEY) return '0'
  return 'Default'
}
</script>

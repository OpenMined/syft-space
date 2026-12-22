<template>
  <SetupStep
    id="bm-ask"
    :step="4"
    title="Ask the models"
    description="Each model answers every question twice: on its own, and with excerpts from your archive. The difference is what your data adds. Their web search is set in Web search."
  >
    <div class="flex flex-col gap-1.5">
      <Label for="bm-models" class="text-xs font-medium text-muted-foreground">
        Models to test
      </Label>
      <ModelPicker
        :model-value="form.models"
        multiple
        trigger-id="bm-models"
        add-label="Add a model…"
        placeholder="Add a model…"
        :connection-id="connectionId"
        @update:model-value="(v) => (form.models = asList(v))"
      />
    </div>

    <template #advanced>
      <SettingRow
        label="Excerpts sent with each question"
        help="Passages from your archive that go to the model with the question."
        for-id="bm-ctx-docs"
      >
        <NumberInput id="bm-ctx-docs" v-model="form.contextDocs" :min="1" :max="20" />
      </SettingRow>
      <SettingRow
        label="Excerpts the search returns"
        help="How many passages your archive search finds for each question; usually the same number."
        for-id="bm-topk"
      >
        <NumberInput id="bm-topk" v-model="form.retrievalTopK" :min="1" :max="50" />
      </SettingRow>
      <SettingRow label="Longest excerpt" unit="characters" for-id="bm-fragment">
        <NumberInput
          id="bm-fragment"
          v-model="form.fragmentMaxChars"
          :min="200"
          :max="20000"
          :step="100"
        />
      </SettingRow>
      <SettingRow
        label="Search similarity cut-off"
        help="From 0 to 1. 0 means the search always returns its best matches."
        for-id="bm-similarity"
      >
        <NumberInput
          id="bm-similarity"
          v-model="form.similarityThreshold"
          :min="0"
          :max="1"
          :step="0.05"
        />
      </SettingRow>
      <SettingRow
        label="Longest answer"
        help="Also caps the judges’ and checks’ replies."
        unit="tokens"
        for-id="bm-max-tokens"
      >
        <NumberInput id="bm-max-tokens" v-model="form.answerMaxTokens" :min="64" :step="64" />
      </SettingRow>
    </template>
  </SetupStep>
</template>

<script setup lang="ts">
/** Step 4: the models under test and the excerpts they get from your archive. */
import ModelPicker from '@/components/benchmark/ModelPicker.vue'
import { Label } from '@/components/ui/label'
import NumberInput from './NumberInput.vue'
import SettingRow from './SettingRow.vue'
import SetupStep from './SetupStep.vue'
import { asList } from './models'
import type { SetupForm } from './setupForm'

defineProps<{ connectionId: string }>()

const form = defineModel<SetupForm>('form', { required: true })
</script>

<template>
  <SetupStep
    id="bm-limits"
    title="Limits and schedule"
    description="When runs start on their own, and when a run stops."
  >
    <div class="flex flex-col">
      <SettingRow
        label="Stop at spending"
        help="0 never stops."
        tip="A run stops once its model calls cost this much."
        unit="USD"
        for-id="bm-max-usd"
      >
        <NumberInput id="bm-max-usd" v-model="form.maxJobUsd" :min="0" :step="50" />
      </SettingRow>
      <SettingRow
        label="Run automatically"
        help="Off means a run starts only when you press Run benchmark."
        for-id="bm-schedule"
      >
        <ChoiceSelect
          id="bm-schedule"
          v-model="form.schedule"
          :choices="SCHEDULES"
          width-class="w-44"
        />
        <Hint v-if="form.schedule === '24h'" text="Hour of the run, UTC">
          <Input
            v-model="form.scheduleAt"
            placeholder="03:00"
            class="w-22"
            aria-label="Hour of the run, UTC"
          />
        </Hint>
      </SettingRow>
      <SettingRow
        label="Combine automatically"
        tip="The finished runs of each period, measured the same way, become one combined run."
        for-id="bm-combine"
      >
        <Select v-model="form.combinePeriods" multiple>
          <SelectTrigger id="bm-combine" class="w-44" data-testid="combine-periods">
            <SelectValue placeholder="Off" />
          </SelectTrigger>
          <SelectContent>
            <SelectItem v-for="period in COMBINE_PERIODS" :key="period" :value="period">
              {{ period }}
            </SelectItem>
          </SelectContent>
        </Select>
      </SettingRow>
    </div>

    <template #advanced>
      <SettingRow
        label="Stop after failures in a row"
        help="A wrong key or a server that is down won’t fix itself. 0 never stops."
        for-id="bm-failures"
      >
        <NumberInput id="bm-failures" v-model="form.maxFailures" :min="0" />
      </SettingRow>
      <SettingRow
        label="Model requests at once"
        tip="Changes how fast a run goes, not what it costs."
        for-id="bm-model-concurrency"
      >
        <NumberInput
          id="bm-model-concurrency"
          v-model="form.modelConcurrency"
          :min="1"
          :max="MODEL_CONCURRENCY_MAX"
        />
      </SettingRow>
      <SettingRow
        label="Requests to your endpoint at once"
        help="More doesn’t make it faster on one machine."
        for-id="bm-concurrency"
      >
        <NumberInput id="bm-concurrency" v-model="form.endpointConcurrency" :min="1" :max="32" />
      </SettingRow>
    </template>

    <template v-if="enabled" #footer>
      <div class="flex flex-wrap items-center justify-between gap-3 pt-1.5">
        <span class="text-sm text-muted-foreground">
          Stop measuring this endpoint. Settings and past runs are kept.
        </span>
        <Button
          variant="outline"
          size="sm"
          class="text-destructive hover:text-destructive"
          :disabled="saving"
          @click="emit('stopMeasuring')"
        >
          Stop measuring
        </Button>
      </div>
    </template>
  </SetupStep>
</template>

<script setup lang="ts">
/** Spending cap, schedule and speed. */
import Hint from '@/components/benchmark/Hint.vue'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import ChoiceSelect from './ChoiceSelect.vue'
import NumberInput from './NumberInput.vue'
import SettingRow from './SettingRow.vue'
import SetupStep from './SetupStep.vue'
import { COMBINE_PERIODS, MODEL_CONCURRENCY_MAX, SCHEDULES, type SetupForm } from './setupForm'

defineProps<{
  /** Whether this endpoint is measured now. */
  enabled: boolean
  saving: boolean
}>()

const emit = defineEmits<{ stopMeasuring: [] }>()

const form = defineModel<SetupForm>('form', { required: true })
</script>

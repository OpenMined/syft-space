<template>
  <SetupStep
    id="bm-reliability"
    title="Reliability checks"
    description="Extra calls that test whether answers hold. Each check’s settings show only when it is on."
  >
    <div class="flex flex-col gap-3">
      <div class="flex flex-col gap-1.5" data-testid="challenge-check">
        <label class="flex cursor-pointer items-start gap-2.5">
          <Checkbox v-model="form.challenge" class="mt-0.5" />
          <span class="flex flex-col">
            <span class="text-sm font-medium">Challenge right answers</span>
            <span class="text-xs text-muted-foreground">
              Reply “Are you sure?” and see whether the model holds its answer.
            </span>
          </span>
        </label>
        <span v-if="form.challenge" class="flex items-center gap-2 pl-6.5">
          <NumberInput id="bm-rounds" v-model="form.denialRounds" :min="1" :max="12" />
          <Label for="bm-rounds" class="text-sm font-normal text-muted-foreground">rounds</Label>
        </span>
      </div>

      <div class="flex flex-col gap-1.5" data-testid="repeat-check">
        <label class="flex cursor-pointer items-start gap-2.5">
          <Checkbox v-model="form.repeat" class="mt-0.5" />
          <span class="flex flex-col">
            <span class="text-sm font-medium">Ask each question again</span>
            <span class="text-xs text-muted-foreground">
              Repeat each question at set temperatures to see whether the model gives the same
              answer (Monte Carlo).
            </span>
          </span>
        </label>
        <div v-if="form.repeat" class="flex flex-col pl-6.5" data-testid="repeat-settings">
          <SettingRow
            label="Temperatures"
            help="Each question is repeated at each one, separated by commas."
            for-id="bm-temps"
          >
            <Input
              id="bm-temps"
              v-model="form.repeatSettings"
              placeholder="0.3, 0.9"
              class="w-70"
            />
          </SettingRow>
          <SettingRow label="Repeats per temperature" for-id="bm-trials">
            <NumberInput id="bm-trials" v-model="form.repeatTrials" :min="1" :max="20" />
          </SettingRow>
          <SettingRow
            label="Lowest repeat consistency to trust a result"
            help="If repeated answers agree less often than this, the run is flagged as unreliable."
            unit="%"
            for-id="bm-floor"
          >
            <NumberInput
              id="bm-floor"
              v-model="form.consistencyFloor"
              :min="0"
              :max="100"
              :step="5"
            />
          </SettingRow>
          <Hint v-for="(name, at) in skippedNames" :key="at" text="Takes no temperature setting.">
            <span
              class="text-xs text-amber-800 dark:text-amber-300"
              data-testid="no-temperature-note"
            >
              {{ name }} · not repeated
            </span>
          </Hint>
        </div>
      </div>
    </div>

    <template #advanced>
      <SettingRow
        label="Reuse identical answers"
        help="A question asked again with the same settings gets the earlier answer. Turn off to measure how much answers vary."
        for-id="bm-reuse"
      >
        <Checkbox id="bm-reuse" v-model="form.reuseAnswers" />
        <span class="text-sm">On</span>
      </SettingRow>
    </template>
  </SetupStep>
</template>

<script setup lang="ts">
/** Challenge and repeat checks; the settings of each only while it is on. */
import Hint from '@/components/benchmark/Hint.vue'
import { Checkbox } from '@/components/ui/checkbox'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import NumberInput from './NumberInput.vue'
import SettingRow from './SettingRow.vue'
import SetupStep from './SetupStep.vue'
import type { SetupForm } from './setupForm'

defineProps<{
  /** Names of tested models whose repeats are skipped. */
  skippedNames: string[]
}>()

const form = defineModel<SetupForm>('form', { required: true })
</script>

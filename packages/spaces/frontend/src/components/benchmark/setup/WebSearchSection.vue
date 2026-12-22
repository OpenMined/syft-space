<template>
  <SetupStep
    id="bm-search"
    title="Web search"
    description="One search engine for everyone who searches: the web check, the tested models and, if you turn them on, the question writer and the judges."
  >
    <div class="flex flex-wrap gap-4">
      <div class="flex flex-[0_1_320px] flex-col gap-1">
        <span class="flex items-center gap-1.5">
          <Label for="bm-web-engine" class="text-xs font-medium text-muted-foreground">
            Search engine
          </Label>
          <InfoTip
            text="Exa API (direct) is called by the benchmark, works with any model, local ones included, and keeps every query and page found; its cost counts in the run’s total and cost cap. Exa via OpenRouter works with OpenRouter models. Each model’s own search differs from model to model and may ignore the domains left out."
          />
        </span>
        <ChoiceSelect id="bm-web-engine" v-model="form.webEngine" :choices="engines" />
      </div>
    </div>

    <table
      class="w-full max-w-[680px] border-separate border-spacing-0 text-sm"
      data-testid="who-searches"
    >
      <caption class="mb-1.5 text-left text-xs font-medium text-muted-foreground">
        Who searches
      </caption>
      <thead class="sr-only">
        <tr>
          <th scope="col">Role</th>
          <th scope="col">Searches</th>
          <th scope="col">Searches per answer, at most</th>
        </tr>
      </thead>
      <tbody>
        <tr>
          <th scope="row" class="w-1/2 border-b border-border/60 py-2 pr-3 text-left font-medium">
            Web check
          </th>
          <td class="border-b border-border/60 py-2 pr-3 text-muted-foreground">Always</td>
          <td class="border-b border-border/60 py-2">
            <NumberInput
              id="bm-check-searches"
              v-model="form.webCheckSearches"
              :min="1"
              :max="WEB_SEARCHES_MAX"
              aria-label="Web check searches per question, at most"
            />
          </td>
        </tr>
        <tr>
          <th scope="row" class="border-b border-border/60 py-2 pr-3 text-left font-medium">
            <label for="bm-web-alone" class="cursor-pointer">Tested models, on their own</label>
          </th>
          <td class="border-b border-border/60 py-2 pr-3">
            <Checkbox id="bm-web-alone" v-model="form.webAlone" />
          </td>
          <td rowspan="2" class="border-b border-border/60 py-2 align-middle">
            <Hint
              v-if="form.webAlone || form.webWithData"
              text="0 means the provider’s own limit (30). Answers that search more are flagged in the report."
            >
              <NumberInput
                id="bm-web-searches"
                v-model="form.webMaxSearches"
                :min="0"
                :max="WEB_SEARCHES_MAX"
                aria-label="Tested models’ searches per answer, at most"
              />
            </Hint>
            <span v-else class="text-muted-foreground">—</span>
          </td>
        </tr>
        <tr>
          <th scope="row" class="border-b border-border/60 py-2 pr-3 text-left font-medium">
            <label for="bm-web-with" class="cursor-pointer">Tested models, with your data</label>
          </th>
          <td class="border-b border-border/60 py-2 pr-3">
            <Checkbox id="bm-web-with" v-model="form.webWithData" />
          </td>
        </tr>
        <tr>
          <th scope="row" class="border-b border-border/60 py-2 pr-3 text-left font-medium">
            <label for="bm-web-writer" class="cursor-pointer">Question writer</label>
          </th>
          <td class="border-b border-border/60 py-2 pr-3">
            <Checkbox id="bm-web-writer" v-model="form.webWriter" />
          </td>
          <td class="border-b border-border/60 py-2 text-xs text-muted-foreground">
            Off keeps the writer to your articles.
          </td>
        </tr>
        <tr>
          <th scope="row" class="py-2 pr-3 text-left font-medium">
            <label for="bm-web-judges" class="cursor-pointer">Judges</label>
          </th>
          <td class="py-2 pr-3">
            <Checkbox id="bm-web-judges" v-model="form.webJudges" />
          </td>
          <td class="py-2 text-xs text-muted-foreground">
            Off keeps judges to the question and the expected answer.
          </td>
        </tr>
      </tbody>
    </table>

    <div class="flex flex-col">
      <SettingRow
        label="Leave out of every search"
        help="Domains nobody searches, e.g. the publisher measured."
        for-id="bm-web-excluded"
      >
        <Input
          id="bm-web-excluded"
          v-model="form.webExcludedDomains"
          placeholder="bloomberg.com"
          class="w-70"
        />
      </SettingRow>
      <Hint
        v-if="exclusionGaps.length"
        text="Their own search ignores excluded domains. Choose an Exa engine to apply them to every model."
      >
        <span class="text-xs text-amber-800 dark:text-amber-300" data-testid="exclusion-gap-note">
          May search excluded domains: {{ exclusionGaps.join(', ') }}
        </span>
      </Hint>
    </div>

    <template #advanced>
      <SettingRow
        v-if="withExa"
        label="Results per search"
        help="Exa returns this many pages for each search."
        for-id="bm-web-results"
      >
        <NumberInput id="bm-web-results" v-model="form.webMaxResults" :min="1" :max="20" />
      </SettingRow>
      <SettingRow
        label="Sites that reprint your articles"
        help="Optional. Also left out of search. A question the web check answers only from these sites stays in the set; the report marks answers that cite them."
        tip="Copies of the publisher’s text on other sites, its social accounts included, e.g. linkedin.com/company/name."
        for-id="bm-web-mirrors"
      >
        <Input
          id="bm-web-mirrors"
          v-model="form.webMirrorDomains"
          placeholder="reprint-site.com"
          class="w-70"
        />
      </SettingRow>
    </template>
  </SetupStep>
</template>

<script setup lang="ts">
/** The web search every role shares: one engine, who searches, and what nobody searches. */
import { computed } from 'vue'

import Hint from '@/components/benchmark/Hint.vue'
import InfoTip from '@/components/benchmark/InfoTip.vue'
import { Checkbox } from '@/components/ui/checkbox'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import ChoiceSelect from './ChoiceSelect.vue'
import NumberInput from './NumberInput.vue'
import SettingRow from './SettingRow.vue'
import SetupStep from './SetupStep.vue'
import type { BenchmarkCapabilities } from '@/api/types'
import {
  SEARCH_ENGINES,
  WEB_SEARCHES_MAX,
  engineChoices,
  exclusionGapsOf,
  searchesWithExa,
  type SetupForm,
} from './setupForm'

const props = defineProps<{
  /** What the benchmark offers: the Exa API engine only with its key. */
  capabilities?: BenchmarkCapabilities | null
}>()

const form = defineModel<SetupForm>('form', { required: true })

const engines = computed(() => engineChoices(SEARCH_ENGINES, props.capabilities))

const withExa = computed(() => searchesWithExa(form.value))

const exclusionGaps = computed(() => exclusionGapsOf(form.value))
</script>

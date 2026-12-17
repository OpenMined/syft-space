<script setup lang="ts">
/** The Exa API engine's search trail: each search's query and the results it returned, text folded. */
import { computed } from 'vue'
import type { BenchmarkSearchQuery } from '@/api/types'
import { hostOf, safeUrl } from '../filter'
import Hint from '../Hint.vue'
import { plural } from '../labels'
import { SEARCH_QUERIES_TIP } from './labels'

const props = defineProps<{ queries: readonly BenchmarkSearchQuery[] }>()

const pages = computed(() => props.queries.reduce((n, q) => n + q.results.length, 0))
// Results from your archive (the search tool's endpoint excerpts).
const archived = computed(() =>
  props.queries.reduce((n, q) => n + q.results.filter((p) => p.origin === 'corpus').length, 0),
)
</script>

<template>
  <details class="text-xs" data-testid="search-queries">
    <summary class="cursor-pointer text-muted-foreground select-none">
      <Hint :text="SEARCH_QUERIES_TIP">
        <span
          >{{ plural(queries.length, 'search', 'searches') }} · {{ plural(pages, 'result')
          }}<template v-if="archived">
            · {{ archived.toLocaleString('en') }} from your archive</template
          ></span
        >
      </Hint>
    </summary>
    <ol class="mt-1.5 flex flex-col gap-2">
      <li v-for="(q, n) in queries" :key="`${n}-${q.query}`" data-testid="search-query">
        <p class="break-words">
          <span class="text-muted-foreground">Search {{ n + 1 }}: </span>
          <span class="font-medium">“{{ q.query }}”</span>
          <span v-if="q.results.length" class="text-muted-foreground">
            · {{ plural(q.results.length, 'result') }}</span
          >
        </p>
        <p v-if="!q.results.length" class="text-muted-foreground">No pages found.</p>
        <ul v-else class="mt-0.5 flex flex-col gap-1 pl-3">
          <li v-for="(page, m) in q.results" :key="`${m}-${page.url}`" data-testid="search-page">
            <span class="flex flex-wrap items-baseline gap-x-2">
              <Hint v-if="page.url" :text="page.url">
                <a
                  :href="safeUrl(page.url)"
                  target="_blank"
                  rel="noopener noreferrer"
                  class="max-w-80 truncate text-primary hover:underline"
                  >{{ page.title || hostOf(page.url) }}</a
                >
              </Hint>
              <span v-else class="max-w-80 truncate">{{ page.title || 'Untitled excerpt' }}</span>
              <Hint
                v-if="page.origin === 'corpus'"
                text="An excerpt from your archive. The model saw it as an ordinary search result."
              >
                <span class="text-muted-foreground" data-testid="search-page-archive">archive</span>
              </Hint>
              <span v-if="page.published_date" class="text-muted-foreground">{{
                page.published_date.slice(0, 10)
              }}</span>
            </span>
            <details v-if="page.text">
              <summary class="cursor-pointer text-muted-foreground select-none">
                Text shown to the model
              </summary>
              <pre
                class="mt-1 max-h-60 overflow-y-auto rounded-md border border-border/60 bg-muted/40 p-2 break-words whitespace-pre-wrap"
                >{{ page.text }}</pre
              >
            </details>
          </li>
        </ul>
      </li>
    </ol>
  </details>
</template>

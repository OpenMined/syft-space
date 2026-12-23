<script setup lang="ts">
/** The Exa API engine's search trail: each search's query in view, its results and their text folded. */
import { computed } from 'vue'
import type { BenchmarkSearchQuery } from '@/api/types'
import { hostOf, safeUrl } from '../filter'
import Hint from '../Hint.vue'
import { plural } from '../labels'
import { IS_ARTICLE_TIP, SEARCH_LIMIT_TIP, SEARCH_QUERIES_TIP, TEXT_CUT_TIP } from './labels'

const props = defineProps<{
  queries: readonly BenchmarkSearchQuery[]
  /** The model spent its searches and was told to answer. */
  limitReached?: boolean | null
}>()

const pages = computed(() => props.queries.reduce((n, q) => n + q.results.length, 0))
// Results from your archive (the search tool's endpoint excerpts).
const archived = computed(() =>
  props.queries.reduce((n, q) => n + q.results.filter((p) => p.origin === 'corpus').length, 0),
)

function findsArticle(q: BenchmarkSearchQuery): boolean {
  return q.results.some((p) => p.is_article)
}
</script>

<template>
  <div class="text-xs" data-testid="search-queries">
    <p class="flex flex-wrap items-baseline gap-x-2 text-muted-foreground">
      <Hint :text="SEARCH_QUERIES_TIP">
        <span data-testid="search-summary"
          >{{ plural(queries.length, 'search', 'searches') }} · {{ plural(pages, 'result')
          }}<template v-if="archived">
            · {{ archived.toLocaleString('en') }} from your archive</template
          ></span
        >
      </Hint>
      <Hint v-if="limitReached" :text="SEARCH_LIMIT_TIP">
        <span
          class="rounded-md bg-muted px-1.5 py-0.5 text-[11px]"
          data-testid="search-limit-reached"
          >Search limit reached</span
        >
      </Hint>
    </p>
    <ol class="mt-1.5 flex flex-col gap-1.5">
      <li v-for="(q, n) in queries" :key="`${n}-${q.query}`" data-testid="search-query">
        <p class="break-words">
          <span class="text-muted-foreground">Search {{ n + 1 }}: </span>
          <span class="font-medium">“{{ q.query }}”</span>
          <span class="text-muted-foreground">
            · {{ q.results.length ? plural(q.results.length, 'result') : 'No results.' }}</span
          >
          <Hint v-if="findsArticle(q)" :text="IS_ARTICLE_TIP">
            <span
              class="font-medium text-amber-800 dark:text-amber-300"
              data-testid="search-found-article"
            >
              · found the article</span
            >
          </Hint>
        </p>
        <details v-if="q.results.length" class="pl-3">
          <summary class="cursor-pointer text-muted-foreground select-none">Results</summary>
          <ul class="mt-0.5 flex flex-col gap-1">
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
                <Hint v-if="page.is_article" :text="IS_ARTICLE_TIP">
                  <span
                    class="rounded-md bg-amber-500/15 px-1.5 py-0.5 text-[11px] font-medium text-amber-800 dark:text-amber-300"
                    data-testid="search-page-article"
                    >the article</span
                  >
                </Hint>
                <Hint
                  v-if="page.origin === 'corpus'"
                  text="An excerpt from your archive. The model saw it as an ordinary search result."
                >
                  <span class="text-muted-foreground" data-testid="search-page-archive"
                    >archive</span
                  >
                </Hint>
                <span v-if="page.published_date" class="text-muted-foreground">{{
                  page.published_date.slice(0, 10)
                }}</span>
              </span>
              <Hint v-if="page.file_name" text="The file in your archive.">
                <span
                  class="block max-w-full truncate font-mono text-[11px] text-muted-foreground"
                  data-testid="search-page-file"
                  >{{ page.file_name }}</span
                >
              </Hint>
              <details v-if="page.text">
                <summary class="cursor-pointer text-muted-foreground select-none">
                  Text shown to the model
                </summary>
                <pre
                  class="mt-1 max-h-60 overflow-y-auto rounded-md border border-border/60 bg-muted/40 p-2 break-words whitespace-pre-wrap"
                  >{{ page.text }}</pre
                >
                <Hint v-if="page.text_truncated" :text="TEXT_CUT_TIP">
                  <span class="text-muted-foreground" data-testid="search-page-cut">…cut</span>
                </Hint>
              </details>
            </li>
          </ul>
        </details>
      </li>
    </ol>
  </div>
</template>

import type { IndexState, ReingestProgress } from '@/api/types'

export type ReingestMode = ReingestProgress['mode']

/** Local files are chunked again; the Space keeps no copy of feed and site items, so those are re-embedded. */
export function reingestModeFor(dtype: string): ReingestMode {
  return dtype === 'local_file' ? 'rebuild' : 'reembed'
}

export function reingestPercent(progress: ReingestProgress | null | undefined): number | null {
  if (!progress || progress.total <= 0) return null
  return Math.min(100, Math.round((progress.done / progress.total) * 100))
}

export function reingestProgressText(progress: ReingestProgress | null | undefined): string {
  if (!progress || progress.total <= 0) return 'Starting'
  const unit = progress.mode === 'reembed' ? 'documents' : 'items'
  return `${progress.done.toLocaleString()} / ${progress.total.toLocaleString()} ${unit}`
}

/** The short badge text for a dataset's index state; null when there is nothing to say. */
export function indexStateLabel(
  state: IndexState | undefined,
  progress?: ReingestProgress | null,
): string | null {
  switch (state) {
    case 'reingest_required':
      return 'Re-ingest needed'
    case 'reingesting': {
      const percent = reingestPercent(progress)
      return percent === null ? 'Re-ingesting' : `Re-ingesting ${percent}%`
    }
    case 'reingest_failed':
      return 'Re-ingest failed'
    default:
      return null
  }
}

export function indexStateHint(
  state: IndexState | undefined,
  progress?: ReingestProgress | null,
): string | null {
  switch (state) {
    case 'reingest_required':
      return 'Index settings were changed. Search and new files keep using the current ones until the dataset is re-ingested.'
    case 'reingesting':
      return `Building a new index: ${reingestProgressText(progress)}. Search uses the current index until the new one is ready.`
    case 'reingest_failed':
      return progress?.error ?? 'The new index was not swapped in. Re-ingest to try again.'
    default:
      return null
  }
}

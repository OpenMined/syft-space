/** Helpers of the new-comparison form. */
import type { TestSetSummary } from '@/api/types/searchQuality'
import { count } from '../report/figures'

/** Ids typed by hand: commas, spaces or lines between them; each once. */
export function parseIds(text: string): string[] {
  return [...new Set(text.split(/[\s,;]+/).filter(Boolean))]
}

/** The list with the item at `index` moved by `step`; unchanged when it would leave the list. */
export function moveItem<T>(list: T[], index: number, step: number): T[] {
  const to = index + step
  if (index < 0 || index >= list.length || to < 0 || to >= list.length) return list
  const out = [...list]
  const [item] = out.splice(index, 1)
  out.splice(to, 0, item as T)
  return out
}

/** `kb v2 · 120 questions · imported`. */
export function testSetLabel(s: TestSetSummary): string {
  const imported = s.source && 'imported' in s.source ? ' · imported' : ''
  return `${s.name} v${s.version} · ${count(s.item_count)} questions${imported}`
}

import type { BenchmarkMaterialFigures, BenchmarkMaterialRow } from '@/api/types'
import { MATERIAL_TYPES } from '../setup/setupForm'

/** The type of articles no call named. */
export const UNKNOWN_MATERIAL = 'unknown'

const LABELS = new Map(MATERIAL_TYPES.map((t) => [t.value, t.label]))

/** How a material type code reads; the unnamed type is "Not named". */
export function materialLabel(code: string): string {
  if (!code || code === UNKNOWN_MATERIAL) return 'Not named'
  return LABELS.get(code) ?? code
}

/** The rows worth a line: types with questions written or asked. */
export function materialRows<T extends BenchmarkMaterialFigures>(rows: T[] | undefined): T[] {
  return (rows ?? []).filter(
    (r) => r.asked > 0 || ((r as Partial<BenchmarkMaterialRow>).written ?? 0) > 0,
  )
}

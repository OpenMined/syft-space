/**
 * Essentials or All settings: one switch for the whole setup page, kept between
 * visits. Sections read it to show or hide their less used settings.
 */
import { inject, provide, ref, watch, type InjectionKey, type Ref } from 'vue'

const STORAGE_KEY = 'benchmark-setup-all-settings'

const KEY: InjectionKey<Ref<boolean>> = Symbol('benchmark-setup-all-settings')

function stored(): boolean {
  try {
    return localStorage.getItem(STORAGE_KEY) === '1'
  } catch {
    return false
  }
}

/** Called once by the page: the switch, remembered in this browser. */
export function provideAllSettings(): Ref<boolean> {
  const all = ref(stored())
  watch(all, (on) => {
    try {
      localStorage.setItem(STORAGE_KEY, on ? '1' : '0')
    } catch {
      // Private mode: the switch still works for this visit.
    }
  })
  provide(KEY, all)
  return all
}

/** Whether the page shows all settings; outside the page (tests), it does. */
export function useAllSettings(): Ref<boolean> {
  return inject(KEY, ref(true))
}

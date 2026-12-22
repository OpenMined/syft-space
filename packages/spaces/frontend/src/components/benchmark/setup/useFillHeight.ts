/**
 * The height that lets a block end at the bottom of the scrolling page area,
 * so its columns scroll on their own and the page does not. On narrow screens,
 * or when the room left is too small, it is null: the page scrolls as usual.
 */
import { onBeforeUnmount, onMounted, ref, watch, type Ref } from 'vue'

const WIDE = '(min-width: 1024px)'

function scrollParent(el: HTMLElement): HTMLElement | null {
  for (let node = el.parentElement; node; node = node.parentElement) {
    const { overflowY } = getComputedStyle(node)
    if (overflowY === 'auto' || overflowY === 'scroll') return node
  }
  return null
}

export function useFillHeight(target: Ref<HTMLElement | null>, min = 480): Ref<number | null> {
  const height = ref<number | null>(null)
  let observer: ResizeObserver | null = null

  function measure(): void {
    const el = target.value
    const wide = typeof window.matchMedia === 'function' && window.matchMedia(WIDE).matches
    if (!el || !wide) {
      height.value = null
      return
    }
    const scroller = scrollParent(el)
    const viewTop = scroller ? scroller.getBoundingClientRect().top : 0
    const viewHeight = scroller ? scroller.clientHeight : window.innerHeight
    const scrolled = scroller ? scroller.scrollTop : window.scrollY
    // Where the block starts within the page, whatever has been scrolled.
    const top = el.getBoundingClientRect().top - viewTop + scrolled
    const room = Math.floor(viewHeight - top)
    const next = room >= min ? room : null
    if (next !== height.value) height.value = next
  }

  // The block may appear after mounting, once its data has loaded.
  watch(
    target,
    (el) => {
      observer?.disconnect()
      observer = null
      if (el && typeof ResizeObserver === 'function') {
        // Whatever above the block grows or shrinks moves its top.
        observer = new ResizeObserver(() => measure())
        observer.observe(scrollParent(el)?.firstElementChild ?? document.body)
      }
      measure()
    },
    { flush: 'post' },
  )

  onMounted(() => window.addEventListener('resize', measure))

  onBeforeUnmount(() => {
    window.removeEventListener('resize', measure)
    observer?.disconnect()
  })

  return height
}

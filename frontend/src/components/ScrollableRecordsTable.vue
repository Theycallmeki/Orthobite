<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'

defineProps<{ label: string; viewportClass?: string }>()
const viewport = ref<HTMLElement | null>(null)
const position = ref(0)
const limit = ref(0)
let resizeObserver: ResizeObserver | undefined

function syncScroll() {
  const element = viewport.value
  if (!element) return
  limit.value = Math.max(0, element.scrollWidth - element.clientWidth)
  position.value = Math.round(Math.max(0, Math.min(limit.value, element.scrollLeft)))
}

function seek(event: Event) {
  if (viewport.value && event.target instanceof HTMLInputElement) {
    viewport.value.scrollLeft = event.target.valueAsNumber
    syncScroll()
  }
}

onMounted(() => {
  const element = viewport.value
  if (!element) return
  syncScroll()
  resizeObserver = new ResizeObserver(syncScroll)
  resizeObserver.observe(element)
  if (element.firstElementChild) resizeObserver.observe(element.firstElementChild)
})

onBeforeUnmount(() => resizeObserver?.disconnect())
</script>

<template>
  <div class="min-w-0 max-w-full">
    <div ref="viewport" role="region" :aria-label="label" tabindex="0" :class="viewportClass"
      class="overflow-auto overscroll-x-contain focus-visible:outline-2 focus-visible:outline-teal-700"
      @scroll.passive="syncScroll">
      <slot />
    </div>
    <label v-if="limit > 0" class="mt-2 flex min-h-8 items-center gap-3 px-1 text-xs text-slate-600 lg:hidden">
      <span class="shrink-0">Scroll sideways</span>
      <input type="range" :aria-label="`Scroll ${label} horizontally`" min="0" :max="limit" :value="position"
        class="h-7 min-w-0 flex-1 cursor-pointer accent-teal-700" @input="seek" />
    </label>
  </div>
</template>

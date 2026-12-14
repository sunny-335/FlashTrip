<script setup lang="ts">
/** 简化版对话框：Teleport + 遮罩 + ESC/点击遮罩关闭，v-model 控制显隐。
 *  closable=false 时用于强制流程（首次改密 / 首次引导）：隐藏关闭按钮、禁用 ESC 与遮罩关闭。 */
import { onBeforeUnmount, watch } from 'vue'
import { X } from 'lucide-vue-next'

const open = defineModel<boolean>({ default: false })
const props = withDefaults(
  defineProps<{ title?: string; description?: string; width?: string; closable?: boolean }>(),
  { title: '', description: '', width: 'max-w-md', closable: true },
)

function close() {
  if (!props.closable) return
  open.value = false
}
function onKey(e: KeyboardEvent) {
  if (e.key === 'Escape' && open.value && props.closable) close()
}
watch(open, (v) => {
  if (typeof window === 'undefined') return
  if (v) window.addEventListener('keydown', onKey)
  else window.removeEventListener('keydown', onKey)
}, { immediate: true })
onBeforeUnmount(() => {
  if (typeof window !== 'undefined') window.removeEventListener('keydown', onKey)
})
</script>

<template>
  <Teleport to="body">
    <Transition name="dialog">
      <div v-if="open" class="dialog-root fixed inset-0 z-50 flex items-center justify-center p-3 sm:p-4">
        <div class="absolute inset-0 bg-black/45 backdrop-blur-[3px]" @click="close" />
        <div :class="['dialog-panel relative flex max-h-[calc(100dvh-1.5rem)] w-full flex-col overflow-hidden rounded-2xl border border-border/80 bg-card shadow-2xl sm:max-h-[calc(100dvh-2rem)]', width]" role="dialog" aria-modal="true">
          <div v-if="title || description" class="flex items-start justify-between gap-4 border-b border-border/80 bg-card/95 px-5 py-4">
            <div>
              <h2 v-if="title" class="text-base font-semibold text-foreground">{{ title }}</h2>
              <p v-if="description" class="mt-1 text-xs leading-relaxed text-muted-foreground">{{ description }}</p>
            </div>
            <button v-if="closable" class="rounded-lg p-1.5 text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring" aria-label="关闭" @click="close">
              <X class="h-4 w-4" />
            </button>
          </div>
          <div class="flex-1 overflow-y-auto overscroll-contain px-5 py-4">
            <slot />
          </div>
          <div v-if="$slots.footer" class="flex justify-end gap-2 border-t border-border/80 bg-muted/20 px-5 py-3.5">
            <slot name="footer" />
          </div>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>

<style scoped>
.dialog-enter-active,
.dialog-leave-active {
  transition: opacity 180ms ease;
}
.dialog-enter-active .dialog-panel,
.dialog-leave-active .dialog-panel {
  transition: opacity 180ms ease, transform 220ms cubic-bezier(.2, .8, .2, 1);
}
.dialog-enter-from,
.dialog-leave-to {
  opacity: 0;
}
.dialog-enter-from .dialog-panel,
.dialog-leave-to .dialog-panel {
  opacity: 0;
  transform: translateY(12px) scale(.985);
}
@media (prefers-reduced-motion: reduce) {
  .dialog-enter-active,
  .dialog-leave-active,
  .dialog-enter-active .dialog-panel,
  .dialog-leave-active .dialog-panel {
    transition: none;
  }
}
</style>

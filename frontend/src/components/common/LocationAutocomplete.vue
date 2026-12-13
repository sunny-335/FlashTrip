<script lang="ts">
/** 仅由可靠 POI 搜索结果产生坐标；手动输入只能通过 clear 事件使旧坐标失效。 */
export interface LocationSelection {
  id: string
  name: string
  address: string
  lng: number
  lat: number
  coord_system: 'WGS84'
  category: string
  provider: string
}
</script>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, useId, watch } from 'vue'
import { Loader2, MapPin, Search, X } from 'lucide-vue-next'
import { api, ApiError } from '@/lib/api'

interface PoiResult {
  id: string
  name: string
  address: string
  lng: number
  lat: number
  coord_system: string
  category: string
  provider: string
}

const props = withDefaults(
  defineProps<{
    modelValue?: string
    disabled?: boolean
    placeholder?: string
    debounce?: number
  }>(),
  { modelValue: '', disabled: false, placeholder: '搜索地点名称或地址', debounce: 300 },
)
const emit = defineEmits<{
  'update:modelValue': [value: string]
  select: [location: LocationSelection]
  clear: []
}>()

const input = ref<HTMLInputElement | null>(null)
const results = ref<PoiResult[]>([])
const loading = ref(false)
const error = ref('')
const searched = ref(false)
const open = ref(false)
const activeIndex = ref(-1)
const composing = ref(false)
const listId = `location-list-${useId()}`
let debounceTimer: ReturnType<typeof setTimeout> | null = null
let requestVersion = 0
let lastEmittedValue = props.modelValue

const showPanel = computed(() =>
  open.value && !props.disabled
  && (loading.value || Boolean(error.value) || searched.value || results.value.length > 0),
)

function clearTimer() {
  if (debounceTimer !== null) {
    clearTimeout(debounceTimer)
    debounceTimer = null
  }
}

function resetSearch() {
  requestVersion += 1
  clearTimer()
  results.value = []
  loading.value = false
  error.value = ''
  searched.value = false
  open.value = false
  activeIndex.value = -1
}

function updateValue(value: string) {
  lastEmittedValue = value
  emit('update:modelValue', value)
}

function isReliablePoi(poi: PoiResult): boolean {
  return Boolean(poi.name?.trim())
    && poi.coord_system?.toUpperCase() === 'WGS84'
    && Number.isFinite(poi.lng) && poi.lng >= -180 && poi.lng <= 180
    && Number.isFinite(poi.lat) && poi.lat >= -90 && poi.lat <= 90
}

async function search(keyword: string, version: number) {
  if (version !== requestVersion || props.disabled) return
  loading.value = true
  open.value = true
  error.value = ''
  try {
    const found = await api.get<PoiResult[]>(`/map/poi/search?q=${encodeURIComponent(keyword)}`)
    if (version !== requestVersion) return
    results.value = (Array.isArray(found) ? found : []).filter(isReliablePoi)
    searched.value = true
    activeIndex.value = results.value.length ? 0 : -1
  } catch (e) {
    if (version !== requestVersion) return
    const message = e instanceof ApiError ? e.message : (e as Error)?.message || '请稍后重试'
    error.value = `地点搜索失败：${message}`
    results.value = []
    searched.value = true
    activeIndex.value = -1
  } finally {
    if (version === requestVersion) loading.value = false
  }
}

function queueSearch(value: string) {
  clearTimer()
  const version = ++requestVersion
  const keyword = value.trim()
  results.value = []
  loading.value = false
  error.value = ''
  searched.value = false
  activeIndex.value = -1
  open.value = false
  if (!keyword || props.disabled) return
  debounceTimer = setTimeout(() => {
    debounceTimer = null
    void search(keyword, version)
  }, props.debounce)
}

function onInput(event: Event) {
  const value = (event.target as HTMLInputElement).value
  updateValue(value)
  // 每次人工改动都让旧 POI / 坐标失效，调用方只可重新通过 select 回填。
  emit('clear')
  if (composing.value || (event as InputEvent).isComposing) return
  queueSearch(value)
}

function onCompositionStart() {
  composing.value = true
  resetSearch()
}

function onCompositionEnd(event: CompositionEvent) {
  composing.value = false
  const value = (event.target as HTMLInputElement).value
  if (value !== props.modelValue) {
    updateValue(value)
    emit('clear')
  }
  queueSearch(value)
}

function selectPoi(poi: PoiResult) {
  if (!isReliablePoi(poi)) return
  resetSearch()
  updateValue(poi.name)
  emit('select', {
    id: poi.id,
    name: poi.name,
    address: poi.address || '',
    lng: poi.lng,
    lat: poi.lat,
    coord_system: 'WGS84',
    category: poi.category || '',
    provider: poi.provider || '',
  })
}

function clearValue() {
  resetSearch()
  updateValue('')
  emit('clear')
  input.value?.focus()
}

function onFocus() {
  if (loading.value || error.value || searched.value || results.value.length) open.value = true
}

function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && open.value) {
    event.preventDefault()
    event.stopPropagation()
    open.value = false
    return
  }
  if (composing.value || event.isComposing) {
    if (event.key === 'Enter') {
      event.preventDefault()
      event.stopPropagation()
    }
    return
  }
  if ((event.key === 'ArrowDown' || event.key === 'ArrowUp') && results.value.length) {
    event.preventDefault()
    open.value = true
    const step = event.key === 'ArrowDown' ? 1 : -1
    activeIndex.value = (activeIndex.value + step + results.value.length) % results.value.length
    return
  }
  if (event.key === 'Enter' && open.value && results.value[activeIndex.value]) {
    event.preventDefault()
    event.stopPropagation()
    selectPoi(results.value[activeIndex.value])
  }
}

watch(() => props.modelValue, (value) => {
  if (value === lastEmittedValue) return
  lastEmittedValue = value
  resetSearch()
})
watch(() => props.disabled, (disabled) => {
  if (disabled) resetSearch()
})
onBeforeUnmount(resetSearch)
</script>

<template>
  <div class="relative w-full">
    <Search class="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
    <input
      ref="input"
      :value="modelValue"
      :disabled="disabled"
      :placeholder="placeholder"
      role="combobox"
      autocomplete="off"
      aria-autocomplete="list"
      :aria-expanded="showPanel"
      :aria-controls="listId"
      :aria-activedescendant="showPanel && activeIndex >= 0 ? `${listId}-${activeIndex}` : undefined"
      class="flex h-9 w-full rounded-lg border border-input bg-card px-9 py-1 text-sm text-foreground shadow-sm outline-none transition placeholder:text-muted-foreground focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-50"
      @input="onInput"
      @compositionstart="onCompositionStart"
      @compositionend="onCompositionEnd"
      @keydown="onKeydown"
      @focus="onFocus"
      @blur="open = false"
    />
    <Loader2 v-if="loading" class="absolute right-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 animate-spin text-muted-foreground" />
    <button
      v-else-if="modelValue && !disabled"
      type="button"
      class="absolute right-2 top-1/2 flex h-6 w-6 -translate-y-1/2 items-center justify-center rounded-md text-muted-foreground hover:bg-muted hover:text-foreground"
      aria-label="清除地点"
      @mousedown.prevent
      @click="clearValue"
    >
      <X class="h-3.5 w-3.5" />
    </button>

    <div
      v-if="showPanel"
      :id="listId"
      role="listbox"
      class="absolute left-0 right-0 top-full z-40 mt-1 max-h-64 overflow-y-auto rounded-lg border border-border bg-card p-1.5 shadow-lg"
    >
      <p v-if="loading" class="flex items-center justify-center gap-1.5 px-3 py-3 text-xs text-muted-foreground">
        <Loader2 class="h-3.5 w-3.5 animate-spin" /> 正在搜索地点…
      </p>
      <p v-else-if="error" class="rounded-md border border-destructive/40 bg-destructive/5 px-2.5 py-2 text-xs text-destructive">
        {{ error }}
      </p>
      <p v-else-if="searched && !results.length" class="px-3 py-3 text-center text-xs text-muted-foreground">
        没有找到带可靠坐标的匹配地点
      </p>
      <button
        v-for="(poi, index) in results"
        v-else
        :id="`${listId}-${index}`"
        :key="`${poi.provider}-${poi.id}`"
        type="button"
        role="option"
        :aria-selected="index === activeIndex"
        class="flex w-full items-start gap-2 rounded-md px-2.5 py-2 text-left transition-colors"
        :class="index === activeIndex ? 'bg-muted' : 'hover:bg-muted/60'"
        @mousedown.prevent
        @mouseenter="activeIndex = index"
        @click="selectPoi(poi)"
      >
        <MapPin class="mt-0.5 h-3.5 w-3.5 shrink-0 text-primary" />
        <span class="min-w-0 flex-1">
          <span class="block truncate text-xs font-medium text-foreground">{{ poi.name }}</span>
          <span class="mt-0.5 block truncate text-[11px] text-muted-foreground">{{ poi.address || '暂无详细地址' }}</span>
          <span v-if="poi.category" class="mt-0.5 block truncate text-[10px] text-muted-foreground">{{ poi.category }}</span>
        </span>
      </button>
    </div>
  </div>
</template>

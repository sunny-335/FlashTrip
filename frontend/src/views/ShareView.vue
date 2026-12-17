<script setup lang="ts">
/** 公开分享视图（standalone / public）：仅凭 token 读取只读行程快照。
 *  GET /share/{token} 不需要登录；渲染行程、交通、预订、物品、可选费用与对外瞬间。
 *  全程只读，无任何编辑或登录入口；链接失效时给出统一中文提示。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import {
  CalendarDays, MapPin, Route, Hotel, Backpack, Wallet, Camera,
  Check, X, Loader2, Image as ImageIcon,
} from 'lucide-vue-next'
import maplibregl from 'maplibre-gl'
import type { Map as MlMap, Marker as MlMarker, StyleSpecification } from 'maplibre-gl'
import 'maplibre-gl/dist/maplibre-gl.css'
import { api } from '@/lib/api'
import {
  fromWgs84, toWgs84Auto, normalizeCoordSystem, type CoordSystem,
} from '@/lib/coord'
import { ensureRouteLayers, type OverlayMarker } from '@/components/map/overlayRegistry'

interface TripInfo {
  id: string
  title: string
  destination: string | null
  start_date: string | null
  end_date: string | null
  status: string
  cover_url: string | null
}
interface Transport {
  id: string
  mode: string
  from_name: string | null
  to_name: string | null
  depart_at: string | null
  arrive_at: string | null
  seat: string | null
}
interface Booking {
  id: string
  type: string
  vendor: string | null
  holder: string | null
  start_at: string | null
  end_at: string | null
  status: string
  note: string | null
}
interface PackingGroup {
  list: { id: string; name: string }
  items: { id: string; name: string; qty: number; checked: boolean }[]
}
interface Expense {
  id: string
  category: string
  amount: number
  currency: string
  occurred_at: string | null
  note: string | null
}
interface Moment {
  id: string
  content: string | null
  mood: string | null
  lng: number | null
  lat: number | null
  taken_at: string | null
  media_json: string | null
}
interface PlanItemShare {
  id: string
  title: string | null
  subtitle: string | null
  type: string | null
  day_id: string | null
  sort_key: string | null
  lng: number | null
  lat: number | null
  coord_system: string | null
  address: string | null
  start_time: string | null
  end_time: string | null
}
/** 行程日：每日行程按它分组，保证与行程页的天序一致。 */
interface ShareDay {
  id: string
  day_index: number
  date: string | null
  title: string | null
}
interface ShareMapConfig {
  providerId: string
  label: string
  coordSystem: string
  attribution: string
  style: Record<string, unknown>
  fallback?: boolean
  ownerProviderId?: string | null
}
interface ShareSnapshot {
  trip: TripInfo
  transports: Transport[]
  bookings: Booking[]
  packing: PackingGroup[]
  expenses: Expense[] | null
  moments: Moment[]
  trip_days: ShareDay[]
  plan_items: PlanItemShare[]
  map: ShareMapConfig | null
  generated_at: string
}

const route = useRoute()
const token = computed(() => String(route.params.token ?? ''))
const data = ref<ShareSnapshot | null>(null)
const loading = ref(true)
const error = ref('')
/** 点击瞬间图片放大查看（纯只读交互）。 */
const previewUrl = ref('')

/** 公开路线地图：匿名加载后端直连瓦片，坐标按 map.coordSystem 转换后绘制。 */
const mapContainer = ref<HTMLElement | null>(null)
const mapError = ref('')
let shareMap: MlMap | null = null
let shareMarkers: MlMarker[] = []
/** 容器尺寸变化（首屏布局抖动 / 旋转屏幕）后重算画布，避免地图空白。 */
let shareResizeObserver: ResizeObserver | null = null

/** 把分享返回的 plan_items 归一化为 WGS84 OverlayMarker（与 MapPane 共用 toWgs84Auto 入口）。 */
const locatedItems = computed<OverlayMarker[]>(() => {
  return (data.value?.plan_items ?? [])
    .filter((i) => i && typeof i.lng === 'number' && typeof i.lat === 'number'
      && Number.isFinite(i.lng) && Number.isFinite(i.lat))
    .map((i) => {
      const [lng, lat] = toWgs84Auto(i.lng as number, i.lat as number, i.coord_system)
      return {
        id: String(i.id),
        lng,
        lat,
        title: String(i.title ?? i.subtitle ?? '地点'),
        meta: { type: i.type ?? null, day_id: i.day_id ?? null },
      }
    })
})
const hasMap = computed(() => Boolean(data.value?.map) && locatedItems.value.length > 0)

/** 每日行程：按行程日的天序分组，未挂到行程日的条目统一落到末尾「待规划」。
 *  条目是否带坐标与是否展示无关 —— 无坐标的地点在列表里照常出现。 */
interface ItineraryGroup extends ShareDay {
  items: PlanItemShare[]
}
const itineraryGroups = computed<ItineraryGroup[]>(() => {
  const d = data.value
  if (!d) return []
  const days = d.trip_days ?? []
  const known = new Set(days.map((day) => day.id))
  const grouped = new Map<string, PlanItemShare[]>()
  const loose: PlanItemShare[] = []
  for (const item of d.plan_items ?? []) {
    if (item.day_id && known.has(item.day_id)) {
      const list = grouped.get(item.day_id) ?? []
      list.push(item)
      grouped.set(item.day_id, list)
    } else {
      loose.push(item)
    }
  }
  const groups: ItineraryGroup[] = days
    .map((day) => ({ ...day, items: grouped.get(day.id) ?? [] }))
    .filter((day) => day.items.length > 0)
  if (loose.length) {
    groups.push({ id: 'unplanned', day_index: 0, date: null, title: '待规划', items: loose })
  }
  return groups
})
const hasItinerary = computed(() => itineraryGroups.value.length > 0)

/** 条目时间是 ISO 时间戳，只展示到分钟；无时间则不占位。 */
function formatItemTime(v: string | null): string {
  if (!v) return ''
  const [datePart, timePart] = v.replace('T', ' ').split(' ')
  const hhmm = (timePart || '').slice(0, 5)
  return datePart && hhmm ? hhmm : ''
}

const statusLabel: Record<string, string> = {
  planned: '计划中', ongoing: '进行中', completed: '已完成', archived: '已归档',
}
const modeLabel: Record<string, string> = {
  flight: '飞机', train: '火车', high_speed_rail: '高铁 / 动车', rail: '普通火车',
  car: '自驾', bus: '大巴', ferry: '轮渡', walk: '步行', other: '其他',
}
const bookingTypeLabel: Record<string, string> = {
  flight: '机票', hotel: '酒店', train: '火车', ticket: '门票', other: '其他',
}
const bookingStatusLabel: Record<string, string> = {
  pending: '待确认', confirmed: '已确认', cancelled: '已取消',
}
const categoryLabel: Record<string, string> = {
  food: '餐饮', lodging: '住宿', transport: '交通', ticket: '门票', shopping: '购物', other: '其他',
}

/** 中文日期：ISO 日期转「2026年5月1日」，空值显示占位。 */
function formatDay(v: string | null): string {
  if (!v) return '未填写'
  const parts = v.slice(0, 10).split('-')
  if (parts.length !== 3) return v
  return `${parts[0]}年${Number(parts[1])}月${Number(parts[2])}日`
}

/** 中文日期时间：ISO 时间戳只展示到分钟。 */
function formatMoment(v: string | null): string {
  if (!v) return ''
  const [d, t] = v.replace('T', ' ').split(' ')
  const parts = (d || '').split('-')
  const day = parts.length === 3 ? `${parts[0]}年${Number(parts[1])}月${Number(parts[2])}日` : d
  return `${day} ${(t || '').slice(0, 5)}`.trim()
}

/** 生成时间来自服务端，按原样展示并附中文说明。 */
const generatedText = computed(() => {
  const raw = data.value?.generated_at
  if (!raw) return '—'
  return formatMoment(raw)
})

/** media_json 为附件 ID 的 JSON 数组字符串；解析失败按无图片处理。 */
function mediaIds(m: Moment): string[] {
  if (!m.media_json) return []
  try {
    const parsed: unknown = JSON.parse(m.media_json)
    if (!Array.isArray(parsed)) return []
    return parsed.filter((x): x is string => typeof x === 'string' && Boolean(x))
  } catch {
    return []
  }
}

/** 附件直接由后端 GET /uploads/{id} 返回文件，可作为图片地址。 */
function mediaUrl(id: string): string {
  return `/api/v1/uploads/${encodeURIComponent(id)}`
}

function hasMoments(): boolean {
  return Boolean(data.value?.moments?.length)
}
function hasPacking(): boolean {
  return Boolean(data.value?.packing?.length)
}

function createShareMarkerEl(title: string): HTMLElement {
  const el = document.createElement('button')
  el.type = 'button'
  el.className = 'ft-share-marker'
  el.title = title
  const dot = document.createElement('span')
  dot.className = 'ft-share-marker__dot'
  const label = document.createElement('span')
  label.className = 'ft-share-marker__label'
  label.textContent = title
  el.append(dot, label)
  return el
}

/** marker 与路线折线共用同一个底图 coord，确保二者必然重合。 */
function rebuildShareMarkers(pts: OverlayMarker[], coord: CoordSystem): void {
  if (!shareMap) return
  for (const mk of shareMarkers) mk.remove()
  shareMarkers = []
  for (const m of pts) {
    const [x, y] = fromWgs84(m.lng, m.lat, coord)
    const marker = new maplibregl.Marker({ element: createShareMarkerEl(m.title), anchor: 'bottom' })
      .setLngLat([x, y])
      .addTo(shareMap)
    shareMarkers.push(marker)
  }
}

function fitShareMap(pts: OverlayMarker[], coord: CoordSystem): void {
  if (!shareMap || !pts.length) return
  if (pts.length > 1) {
    const bounds = new maplibregl.LngLatBounds()
    for (const m of pts) bounds.extend(fromWgs84(m.lng, m.lat, coord))
    shareMap.fitBounds(bounds, { padding: 48, maxZoom: 13, duration: 0 })
  } else {
    shareMap.setCenter(fromWgs84(pts[0].lng, pts[0].lat, coord))
    shareMap.setZoom(11)
  }
}

function disposeShareMap(): void {
  shareResizeObserver?.disconnect()
  shareResizeObserver = null
  for (const mk of shareMarkers) mk.remove()
  shareMarkers = []
  if (shareMap) {
    try { shareMap.remove() } catch { /* 已销毁，忽略 */ }
    shareMap = null
  }
}

/** 数据就绪后初始化地图：路线 source 与 marker 共用同一个底图 coord。 */
function initShareMap(): void {
  disposeShareMap()
  mapError.value = ''
  const d = data.value
  if (!mapContainer.value || !d || !d.map) return
  const pts = locatedItems.value
  if (!pts.length) return
  const coord: CoordSystem = normalizeCoordSystem(d.map.coordSystem)
  try {
    shareMap = new maplibregl.Map({
      container: mapContainer.value,
      style: d.map.style as unknown as string | StyleSpecification,
      center: [104.2, 35.9],
      zoom: 3.2,
      attributionControl: {},
    })
    shareMap.addControl(new maplibregl.NavigationControl({ showCompass: false }), 'bottom-right')
    shareMap.on('load', () => {
      if (!shareMap) return
      // 路线 source 与 DOM marker 同一 coord → 标记与连线始终重合
      ensureRouteLayers(shareMap, pts, coord)
      rebuildShareMarkers(pts, coord)
      fitShareMap(pts, coord)
      // 首屏容器高度可能在初始化后才定下来，load 后强制重算一次画布
      shareMap.resize()
    })
    shareMap.on('error', () => { /* 瓦片 404 等不阻塞使用 */ })
    if (typeof ResizeObserver !== 'undefined' && mapContainer.value) {
      shareResizeObserver = new ResizeObserver(() => shareMap?.resize())
      shareResizeObserver.observe(mapContainer.value)
    }
  } catch (e) {
    mapError.value = (e as Error)?.message || '地图初始化失败'
  }
}

onMounted(async () => {
  try {
    data.value = await api.get<ShareSnapshot>(`/share/${encodeURIComponent(token.value)}`)
  } catch {
    // 无论后端返回何种错误码，分享页统一给出该中文提示，不泄露细节
    error.value = '分享链接无效或已过期'
  } finally {
    // 必须先结束加载态：正文（含地图容器）在 v-if="loading" 为真时并不渲染，
    // 提前初始化会拿到 null 容器，表现为「地图区块在但画布始终空白」。
    loading.value = false
  }
  await nextTick()
  initShareMap()
})

onBeforeUnmount(() => {
  disposeShareMap()
})
</script>

<template>
  <div class="min-h-screen bg-background text-foreground">
    <div class="mx-auto max-w-[900px] space-y-6 px-5 py-8">
      <!-- 品牌头 -->
      <header class="flex items-center justify-between gap-3 border-b border-border pb-4">
        <div class="flex items-center gap-2.5">
          <span class="inline-flex h-8 w-8 items-center justify-center rounded-lg bg-primary text-sm font-semibold text-primary-foreground">瞬</span>
          <div>
            <p class="text-sm font-semibold leading-tight">瞬旅 FlashTrip</p>
            <p class="text-[11px] text-muted-foreground">行程分享 · 只读</p>
          </div>
        </div>
        <span class="rounded-md border border-border px-2 py-1 text-[11px] text-muted-foreground">公开只读页面</span>
      </header>

      <!-- 加载 / 错误 -->
      <div v-if="loading" class="py-20 text-center text-sm text-muted-foreground">
        <Loader2 class="mx-auto mb-2 h-6 w-6 animate-spin" /> 正在打开分享内容…
      </div>
      <div v-else-if="error" class="py-20 text-center">
        <div class="mx-auto max-w-sm rounded-lg border border-border bg-card p-8 shadow-sm">
          <X class="mx-auto mb-3 h-7 w-7 text-destructive" />
          <p class="text-sm font-medium text-foreground">分享链接无效或已过期</p>
          <p class="mt-1.5 text-xs leading-relaxed text-muted-foreground">
            该链接可能已被撤销、超过有效期，或地址填写不完整。请向分享者索取新的链接。
          </p>
        </div>
      </div>

      <template v-else-if="data">
        <!-- 行程概览 -->
        <section class="overflow-hidden rounded-lg border border-border bg-card shadow-sm">
          <img v-if="data.trip.cover_url" :src="data.trip.cover_url" alt="行程封面" class="h-48 w-full object-cover" />
          <div class="p-5">
            <div class="flex flex-wrap items-start justify-between gap-2">
              <h1 class="text-xl font-semibold">{{ data.trip.title || '未命名行程' }}</h1>
              <span class="rounded-md border border-border bg-muted px-2 py-0.5 text-[11px] text-muted-foreground">
                {{ statusLabel[data.trip.status] ?? data.trip.status }}
              </span>
            </div>
            <div class="mt-3 flex flex-wrap gap-x-5 gap-y-1.5 text-xs text-muted-foreground">
              <span v-if="data.trip.destination" class="inline-flex items-center gap-1">
                <MapPin class="h-3.5 w-3.5 text-primary" /> {{ data.trip.destination }}
              </span>
              <span class="inline-flex items-center gap-1">
                <CalendarDays class="h-3.5 w-3.5 text-primary" />
                {{ formatDay(data.trip.start_date) }} — {{ formatDay(data.trip.end_date) }}
              </span>
            </div>
          </div>
        </section>

        <!-- 行程路线地图（公开只读，匿名加载后端直连瓦片） -->
        <section v-if="hasMap" class="space-y-2">
          <h2 class="flex items-center gap-2 text-sm font-semibold"><MapPin class="h-4 w-4 text-primary" /> 行程路线地图</h2>
          <div class="relative h-[380px] w-full overflow-hidden rounded-lg border border-border bg-muted/40">
            <div ref="mapContainer" class="h-full w-full" />
            <p v-if="mapError" class="absolute bottom-8 left-1/2 z-10 max-w-[80%] -translate-x-1/2 rounded-lg border border-destructive/40 bg-card px-2 py-1 text-[11px] text-destructive shadow-sm">
              {{ mapError }}
            </p>
            <div class="pointer-events-none absolute inset-x-0 bottom-1 z-10 flex justify-center px-2">
              <span class="rounded bg-card/85 px-1.5 py-0.5 text-center text-[10px] leading-tight text-foreground/80 shadow-sm">
                {{ data?.map?.attribution }}
              </span>
            </div>
          </div>
        </section>

        <!-- 每日行程：按行程日分组，无坐标的条目同样出现在列表里 -->
        <section v-if="hasItinerary" class="space-y-3">
          <h2 class="flex items-center gap-2 text-sm font-semibold"><CalendarDays class="h-4 w-4 text-primary" /> 每日行程</h2>
          <article
            v-for="g in itineraryGroups"
            :key="g.id"
            class="rounded-lg border border-border bg-card p-3.5 shadow-sm"
          >
            <div class="mb-2 flex flex-wrap items-baseline gap-2 border-b border-border pb-2">
              <span class="text-sm font-semibold">{{ g.day_index ? `第 ${g.day_index} 天` : g.title }}</span>
              <span v-if="g.day_index" class="text-[11px] text-muted-foreground">{{ formatDay(g.date) }}</span>
              <span v-if="g.day_index && g.title" class="text-[11px] text-muted-foreground">· {{ g.title }}</span>
              <span class="ml-auto text-[11px] text-muted-foreground">{{ g.items.length }} 项</span>
            </div>
            <ol class="space-y-2">
              <li v-for="item in g.items" :key="item.id" class="flex gap-2.5">
                <span class="w-10 shrink-0 pt-0.5 text-right font-mono text-[11px] leading-5 text-muted-foreground">
                  {{ formatItemTime(item.start_time) }}
                </span>
                <div class="min-w-0">
                  <p class="truncate text-sm leading-5 text-foreground">{{ item.title || item.subtitle || '未命名安排' }}</p>
                  <p v-if="item.address" class="truncate text-[11px] leading-4 text-muted-foreground">{{ item.address }}</p>
                </div>
              </li>
            </ol>
          </article>
        </section>

        <!-- 交通 -->
        <section v-if="data.transports?.length" class="space-y-3">
          <h2 class="flex items-center gap-2 text-sm font-semibold"><Route class="h-4 w-4 text-primary" /> 交通安排</h2>
          <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div v-for="t in data.transports" :key="t.id" class="rounded-lg border border-border bg-card p-3 shadow-sm">
              <div class="flex items-center gap-2 text-sm font-medium">
                <span class="rounded-md bg-accent px-1.5 py-0.5 text-[11px] text-accent-foreground">{{ modeLabel[t.mode] ?? t.mode }}</span>
                <span class="truncate">{{ t.from_name || '起点' }}</span>
                <span class="text-muted-foreground">→</span>
                <span class="truncate">{{ t.to_name || '终点' }}</span>
              </div>
              <p class="mt-2 text-[11px] leading-relaxed text-muted-foreground">
                {{ formatMoment(t.depart_at) || '未填出发时间' }}<span v-if="t.arrive_at"> → {{ formatMoment(t.arrive_at) }}</span>
                <span v-if="t.seat"> · {{ t.seat }}</span>
              </p>
            </div>
          </div>
        </section>

        <!-- 酒店 / 预订 -->
        <section v-if="data.bookings?.length" class="space-y-3">
          <h2 class="flex items-center gap-2 text-sm font-semibold"><Hotel class="h-4 w-4 text-primary" /> 酒店与预订</h2>
          <div class="overflow-x-auto rounded-lg border border-border bg-card shadow-sm">
            <table class="w-full text-left text-xs">
              <thead class="border-b border-border text-muted-foreground">
                <tr>
                  <th class="px-3 py-2 font-medium">类型 / 供应商</th>
                  <th class="px-3 py-2 font-medium">持有人</th>
                  <th class="px-3 py-2 font-medium">时间</th>
                  <th class="px-3 py-2 font-medium">状态</th>
                </tr>
              </thead>
              <tbody class="divide-y divide-border">
                <tr v-for="b in data.bookings" :key="b.id">
                  <td class="px-3 py-2">
                    <span class="font-medium text-foreground">{{ b.vendor || '未填写供应商' }}</span>
                    <span class="ml-1.5 text-[10px] text-muted-foreground">{{ bookingTypeLabel[b.type] ?? b.type }}</span>
                  </td>
                  <td class="px-3 py-2 text-muted-foreground">{{ b.holder || '—' }}</td>
                  <td class="px-3 py-2 text-muted-foreground">{{ formatMoment(b.start_at) || '—' }}</td>
                  <td class="px-3 py-2 text-muted-foreground">{{ bookingStatusLabel[b.status] ?? b.status }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        <!-- 物品清单 -->
        <section v-if="hasPacking()" class="space-y-3">
          <h2 class="flex items-center gap-2 text-sm font-semibold"><Backpack class="h-4 w-4 text-primary" /> 物品清单</h2>
          <div class="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
            <div v-for="g in data.packing" :key="g.list.id" class="rounded-lg border border-border bg-card p-3 shadow-sm">
              <p class="mb-2 text-sm font-medium">{{ g.list.name }}</p>
              <div class="space-y-1">
                <div v-for="item in g.items" :key="item.id" class="flex items-center gap-1.5 text-xs">
                  <Check v-if="item.checked" class="h-3 w-3 shrink-0 text-primary" />
                  <X v-else class="h-3 w-3 shrink-0 text-muted-foreground" />
                  <span :class="item.checked ? 'text-muted-foreground line-through' : 'text-foreground'">{{ item.name }}</span>
                  <span class="ml-auto text-[10px] text-muted-foreground">×{{ item.qty }}</span>
                </div>
                <p v-if="!g.items.length" class="text-[11px] text-muted-foreground">清单为空</p>
              </div>
            </div>
          </div>
        </section>

        <!-- 费用：分享者可选择不公开，此时后端返回 null -->
        <section v-if="data.expenses !== null" class="space-y-3">
          <h2 class="flex items-center gap-2 text-sm font-semibold"><Wallet class="h-4 w-4 text-primary" /> 费用明细</h2>
          <div class="overflow-x-auto rounded-lg border border-border bg-card shadow-sm">
            <table class="w-full text-left text-xs">
              <thead class="border-b border-border text-muted-foreground">
                <tr>
                  <th class="px-3 py-2 font-medium">分类</th>
                  <th class="px-3 py-2 font-medium">金额</th>
                  <th class="px-3 py-2 font-medium">时间</th>
                  <th class="px-3 py-2 font-medium">备注</th>
                </tr>
              </thead>
              <tbody class="divide-y divide-border">
                <tr v-for="x in data.expenses ?? []" :key="x.id">
                  <td class="px-3 py-2 text-foreground">{{ categoryLabel[x.category] ?? x.category }}</td>
                  <td class="px-3 py-2 font-medium text-foreground">{{ x.currency }} {{ Number(x.amount).toFixed(2) }}</td>
                  <td class="px-3 py-2 text-muted-foreground">{{ formatMoment(x.occurred_at) || '—' }}</td>
                  <td class="px-3 py-2 text-muted-foreground">{{ x.note || '—' }}</td>
                </tr>
                <tr v-if="!data.expenses?.length">
                  <td colspan="4" class="px-3 py-4 text-center text-muted-foreground">暂无费用记录</td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        <!-- 对外展示的瞬间 -->
        <section v-if="hasMoments()" class="space-y-3">
          <h2 class="flex items-center gap-2 text-sm font-semibold"><Camera class="h-4 w-4 text-primary" /> 旅途瞬间</h2>
          <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <article v-for="m in data.moments" :key="m.id" class="rounded-lg border border-border bg-card p-3.5 shadow-sm">
              <p class="whitespace-pre-wrap text-sm leading-relaxed text-foreground">{{ m.content || '（无文字）' }}</p>
              <div v-if="mediaIds(m).length" class="mt-2.5 grid grid-cols-3 gap-1.5">
                <button
                  v-for="id in mediaIds(m)"
                  :key="id"
                  class="aspect-square overflow-hidden rounded-md border border-border bg-muted"
                  @click="previewUrl = mediaUrl(id)"
                >
                  <img :src="mediaUrl(id)" alt="瞬间图片" class="h-full w-full object-cover" />
                </button>
              </div>
              <div class="mt-2.5 flex flex-wrap items-center gap-2 text-[11px] text-muted-foreground">
                <span v-if="m.taken_at">{{ formatMoment(m.taken_at) }}</span>
                <span v-if="m.mood" class="rounded-md border border-border px-1.5 py-0.5">{{ m.mood }}</span>
                <span v-if="m.lng !== null && m.lat !== null" class="inline-flex items-center gap-0.5">
                  <MapPin class="h-3 w-3" /> {{ Number(m.lng).toFixed(4) }}, {{ Number(m.lat).toFixed(4) }}
                </span>
              </div>
            </article>
          </div>
        </section>

        <!-- 全部分区都为空时的兜底 -->
        <div
          v-if="!hasMap && !hasItinerary && !data.transports?.length && !data.bookings?.length && !hasPacking() && data.expenses === null && !hasMoments()"
          class="rounded-lg border border-dashed border-border bg-card/50 px-6 py-10 text-center"
        >
          <ImageIcon class="mx-auto mb-2 h-7 w-7 text-muted-foreground" />
          <p class="text-sm text-muted-foreground">这份分享暂未包含可展示的内容。</p>
        </div>

        <!-- 页脚 -->
        <footer class="border-t border-border pt-4 text-center text-[11px] leading-relaxed text-muted-foreground">
          <p>由 瞬旅 FlashTrip 生成</p>
          <p class="mt-0.5">生成时间：{{ generatedText }}</p>
        </footer>
      </template>
    </div>

    <!-- 图片放大查看：点击遮罩关闭，纯只读 -->
    <div
      v-if="previewUrl"
      class="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-6"
      @click="previewUrl = ''"
    >
      <img :src="previewUrl" alt="瞬间图片大图" class="max-h-full max-w-full rounded-lg object-contain shadow-lg" @click.stop />
      <button class="absolute right-5 top-5 rounded-lg border border-white/40 bg-black/40 p-2 text-white" aria-label="关闭" @click="previewUrl = ''">
        <X class="h-5 w-5" />
      </button>
    </div>
  </div>
</template>

<style>
/* 动态插入的 DOM Marker 不受 scoped 作用域影响，使用带前缀的全局类。 */
.ft-share-marker {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 0;
  border: 0;
  background: transparent;
  cursor: default;
  color: #1c211f;
}
.ft-share-marker__dot {
  width: 12px;
  height: 12px;
  border-radius: 9999px;
  background: #0e9f8e;
  border: 2px solid #fff;
  box-shadow: 0 1px 4px rgba(0, 0, 0, 0.25);
  flex: none;
}
.ft-share-marker__label {
  max-width: 140px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 11px;
  line-height: 16px;
  padding: 0 5px;
  border-radius: 4px;
  background: rgba(255, 255, 255, 0.92);
  border: 1px solid #e4e8e5;
}
</style>

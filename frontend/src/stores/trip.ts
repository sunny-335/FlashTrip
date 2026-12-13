/** 行程列表 / 筛选 / 当前行程 / 概览。字段对齐 TripOut / TripCreate / overview。 */
import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { api } from '@/lib/api'

export type TripStatus = 'planned' | 'ongoing' | 'completed' | 'archived'
/** 对应 /trips?status= 的白名单；TopNavCenter 的 query.filter 也使用相同值。 */
export type TripFilter = 'all' | 'active' | 'completed'

export interface Trip {
  id: string
  owner_id: string
  title: string
  destination: string | null
  destination_lng: number | null
  destination_lat: number | null
  start_date: string | null
  end_date: string | null
  cover_url: string | null
  status: string
  timezone: string
  currency: string
  visibility: string
  traveler_count?: number
  created_at: string | null
  updated_at: string | null
}

export interface TripCreate {
  title: string
  destination?: string | null
  destination_lng?: number | null
  destination_lat?: number | null
  start_date?: string | null
  end_date?: string | null
  cover_url?: string | null
  status?: TripStatus
  timezone?: string
  currency?: string
  visibility?: string
}

export interface TripOverview {
  trip: Trip
  days_count: number
  item_count: number
  planned_count: number
  unplanned_count: number
  geocoded_count: number
}

const LS_KEY = 'flashtrip.currentTripId'

/** 列表 / 概览缓存 TTL：路由切换不重复全量拉取，有变更时主动 invalidate。 */
const LIST_CACHE_TTL = 60_000
const OVERVIEW_CACHE_TTL = 30_000

function readCurrent(): string | null {
  try {
    return typeof localStorage !== 'undefined' ? localStorage.getItem(LS_KEY) : null
  } catch {
    return null
  }
}

export function normalizeFilter(v: unknown): TripFilter {
  return v === 'active' || v === 'completed' ? v : 'all'
}

export const useTripStore = defineStore('trip', () => {
  const trips = ref<Trip[]>([])
  const filter = ref<TripFilter>('all')
  const currentTripId = ref<string | null>(readCurrent())
  const loading = ref(false)
  const error = ref('')

  // 列表缓存：记录已加载的筛选与时间，命中则跳过网络请求
  const loadedFilter = ref<TripFilter | null>(null)
  const loadedAt = ref(0)
  // 概览缓存：按 tripId 缓存，避免仪表盘反复请求同一行程统计
  const overviewCache = new Map<string, { data: TripOverview; at: number }>()

  const currentTrip = computed(() => trips.value.find((t) => t.id === currentTripId.value) ?? null)

  /** 标记列表缓存失效，下次 load 必走网络（新建 / 删除 / 状态变更后调用）。 */
  function invalidate(): void {
    loadedFilter.value = null
    loadedAt.value = 0
  }

  /** 标记某行程概览缓存失效（计划项变更后可调用）。 */
  function invalidateOverview(id?: string): void {
    if (id) overviewCache.delete(id)
    else overviewCache.clear()
  }

  async function load(nextFilter?: TripFilter, force = false): Promise<void> {
    const f = nextFilter ?? filter.value
    const now = Date.now()
    // 命中缓存：同筛选且未过期 → 直接复用，路由切换不再重复全量拉取
    if (!force && loadedFilter.value === f && now - loadedAt.value < LIST_CACHE_TTL) {
      filter.value = f
      return
    }
    if (nextFilter) filter.value = f
    loading.value = true
    error.value = ''
    try {
      trips.value = await api.get<Trip[]>(`/trips?status=${filter.value}`)
      loadedFilter.value = filter.value
      loadedAt.value = now
    } catch (e) {
      error.value = (e as Error).message
    } finally {
      loading.value = false
    }
  }

  async function create(payload: TripCreate): Promise<Trip> {
    const t = await api.post<Trip>('/trips', payload)
    trips.value.push(t)
    invalidate()
    return t
  }

  /** 「设置当前行程」：PUT /trips/{id}/current，并本地持久化便于仪表盘首选。 */
  async function setCurrent(id: string): Promise<void> {
    await api.put(`/trips/${id}/current`)
    currentTripId.value = id
    try {
      if (typeof localStorage !== 'undefined') localStorage.setItem(LS_KEY, id)
    } catch {
      /* 隐私模式下忽略 */
    }
  }

  async function overview(id: string, force = false): Promise<TripOverview> {
    const hit = overviewCache.get(id)
    if (!force && hit && Date.now() - hit.at < OVERVIEW_CACHE_TTL) return hit.data
    const data = await api.get<TripOverview>(`/trips/${id}/overview`)
    overviewCache.set(id, { data, at: Date.now() })
    return data
  }

  return {
    trips, filter, currentTripId, currentTrip, loading, error,
    load, create, setCurrent, overview,
    invalidate, invalidateOverview,
  }
})

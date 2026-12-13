<script setup lang="ts">
/** 仪表盘：当前行程、统计卡片、最近行程。数据来自 /trips 与 /trips/{id}/overview。 */
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { CalendarDays, MapPinned, ListChecks, Layers3, ArrowUpRight, Plus, Compass, Users, Baby, Home } from 'lucide-vue-next'
import { formatDate } from '@/lib/utils'
import { ApiError } from '@/lib/api'
import Card from '@/components/ui/Card.vue'
import Button from '@/components/ui/Button.vue'
import Badge from '@/components/ui/Badge.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import Skeleton from '@/components/common/Skeleton.vue'
import { useTripStore, type TripOverview, type Trip } from '@/stores/trip'

/** 列表接口实际返回 TripOut，含人数 / 家庭字段；本地扩展用于只读展示。 */
interface TripPeople extends Trip {
  traveler_count?: number
  has_children?: boolean
  children_count?: number
  family_mode?: boolean
  family_name?: string | null
}

const tripStore = useTripStore()
const router = useRouter()

const overview = ref<TripOverview | null>(null)
const loading = ref(true)
const error = ref('')
const overviewLoading = ref(false)
const overviewError = ref('')

const statusLabel: Record<string, string> = {
  planned: '计划中', ongoing: '进行中', completed: '已完成', archived: '已归档',
}

const stats = computed(() => {
  const o = overview.value
  return [
    { label: '行程天数', value: o?.days_count ?? 0, icon: CalendarDays },
    { label: '计划条目', value: o?.item_count ?? 0, icon: ListChecks },
    { label: '已排入天', value: o?.planned_count ?? 0, icon: Layers3 },
    { label: '待规划池', value: o?.unplanned_count ?? 0, icon: Compass },
    { label: '已定位', value: o?.geocoded_count ?? 0, icon: MapPinned },
  ]
})

/** 优先取用户设置的当前行程；否则退回最近一条行程。 */
const focusTrip = computed<TripPeople | null>(() => (tripStore.currentTrip ?? tripStore.trips[0] ?? null) as TripPeople | null)
const recentTrips = computed(() => tripStore.trips.slice(0, 5))

/** 参加人数摘要：总人数 + 儿童数 + 家庭模式。 */
const peopleSummary = computed(() => {
  const t = focusTrip.value
  if (!t) return ''
  const total = Number(t.traveler_count) || 1
  const parts = [`${total} 人参加`]
  if (t.has_children && Number(t.children_count) > 0) parts.push(`含 ${t.children_count} 名儿童`)
  if (t.family_mode) parts.push(t.family_name ? `家庭模式：${t.family_name}` : '家庭模式')
  return parts.join(' · ')
})

async function loadOverview(tripId: string) {
  overviewLoading.value = true
  overviewError.value = ''
  try {
    overview.value = await tripStore.overview(tripId)
  } catch (e) {
    overviewError.value = e instanceof ApiError ? e.message : (e as Error).message
  } finally {
    overviewLoading.value = false
  }
}

onMounted(async () => {
  try {
    await tripStore.load('all')
    const focus = tripStore.currentTrip ?? tripStore.trips[0]
    // 列表完成后立即渲染，统计请求在后台更新局部卡片，不阻塞首屏。
    if (focus) void loadOverview(focus.id)
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : (e as Error).message
  } finally {
    loading.value = false
  }
})

function openTrip(id: string) {
  void router.push(`/trips/${id}/plan`)
}
</script>

<template>
  <div class="page-wrap space-y-5">
    <div class="flex items-end justify-between gap-3">
      <div>
        <h1 class="text-2xl font-bold tracking-tight">仪表盘</h1>
        <p class="mt-1 text-sm text-muted-foreground">行程概览与最近动态</p>
      </div>
      <Button size="sm" @click="router.push('/trips')"><Plus class="h-3.5 w-3.5" /> 管理行程</Button>
    </div>

    <div v-if="error" class="rounded-xl border border-destructive/40 bg-destructive/5 p-3 text-xs text-destructive">{{ error }}</div>

    <!-- 首屏骨架：仅在无缓存数据时展示；命中缓存则瞬时渲染，不闪骨架 -->
    <div v-if="loading && !tripStore.trips.length" class="space-y-5">
      <div class="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
        <div v-for="i in 5" :key="i" class="flex items-center gap-3 rounded-xl border border-border/70 bg-card p-4 soft-shadow">
          <Skeleton shape="circle" width="2.5rem" height="2.5rem" />
          <div class="space-y-1.5">
            <Skeleton :rows="1" width="3rem" height="1.25rem" />
            <Skeleton :rows="1" width="3.5rem" />
          </div>
        </div>
      </div>
      <div class="grid grid-cols-1 gap-4 lg:grid-cols-3">
        <div class="rounded-xl border border-border/70 bg-card p-4 soft-shadow lg:col-span-2">
          <Skeleton :rows="1" width="6rem" height="0.875rem" />
          <div class="mt-4 space-y-2">
            <Skeleton :rows="1" width="50%" height="1.1rem" />
            <Skeleton :rows="1" width="70%" />
          </div>
        </div>
        <div class="rounded-xl border border-border/70 bg-card p-4 soft-shadow">
          <Skeleton :rows="1" width="5rem" height="0.875rem" />
          <div class="mt-4 space-y-2.5">
            <Skeleton v-for="i in 4" :key="i" :rows="1" width="90%" />
          </div>
        </div>
      </div>
    </div>

    <template v-else-if="!tripStore.trips.length">
      <EmptyState
        :icon="MapPinned"
        title="还没有任何行程"
        description="先建一条「周末去杭州」试试：把灵隐寺、西湖骑行、想住的民宿放进待规划池，再拖到第 1 天 / 第 2 天排好顺序，地图上会自动连成路线。"
      >
        <Button size="sm" @click="router.push('/trips')"><Plus class="h-3.5 w-3.5" /> 新建第一条行程</Button>
      </EmptyState>
    </template>

    <template v-else>
      <!-- 统计卡片 -->
      <div class="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
        <Card v-for="s in stats" :key="s.label" class="card-hover flex items-center gap-3">
          <span class="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl cover-gradient text-primary-foreground pop-shadow">
            <component :is="s.icon" class="h-4 w-4" />
          </span>
          <div>
            <Skeleton v-if="overviewLoading && !overview" :rows="1" width="2.5rem" height="1.25rem" />
            <p v-else class="text-xl font-bold leading-tight">{{ overview ? s.value : '—' }}</p>
            <p class="text-[11px] text-muted-foreground">{{ s.label }}</p>
          </div>
        </Card>
      </div>
      <p v-if="overviewError" class="rounded-xl border border-destructive/40 bg-destructive/5 p-3 text-xs text-destructive">
        行程统计加载失败：{{ overviewError }}
      </p>

      <div class="grid grid-cols-1 gap-4 lg:grid-cols-3">
        <!-- 当前/焦点行程 -->
        <Card class="lg:col-span-2">
          <div class="mb-3 flex items-center justify-between">
            <h2 class="text-sm font-semibold">当前行程</h2>
            <span v-if="tripStore.currentTrip" class="text-[11px] text-muted-foreground">已设为当前</span>
          </div>
          <template v-if="focusTrip">
            <div class="flex items-start justify-between gap-3">
              <div>
                <p class="text-base font-medium">{{ focusTrip.title }}</p>
                <p class="mt-1 text-xs text-muted-foreground">
                  {{ focusTrip.destination || '未填写目的地' }} ·
                  {{ formatDate(focusTrip.start_date) }} — {{ formatDate(focusTrip.end_date) }}
                </p>
              </div>
              <Badge :variant="focusTrip.status === 'completed' ? 'secondary' : 'default'">
                {{ statusLabel[focusTrip.status] ?? focusTrip.status }}
              </Badge>
            </div>
            <p v-if="overview" class="mt-3 text-xs text-muted-foreground">
              已排 {{ overview.planned_count }} / {{ overview.item_count }} 个条目，{{ overview.days_count }} 天行程，{{ overview.geocoded_count }} 个地点已定位。
            </p>
            <!-- 人数 / 儿童 / 家庭摘要 -->
            <div v-if="peopleSummary" class="mt-3 flex flex-wrap items-center gap-2 rounded-lg bg-accent/40 px-3 py-2 text-xs text-accent-foreground">
              <Users class="h-3.5 w-3.5 text-primary" />
              <span>{{ peopleSummary }}</span>
              <Baby v-if="focusTrip.has_children" class="ml-1 h-3.5 w-3.5 text-primary" />
              <Home v-if="focusTrip.family_mode" class="ml-1 h-3.5 w-3.5 text-primary" />
            </div>
            <Button class="mt-4" size="sm" @click="openTrip(focusTrip.id)">
              打开行程规划 <ArrowUpRight class="h-3.5 w-3.5" />
            </Button>
          </template>
          <p v-else class="text-xs text-muted-foreground">暂无行程。</p>
        </Card>

        <!-- 最近行程 -->
        <Card>
          <h2 class="mb-3 text-sm font-semibold">最近行程</h2>
          <div class="space-y-1">
            <button
              v-for="t in recentTrips"
              :key="t.id"
              class="flex w-full items-center justify-between gap-2 rounded-lg px-2 py-2 text-left hover:bg-muted"
              @click="openTrip(t.id)"
            >
              <span class="min-w-0">
                <span class="block truncate text-xs font-medium">{{ t.title }}</span>
                <span class="block truncate text-[11px] text-muted-foreground">{{ formatDate(t.start_date) }}</span>
              </span>
              <ArrowUpRight class="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
            </button>
          </div>
        </Card>
      </div>
    </template>
  </div>
</template>

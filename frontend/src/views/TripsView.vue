<script setup lang="ts">
/** 行程列表：内容区下方做「全部 / 未完成 / 已完成」筛选（读 route.query.filter），
 *  新建 / 编辑走 TripFormDialog（含人数、儿童、家庭），删除用「是 / 否」二次确认。
 */
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { CalendarDays, MapPin, Plus, Pencil, Trash2, Users, Baby, Home } from 'lucide-vue-next'
import { formatDate } from '@/lib/utils'
import { api, ApiError } from '@/lib/api'
import Button from '@/components/ui/Button.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import ConfirmDialog from '@/components/common/ConfirmDialog.vue'
import Skeleton from '@/components/common/Skeleton.vue'
import TripFormDialog from '@/components/trip/TripFormDialog.vue'
import { normalizeFilter, useTripStore, type TripFilter, type Trip } from '@/stores/trip'

/** 列表接口实际返回 TripOut，含人数 / 家庭字段；本地扩展用于只读展示。 */
interface TripCard extends Trip {
  traveler_count?: number
  has_children?: boolean
  children_count?: number
  family_mode?: boolean
  family_name?: string | null
}

const route = useRoute()
const router = useRouter()
const tripStore = useTripStore()

const tabs: { k: TripFilter; t: string }[] = [
  { k: 'all', t: '全部' },
  { k: 'active', t: '未完成' },
  { k: 'completed', t: '已完成' },
]
const filter = ref<TripFilter>(normalizeFilter(route.query.filter))
const statusLabel: Record<string, string> = {
  planned: '计划中', ongoing: '进行中', completed: '已完成', archived: '已归档',
}

/** 大列表渐进渲染：先渲染前 N 张卡片，避免行程很多时一次性渲染几百张造成卡顿。 */
const PAGE_SIZE = 12
const visibleCount = ref(PAGE_SIZE)

// query.filter 变化即重新拉取（顶部中央导航的筛选链接也写同一 query）；store 命中缓存时不重复请求
watch(
  () => route.query.filter,
  (v) => {
    filter.value = normalizeFilter(v)
    visibleCount.value = PAGE_SIZE
    void tripStore.load(filter.value)
  },
  { immediate: true },
)

function setFilter(k: TripFilter) {
  void router.push({ path: '/trips', query: { filter: k } })
}

// ---------------------------------------------------------------- 新建 / 编辑行程
const formOpen = ref(false)
const editingTripId = ref<string | undefined>(undefined)

function openCreate() {
  editingTripId.value = undefined
  formOpen.value = true
}
function openEdit(id: string) {
  editingTripId.value = id
  formOpen.value = true
}
async function onSaved(tripId: string, created: boolean) {
  // 新建 / 编辑后列表可能变化，主动失效缓存并强制刷新
  tripStore.invalidate()
  await tripStore.load(filter.value, true)
  if (created) await router.push(`/trips/${tripId}/plan`)
}

// ---------------------------------------------------------------- 删除行程（是 / 否 二次确认）
const deleteTarget = ref<TripCard | null>(null)
const deleting = ref(false)
const deleteError = ref('')

function messageOf(e: unknown): string {
  return e instanceof ApiError ? e.message : (e as Error)?.message || '操作失败'
}
async function confirmDelete() {
  if (!deleteTarget.value) return
  deleting.value = true
  deleteError.value = ''
  try {
    await api.del(`/trips/${encodeURIComponent(deleteTarget.value.id)}`)
    deleteTarget.value = null
    tripStore.invalidate()
    await tripStore.load(filter.value, true)
  } catch (e) {
    deleteError.value = messageOf(e)
  } finally {
    deleting.value = false
  }
}

const emptyText = computed(() =>
  filter.value === 'all'
    ? '还没有行程。新建一条「五一去成都」，把宽窄巷子、熊猫基地、想吃的火锅店先收进待规划池，再拖进各天。'
    : '该筛选下暂无行程，试试切换到「全部」。',
)

/** 列表项按扩展类型读取人数 / 家庭字段（接口已返回，仅前端类型未声明）。 */
const cards = computed<TripCard[]>(() => tripStore.trips as TripCard[])
/** 渐进渲染：只渲染可见区间内的卡片，行程很多时避免一次性渲染大量 DOM。 */
const visibleCards = computed<TripCard[]>(() => cards.value.slice(0, visibleCount.value))
const hasMore = computed(() => visibleCount.value < cards.value.length)
function loadMore() { visibleCount.value += PAGE_SIZE }

function openTrip(id: string) {
  void router.push(`/trips/${id}/plan`)
}

/** 人数摘要：成人数、儿童数与家庭模式一行展示。 */
function peopleText(t: TripCard): string {
  const total = Number(t.traveler_count) || 1
  const parts = [`${total} 人`]
  if (t.has_children && Number(t.children_count) > 0) parts.push(`含 ${t.children_count} 名儿童`)
  if (t.family_mode) parts.push(t.family_name ? `家庭：${t.family_name}` : '家庭模式')
  return parts.join(' · ')
}
</script>

<template>
  <div class="page-wrap space-y-5">
    <div class="flex items-center justify-between gap-3">
      <div class="min-w-0">
        <div class="flex flex-wrap items-center gap-3">
          <h1 class="text-lg font-semibold">行程</h1>
          <div class="segmented">
            <button v-for="t in tabs" :key="t.k" :class="{ 'is-active': filter === t.k }" @click="setFilter(t.k)">{{ t.t }}</button>
          </div>
        </div>
        <p class="mt-0.5 text-xs text-muted-foreground">管理你的全部旅程</p>
      </div>
      <Button size="sm" @click="openCreate"><Plus class="h-3.5 w-3.5" /> <span class="hidden sm:inline">新建行程</span><span class="sm:hidden">新建</span></Button>
    </div>

    <div v-if="tripStore.error || deleteError" class="rounded-lg border border-destructive/40 bg-destructive/5 p-3 text-xs text-destructive">
      {{ tripStore.error || deleteError }}
    </div>

    <!-- 首屏骨架：行程卡片占位，避免空白等待 -->
    <div v-if="tripStore.loading" class="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
      <div v-for="i in 6" :key="i" class="overflow-hidden rounded-xl border border-border/70 bg-card soft-shadow">
        <div class="cover-gradient h-24 w-full"></div>
        <div class="space-y-2 p-4">
          <Skeleton :rows="1" width="60%" height="1rem" />
          <Skeleton :rows="1" width="80%" />
          <Skeleton :rows="1" width="50%" />
        </div>
        <div class="flex justify-end gap-1.5 border-t border-border/70 px-3 py-2">
          <Skeleton shape="rect" width="4rem" height="2.25rem" rounded="0.5rem" />
          <Skeleton shape="rect" width="4rem" height="2.25rem" rounded="0.5rem" />
        </div>
      </div>
    </div>

    <template v-else-if="!tripStore.trips.length">
      <EmptyState :icon="MapPin" title="这里还空着" :description="emptyText">
        <Button v-if="filter === 'all'" size="sm" @click="openCreate"><Plus class="h-3.5 w-3.5" /> 新建行程</Button>
        <Button v-else variant="outline" size="sm" @click="setFilter('all')">查看全部</Button>
      </EmptyState>
    </template>

    <div v-else class="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
      <div
        v-for="t in visibleCards"
        :key="t.id"
        class="card-hover group flex flex-col overflow-hidden rounded-xl border border-border/70 bg-card soft-shadow"
      >
        <!-- 渐变封面条：目的地大字 + 状态胶囊 -->
        <div class="cover-gradient relative flex h-24 w-full items-end p-4">
          <div class="absolute inset-0 bg-[radial-gradient(circle_at_15%_20%,rgba(255,255,255,.28),transparent_55%)]"></div>
          <div class="relative flex items-center gap-1.5 text-white">
            <MapPin class="h-5 w-5 shrink-0" />
            <span class="truncate text-lg font-bold drop-shadow-sm">{{ t.destination || '即将出发' }}</span>
          </div>
          <span class="absolute right-3 top-3 rounded-full bg-white/20 px-2 py-0.5 text-[10px] font-medium text-white backdrop-blur">
            {{ statusLabel[t.status] ?? t.status }}
          </span>
        </div>
        <button class="flex-1 p-4 text-left" @click="openTrip(t.id)">
          <h3 class="truncate text-base font-semibold transition-colors group-hover:text-primary">{{ t.title }}</h3>
          <p class="mt-1.5 flex items-center gap-1 text-xs text-muted-foreground">
            <CalendarDays class="h-3.5 w-3.5" />
            {{ formatDate(t.start_date) }} — {{ formatDate(t.end_date) }}
          </p>
          <p class="mt-1.5 flex items-center gap-1 text-xs text-muted-foreground">
            <Users class="h-3.5 w-3.5" /> {{ peopleText(t) }}
          </p>
        </button>
        <div class="flex justify-end gap-1.5 border-t border-border/70 px-3 py-2">
          <Button variant="outline" size="sm" @click="openEdit(t.id)"><Pencil class="h-3.5 w-3.5" /> 编辑</Button>
          <Button variant="ghost" size="sm" class="text-destructive hover:bg-destructive/10 hover:text-destructive" @click="deleteTarget = t"><Trash2 class="h-3.5 w-3.5" /> 删除</Button>
        </div>
      </div>
    </div>

    <!-- 渐进渲染：行程很多时点击加载更多，避免一次性渲染大量 DOM -->
    <div v-if="hasMore" class="flex justify-center pt-1">
      <Button variant="outline" size="sm" @click="loadMore">加载更多（还有 {{ cards.length - visibleCards.length }} 条）</Button>
    </div>

    <!-- 人数 / 儿童 / 家庭说明（筛选入口已统一在页面顶部标题旁） -->
    <p class="flex items-center justify-center gap-1.5 text-[11px] text-muted-foreground">
      <Users class="h-3 w-3" /> 参加人数
      <Baby class="ml-1 h-3 w-3" /> 儿童
      <Home class="ml-1 h-3 w-3" /> 家庭分组，可在新建或编辑行程时设置
    </p>

    <TripFormDialog v-model="formOpen" :trip-id="editingTripId" @saved="(trip, created) => onSaved(trip.id, created)" />

    <ConfirmDialog
      :model-value="!!deleteTarget"
      title="确定要删除这个行程吗？"
      :message="deleteTarget ? `删除「${deleteTarget.title}」后，该行程及其内容将不再显示。` : '删除后该行程将不再显示。'"
      confirm-text="是"
      cancel-text="否"
      danger
      :busy="deleting"
      @update:model-value="(v) => { if (!v) deleteTarget = null }"
      @confirm="confirmDelete"
    />
  </div>
</template>

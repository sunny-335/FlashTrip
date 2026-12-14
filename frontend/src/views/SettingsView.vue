<script setup lang="ts">
/**
 * 设置页：左侧分组竖排导航（桌面常驻 / 手机平板横向标签）+ 右侧内容面板按选中项切换。
 * 各分区组件自治加载与保存：主题走 useUiStore，AI / 地图 / 瞬间可见性走 PUT /settings，
 * 邮件 / 天气 / 备份走各自专用接口。PUT /settings 已移除解锁门禁，登录后即可保存。
 * 分区按当前角色过滤：AI / 地图 / 天气 / 邮件 / 存储 / 备份只有 owner / admin 可见。
 */
import { computed, onMounted, ref, watch, type Component } from 'vue'
import { Settings2 } from 'lucide-vue-next'
import { api, ApiError } from '@/lib/api'
import { bootstrap } from '@/router'
import { useToastStore } from '@/stores/toast'
import SettingsSidebar from '@/components/settings/SettingsSidebar.vue'
import {
  sidebarGroupsFor, visibleSectionKeys, type SidebarGroup,
} from '@/components/settings/sections'
import SettingsSectionAppearance from '@/components/settings/SettingsSectionAppearance.vue'
import SettingsSectionMoments from '@/components/settings/SettingsSectionMoments.vue'
import SettingsSectionAi from '@/components/settings/SettingsSectionAi.vue'
import SettingsSectionMap from '@/components/settings/SettingsSectionMap.vue'
import SettingsSectionAccount from '@/components/settings/SettingsSectionAccount.vue'
import StorageSettings from '@/components/settings/StorageSettings.vue'
import PeopleSettings from '@/components/settings/PeopleSettings.vue'
import MailSettings from '@/components/settings/MailSettings.vue'
import WeatherSettings from '@/components/settings/WeatherSettings.vue'
import BackupSettings from '@/components/settings/BackupSettings.vue'
import SettingsSectionAbout from '@/components/settings/SettingsSectionAbout.vue'

const toastStore = useToastStore()
const active = ref('appearance')
const version = ref('')
/** 当前用户角色；引导未完成时为空 → 按成员处理，先隐藏实例级分区 */
const role = ref<string | null>(null)

const groups = computed<SidebarGroup[]>(() => sidebarGroupsFor(role.value))
const visibleKeys = computed(() => new Set(visibleSectionKeys(role.value)))

// 角色变化后若当前分区已不可见（如成员被降级），回落到人人可用的「外观」
watch(groups, () => {
  if (!visibleKeys.value.has(active.value)) active.value = 'appearance'
})

const componentsByKey: Record<string, Component> = {
  appearance: SettingsSectionAppearance,
  moments: SettingsSectionMoments,
  people: PeopleSettings,
  ai: SettingsSectionAi,
  map: SettingsSectionMap,
  weather: WeatherSettings,
  mail: MailSettings,
  storage: StorageSettings,
  account: SettingsSectionAccount,
  backup: BackupSettings,
  about: SettingsSectionAbout,
}
const current = computed(() => componentsByKey[active.value] ?? SettingsSectionAppearance)

async function load() {
  try {
    const s = await api.get<{ version?: string }>('/settings')
    version.value = s.version || ''
  } catch (e) {
    toastStore.error(e instanceof ApiError ? e.message : '系统配置读取失败')
  }
}

onMounted(async () => {
  // 引导结果已缓存，这里只读角色，不会多发一次请求
  const state = await bootstrap()
  role.value = state.user?.role ?? null
  await load()
})
</script>

<template>
  <div class="mx-auto max-w-[1080px] px-4 py-5 sm:px-5 sm:py-6 pb-[calc(env(safe-area-inset-bottom)+1.5rem)]">
    <div class="mb-5">
      <h1 class="flex items-center gap-2 text-lg font-semibold text-foreground">
        <Settings2 class="h-5 w-5 text-primary" /> 设置
      </h1>
      <p class="mt-0.5 text-xs text-muted-foreground">
        系统配置与偏好
        <span v-if="version" class="ml-1 font-mono text-[10px]">v{{ version }}</span>
      </p>
    </div>

    <div class="flex flex-col gap-5 lg:flex-row lg:gap-6">
      <SettingsSidebar :active="active" :groups="groups" @select="active = $event" />
      <main class="min-w-0 flex-1">
        <!-- 切换分区时重新挂载，保证各分区读取到最新的服务端配置 -->
        <component :is="current" :key="active" />
      </main>
    </div>
  </div>
</template>

/**
 * 设置页分区清单与角色可见性。
 *
 * 实例级配置（AI / 地图 / 天气 / 邮件 / 对象存储 / 备份）在后端统一要求
 * owner / admin：成员进去只会看到加载失败或保存 403。这里按角色直接隐藏，
 * 既避免无意义报错，也不给成员「能改」的错觉。
 *
 * 依赖注入的角色为空（引导尚未完成）时按成员处理 —— 宁可晚一帧显示，
 * 也不要先闪出无权使用的分区。
 */
import {
  Archive, Bot, CloudSun, Eye, HardDrive, Mail, MapPinned, Package, ShieldCheck, Sun, Users,
} from 'lucide-vue-next'
import type { Component } from 'vue'

export interface SidebarItem {
  key: string
  label: string
  icon: Component
  /** 仅 owner / admin 可见（对应后端 require_admin 的实例级设置） */
  adminOnly?: boolean
}

export interface SidebarGroup {
  label: string
  items: SidebarItem[]
}

export const SIDEBAR_GROUPS: SidebarGroup[] = [
  {
    label: '个性化',
    items: [
      { key: 'appearance', label: '外观', icon: Sun },
      { key: 'moments', label: '瞬间默认可见性', icon: Eye },
      { key: 'people', label: '家庭与人员', icon: Users },
    ],
  },
  {
    label: '服务接入',
    items: [
      { key: 'ai', label: '人工智能', icon: Bot, adminOnly: true },
      { key: 'map', label: '地图', icon: MapPinned, adminOnly: true },
      { key: 'weather', label: '天气', icon: CloudSun, adminOnly: true },
      { key: 'mail', label: '邮件通知', icon: Mail, adminOnly: true },
    ],
  },
  {
    label: '账户与数据',
    items: [
      { key: 'storage', label: '对象存储', icon: HardDrive, adminOnly: true },
      { key: 'account', label: '账户与安全', icon: ShieldCheck },
      { key: 'backup', label: '备份', icon: Archive, adminOnly: true },
      { key: 'about', label: '版本与更新', icon: Package },
    ],
  },
]

/** 与后端 ADMIN_ROLES 保持一致。 */
export function isAdminRole(role?: string | null): boolean {
  return role === 'owner' || role === 'admin'
}

/** 过滤出该角色可用的分区；空分组一并去掉，避免出现只有标题的空白分组。 */
export function sidebarGroupsFor(role?: string | null): SidebarGroup[] {
  const admin = isAdminRole(role)
  return SIDEBAR_GROUPS
    .map((group) => ({
      ...group,
      items: group.items.filter((item) => admin || !item.adminOnly),
    }))
    .filter((group) => group.items.length > 0)
}

/** 该角色可见的分区 key（切换角色后用于把当前选中项拉回可用分区）。 */
export function visibleSectionKeys(role?: string | null): string[] {
  return sidebarGroupsFor(role).flatMap((group) => group.items.map((item) => item.key))
}

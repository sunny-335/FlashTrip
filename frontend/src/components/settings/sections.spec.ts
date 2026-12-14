import { describe, expect, it } from 'vitest'
import {
  SIDEBAR_GROUPS, isAdminRole, sidebarGroupsFor, visibleSectionKeys,
} from './sections'

/** 后端 require_admin 保护的实例级设置分区。 */
const ADMIN_ONLY = ['ai', 'map', 'weather', 'mail', 'storage', 'backup']
/** 任何登录用户都能用的分区。 */
const EVERYONE = ['appearance', 'moments', 'people', 'account', 'about']

describe('设置页分区可见性', () => {
  it('owner / admin 可见全部分区', () => {
    for (const role of ['owner', 'admin']) {
      expect(visibleSectionKeys(role).sort()).toEqual([...ADMIN_ONLY, ...EVERYONE].sort())
    }
  })

  it('成员看不到实例级设置（AI / 地图 / 天气 / 邮件 / 存储 / 备份）', () => {
    const keys = visibleSectionKeys('member')
    expect(keys.sort()).toEqual([...EVERYONE].sort())
    for (const key of ADMIN_ONLY) expect(keys).not.toContain(key)
  })

  it('角色未知时按成员处理：引导未完成也不闪出无权分区', () => {
    expect(visibleSectionKeys(null)).toEqual(visibleSectionKeys('member'))
    expect(visibleSectionKeys('')).toEqual(visibleSectionKeys('member'))
  })

  it('分组过滤后不会留下空分组', () => {
    const groups = sidebarGroupsFor('member')
    expect(groups.every((g) => g.items.length > 0)).toBe(true)
    expect(groups.map((g) => g.label)).toEqual(['个性化', '账户与数据'])
  })

  it('角色判定与后端 ADMIN_ROLES 一致', () => {
    expect(isAdminRole('owner')).toBe(true)
    expect(isAdminRole('admin')).toBe(true)
    expect(isAdminRole('member')).toBe(false)
    expect(isAdminRole(undefined)).toBe(false)
  })

  it('清单本身覆盖所有分区，避免删改后漏掉入口', () => {
    const all = SIDEBAR_GROUPS.flatMap((g) => g.items.map((i) => i.key)).sort()
    expect(all).toEqual([...ADMIN_ONLY, ...EVERYONE].sort())
  })
})

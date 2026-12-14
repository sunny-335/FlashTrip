import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Map as MlMap } from 'maplibre-gl'
import {
  useMapSwitch, type AppliedStyle, type MapSwitchHost, type MapSwitchTarget,
} from './useMapSwitch'

/** 最小假地图：只实现 useMapSwitch / overlayRegistry 真正调用到的方法。 */
function fakeMap(options: { failStyles?: string[] } = {}) {
  const listeners: Record<string, Array<() => void>> = {}
  const styles: unknown[] = []
  const map = {
    styles,
    getStyle: () => ({ version: 8, sources: {}, layers: [] }),
    getCenter: () => ({ lng: 116.4, lat: 39.9 }),
    getZoom: () => 5,
    getBearing: () => 0,
    getPitch: () => 0,
    getCanvasContainer: () => ({ style: {} as CSSStyleDeclaration }),
    once(event: string, cb: () => void) {
      ;(listeners[event] ||= []).push(cb)
    },
    off(event: string, cb: () => void) {
      listeners[event] = (listeners[event] || []).filter((fn) => fn !== cb)
    },
    setStyle(style: unknown) {
      if (options.failStyles?.includes(String(style))) throw new Error('瓦片服务不可用')
      styles.push(style)
      // 异步触发 style.load，模拟真实加载过程
      queueMicrotask(() => {
        const callbacks = listeners['style.load'] || []
        listeners['style.load'] = []
        callbacks.forEach((cb) => cb())
      })
    },
    jumpTo: () => {},
    getSource: () => null,
    addSource: () => {},
    addLayer: () => {},
    moveLayer: () => {},
  }
  return map
}

function target(providerId: string, style = `style-${providerId}`): MapSwitchTarget {
  return { providerId, style, coord: 'WGS84' }
}

function buildHost(map: ReturnType<typeof fakeMap> | null) {
  let applied: AppliedStyle | null = null
  const appliedLog: string[] = []
  const host: MapSwitchHost = {
    getMap: () => map as unknown as MlMap | null,
    getMarkers: () => [],
    getSelectedId: () => null,
    rebuildMarkers: () => {},
    restoreSelection: () => {},
    getApplied: () => applied,
    onApplied: (t) => {
      applied = { style: t.style, coord: t.coord }
      appliedLog.push(t.providerId)
    },
  }
  return { host, appliedLog }
}

beforeEach(() => {
  // 环境是 node：补上 applyStyle 用到的 window 定时器
  vi.stubGlobal('window', {
    setTimeout: globalThis.setTimeout,
    clearTimeout: globalThis.clearTimeout,
  })
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('底图快速切换', () => {
  it('切换中连续点击以最后一次为准，排队执行且不丢状态', async () => {
    const map = fakeMap()
    const { host, appliedLog } = buildHost(map)
    const api = useMapSwitch(host)

    const first = api.switchTo(target('A'))
    const second = api.switchTo(target('B')) // A 还在切换：B 排队
    const third = api.switchTo(target('C')) // 顶掉 B：只有 C 会被应用

    expect(api.switching.value).toBe(true)
    await expect(second).resolves.toBe(false)
    await expect(first).resolves.toBe(true)
    await expect(third).resolves.toBe(true)

    expect(map.styles).toEqual(['style-A', 'style-C'])
    // onApplied 只对真正落到画布的目标触发：store 不会停在 B
    expect(appliedLog).toEqual(['A', 'C'])
    expect(api.switching.value).toBe(false)
    expect(api.error.value).toBe('')
  })

  it('最新目标被成功应用后 Promise 为 true，被顶掉的目标不再触发 onApplied', async () => {
    const map = fakeMap()
    const { host, appliedLog } = buildHost(map)
    const api = useMapSwitch(host)

    const results = await Promise.all([
      api.switchTo(target('A')),
      api.switchTo(target('B')),
      api.switchTo(target('C')),
      api.switchTo(target('D')),
    ])

    expect(results).toEqual([true, false, false, true])
    expect(appliedLog).toEqual(['A', 'D'])
  })

  it('切换失败时回滚到上一个样式，并给出错误文案', async () => {
    const map = fakeMap({ failStyles: ['style-bad'] })
    const { host, appliedLog } = buildHost(map)
    const api = useMapSwitch(host)

    await expect(api.switchTo(target('A'))).resolves.toBe(true)
    await expect(api.switchTo(target('bad'))).resolves.toBe(false)

    expect(api.error.value).toContain('底图切换失败')
    // 回滚会重新应用上一次成功的样式，画布不会停在空白样式上
    expect(map.styles).toEqual(['style-A', 'style-A'])
    expect(appliedLog).toEqual(['A'])
    expect(api.switching.value).toBe(false)
  })

  it('没有地图实例时直接返回 false，不进入切换态', async () => {
    const { host } = buildHost(null)
    const api = useMapSwitch(host)

    await expect(api.switchTo(target('A'))).resolves.toBe(false)
    expect(api.switching.value).toBe(false)
  })
})

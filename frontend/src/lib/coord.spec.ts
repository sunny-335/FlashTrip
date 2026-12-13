import { describe, expect, it } from 'vitest'
import {
  fromWgs84, toWgs84, transform, normalizeCoordSystem, toWgs84Auto,
} from './coord'

/** 两点球面距离（米），用于校验往返误差。 */
function distanceM(a: [number, number], b: [number, number]): number {
  const R = 6371000
  const rad = (d: number) => (d * Math.PI) / 180
  const dLat = rad(b[1] - a[1])
  const dLng = rad(b[0] - a[0])
  const la1 = rad(a[1])
  const la2 = rad(b[1])
  const h =
    Math.sin(dLat / 2) ** 2 +
    Math.cos(la1) * Math.cos(la2) * Math.sin(dLng / 2) ** 2
  return 2 * R * Math.asin(Math.sqrt(h))
}

// 国内若干已知点（GCJ-02 坐标）
const POINTS: [number, number][] = [
  [116.397428, 39.90923], // 北京
  [121.473701, 31.230416], // 上海
  [113.264385, 23.129112], // 广州
  [104.066541, 30.572269], // 成都
  [114.057868, 22.543096], // 深圳
]

describe('GCJ-02 ↔ WGS84 往返', () => {
  it('toWgs84 → fromWgs84 回到 GCJ-02，误差 < 1 米', () => {
    for (const p of POINTS) {
      const wgs = toWgs84(p[0], p[1], 'GCJ-02')
      const back = fromWgs84(wgs[0], wgs[1], 'GCJ-02')
      expect(distanceM(p, back)).toBeLessThan(1)
    }
  })

  it('WGS84 → GCJ-02 → WGS84 往返误差 < 1 米', () => {
    for (const p of POINTS) {
      const gcj = transform(p[0], p[1], 'WGS84', 'GCJ-02')
      const wgs = transform(gcj[0], gcj[1], 'GCJ-02', 'WGS84')
      expect(distanceM(p, wgs)).toBeLessThan(1)
    }
  })

  it('GCJ-02 转换确实产生偏移（不是直通）', () => {
    const [lng, lat] = POINTS[0]
    const wgs = toWgs84(lng, lat, 'GCJ-02')
    expect(distanceM([lng, lat], wgs)).toBeGreaterThan(50)
  })
})

describe('BD-09 往返', () => {
  it('BD-09 → WGS84 → BD-09 误差 < 1 米', () => {
    for (const p of POINTS) {
      const wgs = toWgs84(p[0], p[1], 'BD-09')
      const back = fromWgs84(wgs[0], wgs[1], 'BD-09')
      expect(distanceM(p, back)).toBeLessThan(1)
    }
  })
})

describe('CGCS2000 直通', () => {
  it('CGCS2000 ↔ WGS84 不转换，坐标原样返回', () => {
    const p: [number, number] = [116.397428, 39.90923]
    expect(transform(p[0], p[1], 'CGCS2000', 'WGS84')).toEqual(p)
    expect(transform(p[0], p[1], 'WGS84', 'CGCS2000')).toEqual(p)
    expect(toWgs84(p[0], p[1], 'CGCS2000')).toEqual(p)
  })

  it('同坐标系转换原样返回', () => {
    const p: [number, number] = [121.473701, 31.230416]
    expect(transform(p[0], p[1], 'GCJ-02', 'GCJ-02')).toEqual(p)
  })
})

describe('normalizeCoordSystem / toWgs84Auto（渲染前归一化入口）', () => {
  it('归一化后端下发的各种写法，未知/缺失一律 WGS84', () => {
    expect(normalizeCoordSystem('GCJ02')).toBe('GCJ-02')
    expect(normalizeCoordSystem('gcj-02')).toBe('GCJ-02')
    expect(normalizeCoordSystem('GCJ_02')).toBe('GCJ-02')
    expect(normalizeCoordSystem('BD09')).toBe('BD-09')
    expect(normalizeCoordSystem('bd-09')).toBe('BD-09')
    expect(normalizeCoordSystem('CGCS2000')).toBe('CGCS2000')
    expect(normalizeCoordSystem('WGS84')).toBe('WGS84')
    expect(normalizeCoordSystem('wgs84')).toBe('WGS84')
    expect(normalizeCoordSystem(undefined)).toBe('WGS84')
    expect(normalizeCoordSystem(null)).toBe('WGS84')
    expect(normalizeCoordSystem('')).toBe('WGS84')
    expect(normalizeCoordSystem('Mars')).toBe('WGS84')
  })

  it('toWgs84Auto 与 toWgs84 在归一化坐标系后结果一致', () => {
    const p = POINTS[0]
    expect(toWgs84Auto(p[0], p[1], 'GCJ02')).toEqual(toWgs84(p[0], p[1], 'GCJ-02'))
    expect(toWgs84Auto(p[0], p[1], 'BD09')).toEqual(toWgs84(p[0], p[1], 'BD-09'))
    expect(toWgs84Auto(p[0], p[1], 'WGS84')).toEqual(toWgs84(p[0], p[1], 'WGS84'))
    // coord_system 缺失按 WGS84 直通（业务入库契约）
    expect(toWgs84Auto(p[0], p[1], undefined)).toEqual(p)
    expect(toWgs84Auto(p[0], p[1], 'GCJ02')).not.toEqual(p) // 国内确实减偏
  })

  it('渲染一致性：GCJ-02 存储的点经 toWgs84Auto + fromWgs84 回到原显示位置', () => {
    // 模拟某计划项以 GCJ-02 坐标入库并标记 coord_system='GCJ02'：
    // 渲染时先归一化为 WGS84，再转到底图 GCJ-02 —— 应回到原始显示位置（<1m），
    // 于是「以 GCJ-02 存储的点」与「以 WGS84 存储的同一物理点」在底图上重合，
    // 不会出现标记与路线连线错位 / 横跨城市的异常长直线。
    for (const p of POINTS) {
      const display = fromWgs84(...toWgs84Auto(p[0], p[1], 'GCJ02'), 'GCJ-02')
      expect(distanceM(p, display)).toBeLessThan(1)
    }
  })

  it('国内坐标：WGS84 存储点渲染到 GCJ-02 底图时一定加偏（不是直通）', () => {
    const wgs: [number, number] = [116.4074, 39.9042] // 北京天安门 WGS84 近似
    const display = fromWgs84(...toWgs84Auto(wgs[0], wgs[1], 'WGS84'), 'GCJ-02')
    expect(distanceM(wgs, display)).toBeGreaterThan(50)
  })

  it('境外坐标直通：WGS84 存储点渲染到任意底图都不偏移', () => {
    const tokyo: [number, number] = [139.6917, 35.6895] // 中国境外
    for (const coord of ['WGS84', 'GCJ-02', 'BD-09', 'CGCS2000'] as const) {
      const display = fromWgs84(...toWgs84Auto(tokyo[0], tokyo[1], 'WGS84'), coord)
      expect(distanceM(tokyo, display)).toBeLessThan(1)
    }
  })
})

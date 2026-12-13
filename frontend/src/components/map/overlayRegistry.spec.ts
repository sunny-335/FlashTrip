import { describe, expect, it } from 'vitest'
import { buildRouteGeoJSON, type OverlayMarker } from './overlayRegistry'
import { fromWgs84 } from '@/lib/coord'

/** 路线 source 的坐标必须与 marker 用同一个底图 coord 推导，二者才会重合。
 *  本文件锁定 buildRouteGeoJSON 这一唯一入口的契约（纯函数，无需 DOM/地图实例）。 */

function m(id: string, lng: number, lat: number): OverlayMarker {
  return { id, lng, lat, title: id }
}

function coordsOf(geo: unknown): number[][] {
  const g = geo as { features: { geometry: { coordinates: number[][] } }[] }
  return g.features[0]?.geometry?.coordinates ?? []
}

describe('buildRouteGeoJSON 与 marker 共用同一底图 coord', () => {
  const markers = [
    m('a', 116.397428, 39.90923), // 北京
    m('b', 121.473701, 31.230416), // 上海
  ]

  it('路线坐标 = 每个 marker 经 fromWgs84(marker, coord) 转换（同源同 coord）', () => {
    for (const coord of ['WGS84', 'GCJ-02', 'BD-09', 'CGCS2000'] as const) {
      const coords = coordsOf(buildRouteGeoJSON(markers, coord))
      expect(coords).toHaveLength(markers.length)
      markers.forEach((mk, i) => {
        expect(coords[i]).toEqual(fromWgs84(mk.lng, mk.lat, coord))
      })
    }
  })

  it('少于 2 个有效点时不生成 LineString（空集合）', () => {
    expect(coordsOf(buildRouteGeoJSON([m('a', 1, 2)], 'GCJ-02'))).toHaveLength(0)
    expect(coordsOf(buildRouteGeoJSON([], 'GCJ-02'))).toHaveLength(0)
  })

  it('国内点：底图 coord 不同 → 路线坐标不同（加偏确实生效）', () => {
    const c84 = coordsOf(buildRouteGeoJSON(markers, 'WGS84'))
    const cGcj = coordsOf(buildRouteGeoJSON(markers, 'GCJ-02'))
    expect(c84).not.toEqual(cGcj)
  })

  it('境外点：任意底图 coord 下路线坐标均一致（直通不偏移）', () => {
    const overseas = [m('ny', -74.006, 40.7128), m('ldn', -0.1276, 51.5074)]
    const base = coordsOf(buildRouteGeoJSON(overseas, 'WGS84'))
    for (const coord of ['GCJ-02', 'BD-09', 'CGCS2000'] as const) {
      expect(coordsOf(buildRouteGeoJSON(overseas, coord))).toEqual(base)
    }
  })

  it('过滤非法坐标点，不破坏 LineString 构建', () => {
    const mixed: OverlayMarker[] = [
      m('ok', 116.4, 39.9),
      m('bad', Number.NaN, Number.NaN),
      m('ok2', 121.5, 31.2),
    ]
    expect(coordsOf(buildRouteGeoJSON(mixed, 'GCJ-02'))).toHaveLength(2)
  })
})

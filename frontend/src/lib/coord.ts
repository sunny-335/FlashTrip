/** 坐标枢纽：业务坐标统一 WGS84 入库，渲染时按底图坐标系反向转换。 */
import gcoord, { type CRSTypes } from 'gcoord'

export type CoordSystem = 'WGS84' | 'CGCS2000' | 'GCJ-02' | 'BD-09'

/** 后端 / 业务层可能下发 'GCJ02' / 'gcj-02' / 'BD09' 等写法，统一归一化为前端类型。
 *  未知或缺失一律按 WGS84 处理（业务坐标契约：入库恒为 WGS84）。 */
export function normalizeCoordSystem(value?: string | null): CoordSystem {
  switch ((value ?? '').toUpperCase().replace(/[-_]/g, '')) {
    case 'GCJ02': return 'GCJ-02'
    case 'BD09': return 'BD-09'
    case 'CGCS2000': return 'CGCS2000'
    default: return 'WGS84'
  }
}

const TO_GCOORD: Record<CoordSystem, CRSTypes> = {
  WGS84: gcoord.WGS84,
  CGCS2000: gcoord.WGS84, // 与 WGS84 椭球几乎一致，Web 精度可近似互换
  'GCJ-02': gcoord.GCJ02,
  'BD-09': gcoord.BD09,
}

/** 与后端 app/services/map/coord.py 的 _out_of_china 保持完全相同的判定边界。
 *  gcoord 对中国境外坐标仍会施加偏移，必须在此拦截才能保证「境外坐标直通」，
 *  并与后端行为一致（否则境外行程的标记/连线会被错误偏移）。边界取自后端常量：
 *  73.66 < lng < 135.05 且 3.86 < lat < 53.55 视为国内，其余境外直通。 */
function outOfChina(lng: number, lat: number): boolean {
  return !(73.66 < lng && lng < 135.05 && 3.86 < lat && lat < 53.55)
}

export function transform(lng: number, lat: number, from: CoordSystem, to: CoordSystem): [number, number] {
  if (from === to || (from === 'CGCS2000' && to === 'WGS84') || (from === 'WGS84' && to === 'CGCS2000')) {
    return [lng, lat]
  }
  // 境外坐标一律直通：不做任何加偏/减偏
  if (outOfChina(lng, lat)) return [lng, lat]
  const [x, y] = gcoord.transform([lng, lat], TO_GCOORD[from], TO_GCOORD[to])
  return [x, y]
}

/** POI 结果（高德 GCJ-02 / 百度 BD-09 / 天地图 CGCS2000）→ WGS84 入库 */
export function toWgs84(lng: number, lat: number, from: CoordSystem): [number, number] {
  return transform(lng, lat, from, 'WGS84')
}

/** 渲染：WGS84 → 当前底图坐标系（GCJ-02 瓦片上的点必须用 GCJ-02 才对齐） */
export function fromWgs84(lng: number, lat: number, to: CoordSystem): [number, number] {
  return transform(lng, lat, 'WGS84', to)
}

/** 把任意带 coord_system 标记的存储坐标归一化为 WGS84。
 *  这是渲染前的唯一规范化入口：保证 marker 与路线折线都从同一份 WGS84 canonical
 *  坐标出发，再经 fromWgs84 转到同一底图坐标系 —— 二者必然重合，国内坐标只加偏一次。
 *  coord_system 缺失/未知时按 WGS84 直通（业务入库契约）。 */
export function toWgs84Auto(
  lng: number,
  lat: number,
  coordSystem?: string | null,
): [number, number] {
  return toWgs84(lng, lat, normalizeCoordSystem(coordSystem))
}

export const COORD_LABELS: Record<CoordSystem, string> = {
  WGS84: 'WGS84 (GPS/OSM)',
  CGCS2000: 'CGCS2000 (天地图)',
  'GCJ-02': 'GCJ-02 (高德)',
  'BD-09': 'BD-09 (百度)',
}

import type { Checkpoint, RiskLevel, RouteSummary } from './types'

/** Display order for risk segments: worst first. */
export const RISK_ORDER: RiskLevel[] = ['no_travel', 'severe', 'high', 'moderate', 'low']

/** Hex twins of the CSS risk ramp — map styles can't read CSS variables. */
export const RISK_HEX: Record<RiskLevel, string> = {
  low: '#3fa876',
  moderate: '#d9b23d',
  high: '#e2793d',
  severe: '#cf4436',
  no_travel: '#a93a49',
}

/** Darker text-safe variants for chips and labels on light surfaces. */
export const RISK_TEXT: Record<RiskLevel, string> = {
  low: '#1e7a4c',
  moderate: '#8a6d10',
  high: '#a34d10',
  severe: '#b3261e',
  no_travel: '#8f2b3a',
}

export const RISK_LABEL: Record<RiskLevel, string> = {
  low: 'Low',
  moderate: 'Moderate',
  high: 'High',
  severe: 'Severe',
  no_travel: 'No travel',
}

export const UNKNOWN_HEX = '#5a6472'
export const UNKNOWN_TEXT = '#5f6b78'
export const UNKNOWN_LABEL = 'No data'

export function fmtDistance(mi: number): string {
  const rounded = mi >= 100 ? Math.round(mi) : Math.round(mi * 10) / 10
  return `${rounded} mi`
}

export function fmtDuration(hours: number): string {
  const h = Math.floor(hours)
  const m = Math.round((hours - h) * 60)
  if (h === 0) return `${m} min`
  return `${h}h ${String(m).padStart(2, '0')}m`
}

/** "Thu 3:42 PM" in the driver's local timezone. */
export function fmtLocal(iso: string): string {
  return new Date(iso).toLocaleString([], {
    weekday: 'short',
    hour: 'numeric',
    minute: '2-digit',
  })
}

export function fmtLoad(lb: number): string {
  return `${Math.round(lb).toLocaleString()} lb`
}

function fmtAmount(in_hr: number | undefined, unit: string, threshold = 0.005): string {
  if (in_hr === undefined || in_hr < threshold) return '—'
  return `${Math.round(in_hr * 100) / 100} ${unit}`
}

export function fmtWind(mph: number | undefined): string {
  return mph === undefined ? '—' : `${Math.round(mph)} mph`
}

export function fmtRain(in_hr: number | undefined): string {
  return fmtAmount(in_hr, 'in/h')
}

export function fmtSnow(in_hr: number | undefined): string {
  return fmtAmount(in_hr, 'in/h')
}

export function riskSummaryLine(route: RouteSummary): string {
  const parts = RISK_ORDER.map((level) => {
    const miles = route.risk_miles[level] ?? 0
    return miles > 0 ? `${Math.round(miles)} mi ${RISK_LABEL[level].toLowerCase()}` : null
  }).filter((p): p is string => p !== null)
  if (route.unknown_miles > 0) parts.push(`${Math.round(route.unknown_miles)} mi unknown`)
  return parts.length > 0 ? parts.join(' · ') : `${fmtDistance(route.distance_mi)} clear conditions`
}

export function checkpointWeatherLine(cp: Checkpoint): string {
  if (cp.unknown) return 'No forecast available at this checkpoint’s arrival time.'
  return [
    `${fmtWind(cp.wind_mph)} wind`,
    `${fmtRain(cp.rain_in_hr)} rain`,
    `${fmtSnow(cp.snow_in_hr)} snow`,
  ].join(', ')
}

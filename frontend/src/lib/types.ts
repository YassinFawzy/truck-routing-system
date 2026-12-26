/** Types mirroring the backend contract (docs/SPEC.md §8). */

export type RiskLevel = 'low' | 'moderate' | 'high' | 'severe' | 'no_travel'

export interface Checkpoint {
  mile: number
  lat: number
  lon: number
  eta_utc: string
  wind_mph?: number
  rain_in_hr?: number
  snow_in_hr?: number
  levels?: Record<'wind' | 'rain' | 'snow', RiskLevel>
  level?: RiskLevel
  no_travel?: boolean
  rule?: string | null
  unknown: boolean
}

export interface TripInfo {
  origin: string
  destination: string
  origin_coords: [number, number]
  destination_coords: [number, number]
  departure_utc: string
  load_weight_lb: number
  generated_at_utc: string
}

/** Route fields known right after routing, before weather lands. */
export interface RouteBase {
  id: string
  distance_mi: number
  duration_h: number
  /** [lat, lon] pairs along the road. */
  geometry: [number, number][]
}

/** Stage-1 checkpoint: position + timing only, no weather risk yet. */
export interface RoutedCheckpoint {
  mile: number
  lat: number
  lon: number
  eta_utc: string
}

export interface RoutedRoute extends RouteBase {
  checkpoints: RoutedCheckpoint[]
}

export interface RouteSummary extends RouteBase {
  checkpoints: Checkpoint[]
  risk_miles: Partial<Record<RiskLevel, number>>
  unknown_miles: number
  /** Miles-weighted mean of level ranks; null when NO checkpoint had forecast data. */
  avg_risk: number | null
  blocked: boolean
  unusable: boolean
  recommended: boolean
  warnings: string[]
}

/** POST /api/plan/routes/ — geometry + checkpoints, risk still pending. */
export interface PlanRoutesResult {
  plan_id: string
  trip: TripInfo
  status: 'routed'
  routes: RoutedRoute[]
}

export interface Plan {
  plan_id: string
  trip: TripInfo
  routes: RouteSummary[]
  recommendation: {
    route_id: string
    reasons: string[]
    warnings: string[]
  }
}

/** GET /api/plan/heatmap/ — rank 0–4 per point per hour, −1 = unknown. */
export interface HeatmapData {
  points: { lat: number; lon: number }[]
  hours_utc: string[]
  risk: number[][]
}

export interface PlanInput {
  origin: string
  destination: string
  /** Exact pick coordinates + timezone; the backend skips its geocode when present. */
  origin_coords?: [number, number]
  origin_timezone?: string | null
  destination_coords?: [number, number]
  destination_timezone?: string | null
  /** Naive ISO wall-clock at the origin, e.g. "2026-12-25T08:00". */
  departure_local: string
  load_weight_lb: number
}

export interface FieldErrors {
  [field: string]: string[]
}

/**
 * One plan request held by the app shell; `key` forces a clean remount on
 * re-plan. Two staged promises: routes land first (map + cards render),
 * weather assessment fills risk in afterwards.
 */
export interface PlanRequestState {
  key: number
  params: PlanInput
  phase: 'routing' | 'assessing' | 'done'
  planId: string | null
  routesPromise: Promise<PlanRoutesResult>
  assessPromise: Promise<Plan> | null
}

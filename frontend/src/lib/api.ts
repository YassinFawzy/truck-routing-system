import type { FieldErrors, HeatmapData, Plan, PlanInput, PlanRoutesResult } from './types'

const API_URL = (import.meta.env.VITE_API_URL ?? 'http://localhost:8000').replace(/\/+$/, '')

export type ApiErrorKind = 'validation' | 'service' | 'network' | 'expired' | 'unknown'

/**
 * The only error type that crosses into the UI. Messages are authored here —
 * never raw exception text — so nothing about the backend's structure,
 * hosts, or internals can leak into the interface.
 */
export class ApiError extends Error {
  readonly kind: ApiErrorKind
  /** Per-field validation messages for known plan fields only. */
  readonly fields?: FieldErrors

  constructor(message: string, kind: ApiErrorKind, fields?: FieldErrors) {
    super(message)
    this.name = 'ApiError'
    this.kind = kind
    this.fields = fields
  }
}

/** Fields the plan endpoint validates; anything else never reaches the UI. */
const KNOWN_FIELDS = new Set([
  'origin', 'destination', 'departure_local', 'load_weight_lb', 'body',
  'origin_coords', 'destination_coords', 'origin_timezone', 'destination_timezone',
])

function sanitizeFieldErrors(raw: unknown): FieldErrors | undefined {
  if (typeof raw !== 'object' || raw === null) return undefined
  const entries = Object.entries(raw as Record<string, unknown>)
  if (entries.length === 0) return undefined
  const out: FieldErrors = {}
  for (const [field, messages] of entries) {
    if (!KNOWN_FIELDS.has(field) || !Array.isArray(messages)) return undefined
    const text = messages
      .filter((m): m is string => typeof m === 'string')
      .map((m) => m.trim())
      .filter(Boolean)
    if (text.length === 0) return undefined
    out[field] = text
  }
  return Object.keys(out).length > 0 ? out : undefined
}

async function parseJson(res: Response): Promise<unknown> {
  try {
    return await res.json()
  } catch {
    return null
  }
}

async function request<T>(path: string, init: RequestInit = {}, timeoutMs = 45_000): Promise<T> {
  const timeout = new AbortController()
  const timer = window.setTimeout(() => timeout.abort(), timeoutMs)
  const caller = init.signal
  const signal = caller ? AbortSignal.any([caller, timeout.signal]) : timeout.signal

  try {
    const res = await fetch(`${API_URL}${path}`, {
      ...init,
      signal,
      headers: { Accept: 'application/json', ...(init.body ? { 'Content-Type': 'application/json' } : {}) },
    })

    if (res.status === 400) {
      const body = (await parseJson(res)) as { errors?: unknown } | null
      const fields = sanitizeFieldErrors(body?.errors)
      throw new ApiError(
        fields
          ? 'Check the highlighted fields and try again.'
          : 'Those trip details don’t look right. Review them and try again.',
        'validation',
        fields,
      )
    }
    if (res.status === 502) {
      throw new ApiError(
        'A routing or weather service is unavailable right now. Give it a moment and try again.',
        'service',
      )
    }
    if (res.status === 404) {
      throw new ApiError('This route plan has expired. Plan the trip again to refresh it.', 'expired')
    }
    if (!res.ok) {
      throw new ApiError('Something went wrong while planning this trip. Please try again.', 'unknown')
    }

    const data = await parseJson(res)
    if (data === null) {
      throw new ApiError('The service returned an unreadable response. Please try again.', 'unknown')
    }
    return data as T
  } catch (err) {
    if (err instanceof ApiError) throw err
    if (err instanceof DOMException && err.name === 'AbortError') {
      if (caller?.aborted) throw err
      throw new ApiError('The request timed out. The service may be busy — try again.', 'network')
    }
    throw new ApiError('Can’t reach the routing service. Check your connection and try again.', 'network')
  } finally {
    window.clearTimeout(timer)
  }
}

/**
 * POST /api/plan/routes/ — stage 1: validate, geocode, route, place
 * checkpoints. Resolves in a few seconds with geometry and checkpoint
 * positions; weather risk is still pending.
 */
export function submitPlanRoutes(input: PlanInput, signal?: AbortSignal): Promise<PlanRoutesResult> {
  return request<PlanRoutesResult>('/api/plan/routes/', { method: 'POST', body: JSON.stringify(input), signal }, 60_000)
}

/**
 * POST /api/plan/assess/ — stage 2: bulk weather, risk classification and
 * the recommendation for a stored plan. Retrying only this stage works
 * while the plan is still in the backend store (15 min TTL).
 */
export function assessPlan(
  body: { plan_id: string; load_weight_lb: number },
  signal?: AbortSignal,
): Promise<Plan> {
  return request<Plan>('/api/plan/assess/', { method: 'POST', body: JSON.stringify(body), signal }, 60_000)
}

/** GET /api/plan/heatmap/ — corridor grid for a stored plan. */
export function fetchHeatmap(planId: string, signal?: AbortSignal): Promise<HeatmapData> {
  return request<HeatmapData>(`/api/plan/heatmap/?plan_id=${encodeURIComponent(planId)}`, { signal }, 30_000)
}

/** A heatmap fetch that never rejects — suspense-friendly, with inline outcomes. */
export type HeatmapResult =
  | { ok: true; data: HeatmapData }
  | { ok: false; expired: boolean; message: string }

export async function fetchHeatmapSafe(planId: string): Promise<HeatmapResult> {
  try {
    return { ok: true, data: await fetchHeatmap(planId) }
  } catch (err) {
    const expired = err instanceof ApiError && err.kind === 'expired'
    return {
      ok: false,
      expired,
      message: expired
        ? 'This plan is older than the forecast cache. Plan the trip again to refresh the corridor.'
        : 'The weather heatmap couldn’t load. Route details are unaffected.',
    }
  }
}

/** Map a validation ApiError to the planner's per-field messages. */
/** Backend field keys -> planner form field ids. */
const FIELD_OF: Record<string, string> = {
	origin: 'origin',
	destination: 'destination',
	departure_local: 'departure',
	load_weight_lb: 'load',
}

/** Map a validation ApiError to planner field ids (departure_local -> departure, etc). */
export function fieldErrorsOf(err: unknown): FieldErrors | null {
	if (!(err instanceof ApiError)) return null
	if (err.kind !== 'validation' || !err.fields) return null
	const mapped: FieldErrors = {}
	for (const [key, messages] of Object.entries(err.fields)) {
		const field = FIELD_OF[key]
		if (field) mapped[field] = messages
	}
	return Object.keys(mapped).length > 0 ? mapped : null
}

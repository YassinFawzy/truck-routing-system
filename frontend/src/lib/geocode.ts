/**
 * Place suggestions for the trip form — Open-Meteo geocoding, which is a
 * hosted search over the GeoNames dataset (every US town included).
 *
 * Nothing is preloaded: each query runs server-side over the full dataset
 * as the user types. The frontend calls the geocoder directly — the backend
 * and the frontend deploy to separate hosts, and the geocoder answers with
 * open CORS headers and needs no key.
 *
 * The geocoder's `country` parameter is advisory — verified: it does not
 * filter server-side — so the strict country gate is client-side. A chip in
 * the dropdown picks the country (US by default; Canada and Mexico too), and
 * rows are filtered to that country's populated places (feature codes PPL*
 * minus PPLX neighborhoods), so the dropdown shows towns and cities only.
 *
 * A picked suggestion carries exact coordinates and timezone. Those ride
 * along on the plan request so the backend skips its own geocode call —
 * the route starts exactly where the user picked, not where a popularity
 * ranking guessed.
 */

export interface PlaceSuggestion {
	id: number
	name: string
	admin1: string | null
	admin1_code: string | null
	country: string | null
	country_code: string | null
	feature_code: string | null
	latitude: number
	longitude: number
	timezone: string | null
}

interface RawResult {
	id?: number
	name?: string
	admin1?: string
	admin1_code?: string
	country?: string
	country_code?: string
	feature_code?: string
	latitude?: number
	longitude?: number
	timezone?: string
}

const GEOCODE_URL = (
	import.meta.env.VITE_GEOCODE_URL ?? 'https://geocoding-api.open-meteo.com/v1/search'
).replace(/\/+$/, '')

/** Characters typed before a search fires. */
export const SUGGEST_MIN_CHARS = 1

/** Ask wide, filter narrow: rows outside the chip's country and non-town
    rows are dropped client-side. 50 rows give Canada and Mexico depth. */
const FETCH_COUNT = 50

/** Countries offered as chips in the dropdown. US is the default chip. */
export interface PlaceCountry {
	code: string
	label: string
}

export const PLACE_COUNTRIES: PlaceCountry[] = [
	{ code: 'US', label: 'United States' },
	{ code: 'CA', label: 'Canada' },
	{ code: 'MX', label: 'Mexico' },
]

export const DEFAULT_COUNTRY = 'US'

const cache = new Map<string, PlaceSuggestion[]>()

function isTown(featureCode: string | null | undefined): boolean {
	return Boolean(featureCode && featureCode.startsWith('PPL') && featureCode !== 'PPLX')
}

export async function suggestPlaces(
	query: string,
	countryCode: string,
	signal?: AbortSignal,
): Promise<PlaceSuggestion[]> {
	const q = query.trim()
	if (q.length < SUGGEST_MIN_CHARS) return []

	const cacheKey = `${countryCode}:${q}`
	const hit = cache.get(cacheKey)
	if (hit) return hit

	const url =
		`${GEOCODE_URL}?name=${encodeURIComponent(q)}` +
		`&count=${FETCH_COUNT}&country=${countryCode}&language=en&format=json`

	const res = await fetch(url, { signal, headers: { Accept: 'application/json' } })
	if (!res.ok) throw new Error(`geocoder responded HTTP ${res.status}`)
	const data = (await res.json()) as { results?: RawResult[] } | null

	const results = (data?.results ?? [])
		.filter((r) => r.country_code === countryCode && isTown(r.feature_code))
		.filter((r): r is RawResult & { id: number; name: string; latitude: number; longitude: number } =>
			typeof r.id === 'number' &&
			typeof r.name === 'string' &&
			typeof r.latitude === 'number' &&
			typeof r.longitude === 'number')
		.map((r) => ({
			id: r.id,
			name: r.name,
			admin1: r.admin1 ?? null,
			admin1_code: r.admin1_code ?? null,
			country: r.country ?? null,
			country_code: r.country_code ?? null,
			feature_code: r.feature_code ?? null,
			latitude: r.latitude,
			longitude: r.longitude,
			timezone: r.timezone ?? null,
		}))

	cache.set(cacheKey, results)
	return results
}

/** What the user sees in the field after picking: "Springfield, Illinois". */
export function canonicalPlace(place: PlaceSuggestion): string {
	return [place.name, place.admin1].filter(Boolean).join(', ')
}

/** The label that rides to the backend and shows in the trip header. */
export function displayLabel(place: PlaceSuggestion): string {
	return [place.name, place.admin1, place.country].filter(Boolean).join(', ')
}

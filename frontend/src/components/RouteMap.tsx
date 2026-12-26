import { useEffect, useMemo, useRef, useState } from 'react'
import { Map as MaplibreMap, NavigationControl } from 'maplibre-gl'
import type { GeoJSONSource } from 'maplibre-gl'
import type { FeatureCollection } from 'geojson'
import { libertyStyle } from '../lib/basemap'
import { RISK_HEX, UNKNOWN_HEX } from '../lib/format'
import type { Plan, PlanRoutesResult, RouteSummary, RoutedRoute } from '../lib/types'

interface Props {
	/** Stage-1 result: geometry + endpoints, available immediately. */
	routed: PlanRoutesResult
	/** Stage-2 result: risk overlay; null while the assessment is pending. */
	plan: Plan | null
	selectedId: string
	onSelect: (id: string) => void
}

const METERS_PER_MILE = 1609.344

/** Risk level → color, shared by the route risk segments (map + legend). */
const LEVEL_MATCH = [
	'match',
	['get', 'level'],
	'low', RISK_HEX.low,
	'moderate', RISK_HEX.moderate,
	'high', RISK_HEX.high,
	'severe', RISK_HEX.severe,
	'no_travel', RISK_HEX.no_travel,
	UNKNOWN_HEX,
] as unknown

function toLngLat(geometry: [number, number][]): [number, number][] {
	// Backend geometry is [lat, lon]; MapLibre wants [lng, lat].
	return geometry.map(([lat, lon]) => [lon, lat])
}

function routesSource(
	routes: (RouteSummary | RoutedRoute)[],
	selectedId: string,
): FeatureCollection {
	return {
		type: 'FeatureCollection',
		features: routes.map((route) => {
			const summary = route as RouteSummary
			return {
				type: 'Feature',
				properties: {
					id: route.id,
					recommended: summary.recommended === true,
					blocked: summary.blocked === true,
					// Drives the layer split: the selected route paints in its own
					// layers above the others, so overlapping road stays amber.
					selected: route.id === selectedId,
				},
				geometry: { type: 'LineString', coordinates: toLngLat(route.geometry) },
			}
		}),
	}
}

const EMPTY_COLLECTION: FeatureCollection = { type: 'FeatureCollection', features: [] }

function checkpointsSource(route: RouteSummary): FeatureCollection {
	return {
		type: 'FeatureCollection',
		features: route.checkpoints.map((cp) => ({
			type: 'Feature',
			properties: { level: cp.unknown || !cp.level ? 'unknown' : cp.level, mile: Math.round(cp.mile) },
			geometry: { type: 'Point', coordinates: [cp.lon, cp.lat] },
		})),
	}
}

/**
 * The selected route split at its checkpoint mile marks: one LineString per
 * checkpoint-owned stretch, colored by the level of the checkpoint at its
 * END ("the route before that dot"). Mile 0 owns nothing, so the origin's
 * own level paints no segment — same ownership rule the backend uses to
 * build risk_miles. Unknown checkpoints paint their stretch gray.
 */
function riskSegmentsSource(route: RouteSummary): FeatureCollection {
	const features: FeatureCollection['features'] = []
	const coords = toLngLat(route.geometry)
	if (coords.length < 2 || route.checkpoints.length < 2) {
		return { type: 'FeatureCollection', features }
	}

	// Cumulative meters at each vertex (equirectangular steps are plenty for
	// choosing split vertices).
	const cum: number[] = [0]
	for (let i = 1; i < coords.length; i++) {
		const [, lat1] = coords[i - 1]
		const [lon2, lat2] = coords[i]
		const midLat = ((lat1 + lat2) / 2) * (Math.PI / 180)
		const dx = ((lon2 - coords[i - 1][0]) * 111320) * Math.cos(midLat)
		const dy = (lat2 - lat1) * 111320
		cum.push(cum[i - 1] + Math.hypot(dx, dy))
	}

	// Vertex index for each checkpoint. Anchored by RATIO of the checkpoint's
	// mile mark to the route distance, not absolute meters: the polyline's own
	// haversine length always undershoots OSRM road miles on curvy roads, and
	// an absolute anchor would compress the tail segments (the mile mark can
	// walk past the line's true end). A ratio spreads that drift evenly.
	const totalM = cum[coords.length - 1]
	const distanceMi = route.distance_mi > 0 ? route.distance_mi : totalM / METERS_PER_MILE
	const idxAt: number[] = [0]
	let j = 1
	for (let i = 1; i < route.checkpoints.length - 1; i++) {
		const target = Math.min(route.checkpoints[i].mile / distanceMi, 1) * totalM
		while (j < cum.length && cum[j] < target) j++
		idxAt.push(Math.min(j, coords.length - 1))
	}
	idxAt.push(coords.length - 1)
	// Defensive: keep indices strictly increasing so every slice has length ≥ 2.
	for (let i = 1; i < idxAt.length; i++) {
		if (idxAt[i] <= idxAt[i - 1]) idxAt[i] = Math.min(idxAt[i - 1] + 1, coords.length - 1)
	}

	for (let i = 1; i < route.checkpoints.length; i++) {
		const cp = route.checkpoints[i]
		const segment = coords.slice(idxAt[i - 1], idxAt[i] + 1)
		if (segment.length < 2) continue
		features.push({
			type: 'Feature',
			properties: { level: cp.unknown || !cp.level ? 'unknown' : cp.level, mile: Math.round(cp.mile) },
			geometry: { type: 'LineString', coordinates: segment },
		})
	}
	return { type: 'FeatureCollection', features }
}

function endpointsSource(routed: PlanRoutesResult): FeatureCollection {
	return {
		type: 'FeatureCollection',
		features: [
			{
				type: 'Feature',
				properties: { kind: 'origin' },
				geometry: { type: 'Point', coordinates: [routed.trip.origin_coords[1], routed.trip.origin_coords[0]] },
			},
			{
				type: 'Feature',
				properties: { kind: 'destination' },
				geometry: {
					type: 'Point',
					coordinates: [routed.trip.destination_coords[1], routed.trip.destination_coords[0]],
				},
			},
		],
	}
}

function lineColorExpr(): unknown[] {
	// Tuned for the light OpenFreeMap Liberty basemap. The selected route no
	// longer participates: it paints in the dedicated route-sel layers above,
	// so overlapping road can never cover the amber selection.
	return [
		'case',
		['==', ['get', 'recommended'], true],
		'#c47a15',
		'#67737e',
	]
}

function lineDashExpr(): unknown[] {
	return ['case', ['==', ['get', 'blocked'], true], ['literal', [2, 2]], ['literal', [1, 0]]]
}

export default function RouteMap({ routed, plan, selectedId, onSelect }: Props) {
	const containerRef = useRef<HTMLDivElement>(null)
	const mapRef = useRef<MaplibreMap | null>(null)
	const applyRef = useRef<() => void>(() => {})
	const [styleFailed, setStyleFailed] = useState(false)
	const selectedRoute = useMemo(
		() => plan?.routes.find((r) => r.id === selectedId) ?? null,
		[plan, selectedId],
	)

	// Selection + assessed-risk updates: re-paint route colors, swap the
	// checkpoint/risk-segment sources for the newly selected route. When the
	// assessed plan first arrives, the routes source gains the
	// recommended/blocked properties the paint expressions read. Kept in a
	// ref so the async map creation can paint the latest state once ready.
	useEffect(() => {
		const apply = () => {
			const map = mapRef.current
			if (!map || !map.getLayer('route-line')) return
			// Selection no longer changes paint properties: the `selected`
			// feature property drives the static filters on the split layers.
			const routesData = map.getSource('routes') as GeoJSONSource | undefined
			if (routesData) routesData.setData(routesSource(routed.routes, selectedId))
			const checkpoints = map.getSource('checkpoints') as GeoJSONSource | undefined
			const risk = map.getSource('risk-segments') as GeoJSONSource | undefined
			if (checkpoints) checkpoints.setData(selectedRoute ? checkpointsSource(selectedRoute) : EMPTY_COLLECTION)
			if (risk) risk.setData(selectedRoute ? riskSegmentsSource(selectedRoute) : EMPTY_COLLECTION)
		}
		applyRef.current = apply
		const map = mapRef.current
		if (!map) return
		if (map.isStyleLoaded()) apply()
		else map.once('style.load', apply)
	}, [routed, plan, selectedId, selectedRoute])

	// Map lifecycle: built once per routed plan; risk overlays update via
	// sources when the assessed plan lands. A wheel-over-map zoom is the
	// standard full-width-map trade (page scroll yields to map zoom). The
	// style is fetched/rewritten first (attribution), so creation is async.
	useEffect(() => {
		const container = containerRef.current
		if (!container || mapRef.current) return
		let disposed = false
		let teardown: (() => void) | null = null

		libertyStyle()
			.then((style) => {
				if (disposed || !containerRef.current || mapRef.current) return
				const map = new MaplibreMap({
					container: containerRef.current,
					style,
					attributionControl: { compact: true },
				})
				mapRef.current = map
				map.addControl(new NavigationControl({ visualizePitch: false }), 'top-right')
				map.dragRotate.disable()
				if (import.meta.env.DEV) {
					// Debug handle for paint/source inspection in dev only.
					;(window as unknown as Record<string, unknown>).__cwMap = map
				}

				const observer = new ResizeObserver(() => map.resize())
				observer.observe(containerRef.current)

				let styleReady = false
				map.once('style.load', () => {
					styleReady = true
					map.addSource('routes', { type: 'geojson', data: routesSource(routed.routes, selectedId) })
					// Risk sources start empty; the assessed plan fills them in.
					map.addSource('checkpoints', { type: 'geojson', data: EMPTY_COLLECTION })
					map.addSource('risk-segments', { type: 'geojson', data: EMPTY_COLLECTION })
					map.addSource('endpoints', { type: 'geojson', data: endpointsSource(routed) })

					map.addLayer({
						id: 'route-casing',
						type: 'line',
						source: 'routes',
						// Casing for the unselected routes only — the selected route
						// carries its own casing painted above this whole group.
						filter: ['!=', ['get', 'selected'], true],
						paint: { 'line-color': '#fbfcfd', 'line-width': 7, 'line-opacity': 0.9 },
					})
					map.addLayer({
						id: 'route-line',
						type: 'line',
						source: 'routes',
						filter: ['!=', ['get', 'selected'], true],
						paint: {
							'line-color': lineColorExpr() as never,
							'line-width': 3.5,
							'line-dasharray': lineDashExpr() as never,
						},
					})
					// The selected route paints above the other routes' casing and
					// lines, so shared/overlapping road always shows the amber
					// selection instead of whichever feature drew last.
					map.addLayer({
						id: 'route-sel-casing',
						type: 'line',
						source: 'routes',
						filter: ['==', ['get', 'selected'], true],
						paint: { 'line-color': '#fbfcfd', 'line-width': 8, 'line-opacity': 0.95 },
					})
					map.addLayer({
						id: 'route-sel-line',
						type: 'line',
						source: 'routes',
						filter: ['==', ['get', 'selected'], true],
						paint: {
							'line-color': '#a8690e',
							'line-width': 5,
							'line-dasharray': lineDashExpr() as never,
						},
					})
					map.addLayer({
						id: 'route-risk',
						type: 'line',
						source: 'risk-segments',
						paint: {
							'line-color': LEVEL_MATCH as never,
							// Matches the selected route width so the risk colors fully
							// replace the amber base along each owned stretch.
							'line-width': 5,
						},
					})
					map.addLayer({
						id: 'checkpoint-dots',
						type: 'circle',
						source: 'checkpoints',
						paint: {
							'circle-radius': 5.5,
							// Dots no longer carry risk; the segments behind them do.
							'circle-color': UNKNOWN_HEX,
							'circle-stroke-width': 1.5,
							'circle-stroke-color': '#ffffff',
						},
					})
					map.addLayer({
						id: 'endpoints',
						type: 'circle',
						source: 'endpoints',
						paint: {
							'circle-radius': 5,
							'circle-color': ['match', ['get', 'kind'], 'origin', '#a8690e', '#1a2129'] as never,
							'circle-stroke-width': 2,
							'circle-stroke-color': '#ffffff',
						},
					})

					const coords = routed.routes.flatMap((r) => toLngLat(r.geometry))
					if (coords.length > 1) {
						const first = coords[0]
						let minLng = first[0]
						let maxLng = first[0]
						let minLat = first[1]
						let maxLat = first[1]
						for (const [lng, lat] of coords) {
							minLng = Math.min(minLng, lng)
							maxLng = Math.max(maxLng, lng)
							minLat = Math.min(minLat, lat)
							maxLat = Math.max(maxLat, lat)
						}
						map.fitBounds(
							[
								[minLng, minLat],
								[maxLng, maxLat],
							],
							// Short ease-in instead of a jump-cut; map is interactive now.
							{ padding: 56, duration: 700 },
						)
					}
					// Paint the latest selection/risk (props may have moved while loading).
					applyRef.current()
				})
				map.on('error', () => {
					if (!styleReady) setStyleFailed(true)
				})

				// Hover/click bind to both route layers: the selected route lives
				// in its own layer, so it needs its own bindings too.
				for (const layer of ['route-line', 'route-sel-line']) {
					map.on('click', layer, (event) => {
						const id = event.features?.[0]?.properties?.id
						if (typeof id === 'string') onSelect(id)
					})
					map.on('mouseenter', layer, () => {
						map.getCanvas().style.cursor = 'pointer'
					})
					map.on('mouseleave', layer, () => {
						map.getCanvas().style.cursor = ''
					})
				}

				teardown = () => {
					observer.disconnect()
					map.remove()
				}
			})
			.catch(() => {
				setStyleFailed(true)
			})

		return () => {
			disposed = true
			teardown?.()
			mapRef.current = null
		}
		// The map is built once per routed plan; risk/selection updates run in
		// the effect above.
		// eslint-disable-next-line react-hooks/exhaustive-deps
	}, [routed])

	return (
		<div className="map-frame map-frame--routes">
			<div ref={containerRef} />
			<div className="map-legend">
				<span>
					<span className="swatch" style={{ backgroundColor: '#a8690e' }} />
					Recommended
				</span>
				<span><span className="swatch" style={{ backgroundColor: RISK_HEX.low }} />Low</span>
				<span><span className="swatch" style={{ backgroundColor: RISK_HEX.moderate }} />Moderate</span>
				<span><span className="swatch" style={{ backgroundColor: RISK_HEX.high }} />High</span>
				<span><span className="swatch" style={{ backgroundColor: RISK_HEX.severe }} />Severe</span>
				<span><span className="swatch" style={{ backgroundColor: RISK_HEX.no_travel }} />No travel</span>
				<span><span className="swatch" style={{ backgroundColor: UNKNOWN_HEX }} />No data</span>
			</div>
			{styleFailed && (
				<div className="map-fallback" role="status">
					Map tiles couldn’t load right now. Every route detail is listed alongside.
				</div>
			)}
		</div>
	)
}

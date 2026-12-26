import { useEffect, useMemo, useRef, useState } from 'react'
import { use } from 'react'
import type { CSSProperties } from 'react'
import { Map as MaplibreMap, NavigationControl } from 'maplibre-gl'
import type { GeoJSONSource } from 'maplibre-gl'
import { libertyStyle } from '../lib/basemap'
import {
	RISK_HEX,
	RISK_LABEL,
	RISK_TEXT,
	UNKNOWN_HEX,
	UNKNOWN_LABEL,
	fmtLocal,
} from '../lib/format'
import type { RiskLevel } from '../lib/types'
import type { HeatmapResult } from '../lib/api'
import type { HeatmapData } from '../lib/types'

interface Props {
	/** Created by the committed parent (PlanView) so the identity is stable
	 *  across this component's suspensions; retries swap it from the parent. */
	promise: Promise<HeatmapResult>
	onReplan: () => void
	onRetry: () => void
}

/** Rank 0-4 from the backend -> display level (same order as LEVEL_RANK). */
const RANK_LEVEL: RiskLevel[] = ['low', 'moderate', 'high', 'severe', 'no_travel']

const RANK_MATCH = [
	'match',
	['get', 'rank'],
	0, RISK_HEX.low,
	1, RISK_HEX.moderate,
	2, RISK_HEX.high,
	3, RISK_HEX.severe,
	4, RISK_HEX.no_travel,
	UNKNOWN_HEX,
] as never

/** Rank −1 (unknown) gets weight 0 and is excluded from the dots layer. */
const HEAT_WEIGHT = [
	'case',
	['<', ['get', 'rank'], 0],
	0,
	['interpolate', ['linear'], ['get', 'rank'], 0, 0.25, 1, 0.45, 2, 0.7, 3, 0.9, 4, 1],
] as never

const HEAT_COLOR = [
	'interpolate',
	['linear'],
	['heatmap-density'],
	0, 'rgba(13,16,19,0)',
	0.25, '#2e6e4e',
	0.45, '#c9a53c',
	0.65, '#d96f35',
	0.85, '#c43a30',
	1, '#7e2a38',
] as never

function corridorFeatures(data: HeatmapData, hour: number) {
	return {
		type: 'FeatureCollection' as const,
		features: data.points.map((point, i) => ({
			type: 'Feature' as const,
			properties: { rank: data.risk[i]?.[hour] ?? -1 },
			geometry: { type: 'Point' as const, coordinates: [point.lon, point.lat] },
		})),
	}
}

export default function Heatmap({ promise, onReplan, onRetry }: Props) {
	// The promise never rejects, so `use` suspends here and expired or
	// unavailable outcomes render inline instead of surfacing at the boundary.
	const result = use(promise)

	const [hour, setHour] = useState(0)
	const containerRef = useRef<HTMLDivElement>(null)
	const mapRef = useRef<MaplibreMap | null>(null)
	const [styleFailed, setStyleFailed] = useState(false)

	const data = result.ok ? result.data : null

	// Worst rank anywhere in the corridor at the selected hour — the one-line
	// summary the ~150 scattered dots alone don't give.
	const worst = useMemo(() => {
		if (!data) return null
		let worstRank = -1
		for (const row of data.risk) {
			const rank = row[hour]
			if (rank != null && rank > worstRank) worstRank = rank
		}
		return worstRank >= 0 ? RANK_LEVEL[worstRank] : null
	}, [data, hour])

	// Map lifecycle: built once per corridor dataset (a retry swaps the
	// promise, so `data` changes identity and this effect re-runs). The style
	// is fetched/rewritten first (attribution), so creation is async — same
	// disposed-guarded pattern as RouteMap.
	useEffect(() => {
		const container = containerRef.current
		if (!data || !container || mapRef.current) return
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
				// Glanceable panel: page scroll wins over the map; pan still works.
				map.scrollZoom.disable()

				const observer = new ResizeObserver(() => map.resize())
				observer.observe(containerRef.current)

				map.once('style.load', () => {
					if (disposed) return
					map.addSource('corridor', { type: 'geojson', data: corridorFeatures(data, hour) })
					map.addLayer({
						id: 'corridor-heat',
						type: 'heatmap',
						source: 'corridor',
						paint: {
							'heatmap-weight': HEAT_WEIGHT,
							'heatmap-color': HEAT_COLOR,
							'heatmap-radius': 26,
							'heatmap-intensity': 0.9,
							'heatmap-opacity': 0.8,
						},
					})
					map.addLayer({
						id: 'corridor-dots',
						type: 'circle',
						source: 'corridor',
						filter: ['>=', ['get', 'rank'], 0] as never,
						paint: {
							'circle-radius': 3.5,
							'circle-color': RANK_MATCH,
							'circle-opacity': 0.55,
							'circle-stroke-width': 1,
							'circle-stroke-color': '#ffffff',
						},
					})

					const lngs = data.points.map((p) => p.lon)
					const lats = data.points.map((p) => p.lat)
					if (lngs.length > 0) {
						map.fitBounds(
							[
								[Math.min(...lngs), Math.min(...lats)],
								[Math.max(...lngs), Math.max(...lats)],
							],
							{ padding: 40, duration: 0 },
						)
					}
				})

				teardown = () => {
					observer.disconnect()
					map.remove()
					if (mapRef.current === map) mapRef.current = null
				}
			})
			.catch(() => {
				if (!disposed) setStyleFailed(true)
			})

		return () => {
			disposed = true
			teardown?.()
		}
		// `hour` seeds the initial paint only; slider changes update the source
		// directly. `data` changes identity only when the corridor is refetched.
		// eslint-disable-next-line react-hooks/exhaustive-deps
	}, [data])

	function setLeadTime(next: number) {
		setHour(next)
		const map = mapRef.current
		if (map && data && map.isStyleLoaded()) {
			const source = map.getSource('corridor') as GeoJSONSource | undefined
			source?.setData(corridorFeatures(data, next))
		}
	}

	if (!result.ok) {
		if (result.expired) {
			return (
				<div className="panel panel-error" role="alert">
					<h3>Corridor forecast expired</h3>
					<p>{result.message}</p>
					<button type="button" className="btn btn-ghost" onClick={onReplan}>
						Re-plan trip
					</button>
				</div>
			)
		}
		return (
			<div className="panel panel-error" role="alert">
				<h3>Corridor forecast unavailable</h3>
				<p>{result.message}</p>
				<button type="button" className="btn btn-ghost" onClick={onRetry}>
					Try again
				</button>
			</div>
		)
	}

	const when = data && data.hours_utc[hour] ? new Date(data.hours_utc[hour]) : null

	return (
		<>
			<div className="map-frame map-frame--heat">
				<div ref={containerRef} />
				{styleFailed && (
					<div className="map-fallback" role="status">
						Map tiles couldn’t load right now. The controls below still work.
					</div>
				)}
				<div className="map-legend">
					<span><span className="dot" style={{ backgroundColor: RISK_HEX.low }} />{RISK_LABEL.low}</span>
					<span><span className="dot" style={{ backgroundColor: RISK_HEX.moderate }} />{RISK_LABEL.moderate}</span>
					<span><span className="dot" style={{ backgroundColor: RISK_HEX.high }} />{RISK_LABEL.high}</span>
					<span><span className="dot" style={{ backgroundColor: RISK_HEX.severe }} />{RISK_LABEL.severe}</span>
					<span><span className="dot" style={{ backgroundColor: RISK_HEX.no_travel }} />{RISK_LABEL.no_travel}</span>
					<span><span className="dot" style={{ backgroundColor: UNKNOWN_HEX }} />{UNKNOWN_LABEL}</span>
				</div>
			</div>

			<div className="heat-controls">
				<div className="heat-readout">
					<p className="heat-lead">+{hour} h</p>
					<p className="heat-when">{when ? `${fmtLocal(when.toISOString())} local` : 'now'}</p>
				</div>
				<div className="heat-slider">
					<label className="visually-hidden" htmlFor="heat-hour">
						Forecast lead time
					</label>
					<input
						id="heat-hour"
						className="slider"
						type="range"
						min={0}
						max={47}
						step={1}
						value={hour}
						onChange={(event) => setLeadTime(Number(event.target.value))}
						style={{ '--slider-progress': `${(hour / 47) * 100}%` } as CSSProperties}
						aria-valuetext={
							when ? `+${hour} hours ahead — ${fmtLocal(when.toISOString())}` : `+${hour} hours ahead`
						}
					/>
					<div className="heat-scale" aria-hidden="true">
						<span>now</span>
						<span>+48 h</span>
					</div>
				</div>
				{worst && (
					<p
						className="heat-worst"
						style={
							{
								color: RISK_TEXT[worst],
								backgroundColor: `color-mix(in srgb, ${RISK_HEX[worst]} 13%, transparent)`,
								borderColor: `color-mix(in srgb, ${RISK_HEX[worst]} 45%, transparent)`,
							} as CSSProperties
						}
					>
						<span className="heat-worst-dot" style={{ backgroundColor: RISK_HEX[worst] }} />
						Worst on corridor: {RISK_LABEL[worst]}
					</p>
				)}
			</div>
		</>
	)
}

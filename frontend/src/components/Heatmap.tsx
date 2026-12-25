import { useEffect, useRef, useState } from 'react'
import { use } from 'react'
import type { CSSProperties } from 'react'
import { Map as MaplibreMap } from 'maplibre-gl'
import type { GeoJSONSource } from 'maplibre-gl'
import { RISK_HEX, RISK_LABEL, UNKNOWN_HEX, fmtLocal } from '../lib/format'
import type { HeatmapResult } from '../lib/api'
import type { HeatmapData } from '../lib/types'

interface Props {
	/** Created by the committed parent (PlanView) so the identity is stable
	 *  across this component's suspensions; retries swap it from the parent. */
	promise: Promise<HeatmapResult>
	onReplan: () => void
	onRetry: () => void
}

const BASEMAP = 'https://basemaps.cartocdn.com/gl/dark-matter-gl-style/style.json'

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

	const data = result.ok ? result.data : null

	// Map lifecycle: built once per corridor dataset. Touches only the
	// external map system — no React state is written here.
	useEffect(() => {
		if (!data || !containerRef.current || mapRef.current) return

		const map = new MaplibreMap({
			container: containerRef.current,
			style: BASEMAP,
			attributionControl: { compact: true },
		})
		mapRef.current = map
		map.scrollZoom.disable()

		const observer = new ResizeObserver(() => map.resize())
		observer.observe(containerRef.current)

		map.once('style.load', () => {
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
					'circle-opacity': 0.45,
					'circle-stroke-width': 0.8,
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

		return () => {
			observer.disconnect()
			map.remove()
			mapRef.current = null
		}
		// `hour` seeds the initial paint only; slider changes update the source directly.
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
				<div className="map-legend">
					<span><span className="dot" style={{ backgroundColor: RISK_HEX.low }} />{RISK_LABEL.low}</span>
					<span><span className="dot" style={{ backgroundColor: RISK_HEX.moderate }} />{RISK_LABEL.moderate}</span>
					<span><span className="dot" style={{ backgroundColor: RISK_HEX.high }} />{RISK_LABEL.high}</span>
					<span><span className="dot" style={{ backgroundColor: RISK_HEX.severe }} />{RISK_LABEL.severe}</span>
					<span><span className="dot" style={{ backgroundColor: RISK_HEX.no_travel }} />{RISK_LABEL.no_travel}</span>
				</div>
			</div>

			<div className="heat-controls">
				<div className="heat-readout">
					<p className="heat-lead">+{hour} h</p>
					<p className="heat-when">{when ? `${fmtLocal(when.toISOString())} forecast` : 'forecast'}</p>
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
			</div>
		</>
	)
}

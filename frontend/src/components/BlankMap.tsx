import { useEffect, useRef, useState } from 'react'
import { Map as MaplibreMap, NavigationControl } from 'maplibre-gl'
import { libertyStyle } from '../lib/basemap'

/**
 * Empty state before the first plan: the interactive map of the Americas —
 * the app's operating area — with the same basemap, controls and
 * interactivity as the trip map, but no data layers.
 */
export default function BlankMap() {
	const containerRef = useRef<HTMLDivElement>(null)
	const mapRef = useRef<MaplibreMap | null>(null)
	const [styleFailed, setStyleFailed] = useState(false)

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

				const observer = new ResizeObserver(() => map.resize())
				observer.observe(containerRef.current)

				let styleReady = false
				map.once('style.load', () => {
					styleReady = true
					// The Americas: Alaska/Canada arctic → Tierra del Fuego. No
					// animation on first paint — this frame is the landing view.
					map.fitBounds(
						[
							[-168, -56],
							[-34, 72],
						],
						{ padding: 24, duration: 0 },
					)
				})
				map.on('error', () => {
					if (!styleReady) setStyleFailed(true)
				})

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
	}, [])

	return (
		<div className="map-frame map-frame--blank">
			<div ref={containerRef} />
			<div className="map-caption">Planning coverage — pick an origin and destination to see routes</div>
			{styleFailed && (
				<div className="map-fallback" role="status">
					Map tiles couldn’t load right now. Route planning is unaffected.
				</div>
			)}
		</div>
	)
}

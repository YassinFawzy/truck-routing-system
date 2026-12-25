import type { StyleSpecification, VectorSourceSpecification } from 'maplibre-gl'

/*
 * Basemap: OpenFreeMap "Liberty" style; map data © OpenStreetMap
 * contributors (ODbL), served via OpenFreeMap. The style is fetched and the
 * attribution shrunk to a compact "© OSM" chip (linked credit kept —
 * ODbL-safe for public deploys). The TileJSON is inlined with the rewritten
 * attribution because MapLibre reads the credit from the tile metadata, not
 * from the style. The full provenance lives here in the source so it is
 * not lost: OpenFreeMap © OpenMapTiles, data from OpenStreetMap contributors.
 */
const BASEMAP_URL = 'https://tiles.openfreemap.org/styles/liberty'
const ATTRIBUTION_HTML =
	'© <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener noreferrer">OSM</a>'

let cached: Promise<StyleSpecification> | null = null

async function fetchJson(url: string): Promise<unknown> {
	const res = await fetch(url)
	if (!res.ok) throw new Error(`basemap HTTP ${res.status} for ${url}`)
	return res.json()
}

/** The Liberty style with every tile source's attribution shrunk to "© OSM". */
export function libertyStyle(): Promise<StyleSpecification> {
	cached ??= (async () => {
		const style = (await fetchJson(BASEMAP_URL)) as StyleSpecification
		for (const source of Object.values(style.sources ?? {})) {
			const vector = source as VectorSourceSpecification
			if (vector.type === 'vector' && typeof vector.url === 'string') {
				// Inline the TileJSON so the attribution rewrite actually sticks.
				const tilejson = (await fetchJson(vector.url)) as Record<string, unknown>
				const inlined: VectorSourceSpecification = {
					type: 'vector',
					tiles: tilejson.tiles as string[],
					minzoom: tilejson.minzoom as number,
					maxzoom: tilejson.maxzoom as number,
					bounds: tilejson.bounds as [number, number, number, number],
					attribution: ATTRIBUTION_HTML,
				}
				Object.assign(vector, inlined)
				delete vector.url
			} else if (source && typeof source === 'object' && 'attribution' in source && source.attribution) {
				source.attribution = ATTRIBUTION_HTML
			}
		}
		return style
	})()
	return cached
}

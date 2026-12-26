// Visual verification: selected route must paint ABOVE overlapping routes.
import { chromium } from '@playwright/test'

const ORIGIN = [39.103, -84.505]
const DEST = [38.2527, -85.7585]
const DEPARTURE_UTC = '2026-12-27T20:00:00+00:00'

const commonStart = [
  [39.103, -84.505], [39.06, -84.545], [38.99, -84.6], [38.92, -84.66],
]
const commonEnd = [[38.26, -85.7], [38.2527, -85.7585]]
const route1 = [...commonStart, [38.75, -84.72], [38.55, -84.95], [38.38, -85.25], [38.3, -85.55], ...commonEnd]
const route2 = [...commonStart, [38.8, -84.82], [38.6, -85.05], [38.44, -85.42], [38.32, -85.62], ...commonEnd]
const route3 = [[39.103, -84.505], [39.06, -84.545], [38.95, -84.72], [38.82, -84.95], [38.7, -85.2], [38.55, -85.45], [38.4, -85.6], [38.2527, -85.7585]]

const trip = {
  origin: 'Cincinnati, Ohio',
  destination: 'Louisville, Kentucky',
  origin_coords: ORIGIN,
  destination_coords: DEST,
  departure_utc: DEPARTURE_UTC,
  load_weight_lb: 80000,
  generated_at_utc: '2026-12-26T12:00:00+00:00',
}

function cp(mile, pt, offsetH, extra = {}) {
  return { mile, lat: pt[0], lon: pt[1], eta_utc: DEPARTURE_UTC.replace('20:00', `${String(20 + offsetH).padStart(2, '0')}:00`), unknown: true, ...extra }
}

const routesStage1 = {
  plan_id: 'mockplan1',
  trip,
  status: 'routed',
  routes: [route1, route2, route3].map((geometry, i) => ({
    id: `route-${i + 1}`,
    distance_mi: [101.8, 108.9, 109.4][i],
    duration_h: [2.0, 2.2, 2.3][i],
    geometry,
    checkpoints: i === 0
      ? [cp(0, geometry[0], 0), cp(50, geometry[3], 1), cp(101.8, geometry.at(-1), 2)]
      : i === 1
        ? [cp(0, geometry[0], 0), cp(55, geometry[3], 1), cp(108.9, geometry.at(-1), 2)]
        : [cp(0, geometry[0], 0), cp(54, geometry[3], 1), cp(109.4, geometry.at(-1), 2)],
  })),
}

const lv = (l) => ({ ...routesStage1.routes[0].checkpoints[0], unknown: false, level: l })
const routeSummary = (i, levels, flags = {}) => ({
  id: `route-${i + 1}`,
  distance_mi: routesStage1.routes[i].distance_mi,
  duration_h: routesStage1.routes[i].duration_h,
  geometry: routesStage1.routes[i].geometry,
  checkpoints: routesStage1.routes[i].checkpoints.map((c, j) => ({
    ...c, unknown: false, ...(levels[j] ? { level: levels[j] } : {}),
  })),
  risk_miles: { moderate: 20, high: 30 },
  unknown_miles: 0,
  avg_risk: 0.3,
  blocked: !!flags.blocked,
  unusable: false,
  recommended: !!flags.recommended,
  warnings: [],
})

const planStage2 = {
  plan_id: 'mockplan1',
  trip,
  routes: [
    routeSummary(0, [null, 'low', 'moderate'], { recommended: true }),
    routeSummary(1, [null, 'moderate', 'severe']),
    routeSummary(2, [null, 'high', 'no_travel'], { blocked: true }),
  ],
  recommendation: { route_id: 'route-1', reasons: [], warnings: [] },
  heatmap: { points: [], hours_utc: [], risk: [] },
}

const browser = await chromium.launch()
const page = await browser.newPage({ viewport: { width: 1440, height: 900 } })
const errors = []
page.on('pageerror', (e) => errors.push('PAGEERROR: ' + e.message.slice(0, 150)))
page.on('console', (m) => { if (m.type() === 'error') errors.push('CONSOLE: ' + m.text().slice(0, 150)) })

// Geocoder mock — any query returns one US town.
await page.route(/geocoding-api\.open-meteo\.com\/v1\/search.*/, (r) => r.fulfill({
  json: { results: [{ id: 1, name: 'Cincinnati', latitude: ORIGIN[0], longitude: ORIGIN[1], country: 'United States', admin1: 'Ohio', country_code: 'US', feature_code: 'PPLA', timezone: 'America/New_York' }] },
}))
await page.route(/\/api\/plan\/routes\/$/, (r) => r.fulfill({ json: routesStage1 }))
await page.route(/\/api\/plan\/assess\/$/, (r) => r.fulfill({ json: planStage2 }))

await page.goto('http://localhost:4173', { waitUntil: 'networkidle' })
await page.fill('#origin', 'Cincinnati')
await page.locator('li[id^="origin-opt-"]').first().click()
await page.fill('#destination', 'Louisville')
await page.locator('li[id^="destination-opt-"]').first().click()
await page.fill('#load', '80000')
await page.click('button[type=submit]')

await page.waitForSelector('.route-card', { timeout: 15000 })
await page.waitForTimeout(2500) // fitBounds ease + risk paint

// Select route 2 (mid route, not the recommendation)
await page.locator('.route-card').nth(1).click()
await page.waitForTimeout(1200)
await page.screenshot({ path: '/tmp/overlaps-route2.png', clip: { x: 360, y: 0, width: 1080, height: 900 } })

// Switch to route 1, then back to route 3 — selection repaint must follow
await page.locator('.route-card').nth(0).click()
await page.waitForTimeout(800)
await page.screenshot({ path: '/tmp/overlaps-route1.png', clip: { x: 360, y: 0, width: 1080, height: 900 } })

console.log('errors:', errors.length ? errors : 'none')
await browser.close()

# Weather-aware truck route planner

Plans truck trips around weather. Enter an origin, a destination, a
departure time, and a load weight. The app returns route options with
mile-spaced checkpoints, paints weather risk onto the road segments before each
checkpoint, recommends the safest route, and shows a 48-hour corridor forecast
around it.

Planning runs in **two stages**. Stage 1 finds routes and checkpoints and
returns in a few seconds — the map paints immediately. Stage 2 fetches weather
in bulk, classifies risk, and picks a recommendation. The split keeps first
paint fast and makes stage-scoped retries cheap.

---

## Quick start

**Backend** (Django, port 8000):

```sh
cd backend
python -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python manage.py migrate
.venv/bin/python manage.py runserver
```

**Frontend** (Vite, port 5173):

```sh
cd frontend
npm install
npm run dev
```

The frontend calls `http://localhost:8000` by default. Override with
`VITE_API_URL` in the frontend env. Backend env vars: `DJANGO_ALLOWED_HOSTS`,
`CORS_ALLOWED_ORIGINS` (see `backend/config/settings.py`).

**Checks and tests:**

```sh
# backend
cd backend && .venv/bin/python -m pytest        # ~100 tests, no network needed

# frontend
cd frontend && npm run build && npm run lint    # tsc + oxlint
npm run test:e2e                                # Playwright
```

## Architecture

```
frontend/src                          backend/routing
  App.tsx        staged state machine    views.py        staged endpoints + validation
  Planner.tsx    trip form               schemas.py      pydantic request models
  PlanView.tsx   staged rendering        services/
  RouteMap.tsx   geometry + risk           geocode.py      geocoder, local->UTC
  Checkpoints.tsx  checkpoint table       routing.py      ORS adapter, ladder, cache
  Heatmap.tsx    corridor forecast        checkpoints.py  mile marks (pure math)
  lib/api.ts     fetch layer + errors     weather.py      bulk forecast (Open-Meteo)
  lib/geocode.ts autocomplete client      risk.py         classification
  lib/basemap.ts Liberty style + tiles    recommend.py    scoring + recommendation
                                          heatmap.py      corridor grid
                                          planstore.py    in-memory store, TTL
                                          cache.py        route cache
                                          logctx.py       request logs + timing
```

External services: **OpenRouteService** (`api.heigit.org`) for directions,
**Open-Meteo** for the geocoder and forecasts, **OpenFreeMap's Liberty** style
for the basemap. The map shows a small "© OSM" chip; tile attribution is
rewritten into the tilejson in `frontend/src/lib/basemap.ts`.

## API contract

All endpoints are under `/api/`. JSON in and out. Failures map to `400`
(per-field validation), `404` (plan expired — the store keeps plans for 15
minutes), and `502` (an upstream service is down).

| Endpoint                 | Stage | Purpose                                                                                          |
| ------------------------ | ----- | ------------------------------------------------------------------------------------------------ |
| `POST /api/plan/routes/` | 1     | validate, geocode, route, place checkpoints; returns `plan_id`, geometry, checkpoint positions   |
| `POST /api/plan/assess/` | 2     | `{plan_id, load_weight_lb}` — bulk weather, risk, metrics, recommendation; returns the full plan |
| `GET /api/plan/heatmap/` | 2.5   | corridor grid for an assessed plan (`?plan_id=...`)                                              |
| `POST /api/plan/`        | 1+2   | compatibility orchestrator; kept for old clients, scheduled for removal                          |
| `GET /api/health/`       | —     | liveness probe                                                                                   |

## Data handling notes

- Only a picked autocomplete place can be submitted; its coordinates and
  timezone travel with the request, so the backend geocoder is a fallback only.
- The frontend sends a naive local departure time; the backend converts it to
  true UTC against the origin's timezone.
- Load weight scales the weather thresholds — heavier trucks get stricter risk
  classification.
- The plan store and the route cache are in-memory with a 15-minute TTL. A
  restart clears them; the UI then steers the user to re-plan.

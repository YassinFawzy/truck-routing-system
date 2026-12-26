/**
 * The plan view renders the two pipeline stages:
 *   - Stage 1 (routesPromise) is read with use(): the map, route cards, and
 *     checkpoint skeletons appear as soon as it resolves.
 *   - Stage 2 (assessPromise) is tracked by promise identity in state, never
 *     re-created in render (React 19 suspense hazard). Risk fills in when it
 *     settles; a retry swaps in a fresh promise, which reads as "pending".
 *   - The corridor heatmap fetch starts only after the assess promise settles —
 *     the backend stores the grid metadata at the end of stage 2.
 */
import { Suspense, lazy, useEffect, useRef, useState } from 'react'
import { use } from 'react'
import { motion, useReducedMotion } from 'motion/react'
import type { Variants } from 'motion/react'
import { ApiError, fetchHeatmapSafe } from '../lib/api'
import type { HeatmapResult } from '../lib/api'
import { fmtLocal, fmtLoad } from '../lib/format'
import type { Plan, PlanRequestState, RouteSummary } from '../lib/types'
import { Checkpoints } from './Checkpoints'
import { PanelError } from './ErrorBoundary'
import { RouteCard } from './RouteCard'
import { CkptSkeleton, HeatmapSkeleton, MapSkeleton } from './Skeletons'

const RouteMap = lazy(() => import('./RouteMap'))
const Heatmap = lazy(() => import('./Heatmap'))

interface Props {
	request: PlanRequestState
	onReplan: () => void
	onRetryAssess: (request: PlanRequestState) => void
}

type AssessState =
	| { status: 'pending'; plan: null; error: null }
	| { status: 'done'; plan: Plan; error: null }
	| { status: 'error'; plan: null; error: unknown }

const listVariants = {
	hidden: {},
	show: { transition: { staggerChildren: 0.07 } },
}

const itemVariants: Variants = {
	hidden: { opacity: 0, y: 10 },
	show: { opacity: 1, y: 0, transition: { duration: 0.32, ease: [0.2, 0.7, 0.3, 1] } },
}

export default function PlanView({ request, onReplan, onRetryAssess }: Props) {
	// Stage 1 (routes + checkpoints) — the map and cards render from this.
	const routed = use(request.routesPromise)
	const [selectedId, setSelectedId] = useState(() => routed.routes[0]?.id ?? '')
	const pickedRef = useRef(false)

	// Stage 2 (weather risk). The promise comes from the app shell (a
	// committed parent) and only ever settles via state here — no use(), no
	// suspense retry loops. Risk surfaces progressively: the map and cards
	// are already on screen; the settle state flip fills the risk in. A
	// fresh promise (retry) reads as "pending" during render by identity.
	const assessPromise = request.assessPromise
	const [settled, setSettled] = useState<{
		promise: Promise<Plan>
		state: { status: 'done' | 'error'; plan?: Plan; error?: unknown }
	} | null>(null)
	useEffect(() => {
		if (!assessPromise) return
		let alive = true
		assessPromise.then(
			(plan) => {
				if (alive) setSettled({ promise: assessPromise, state: { status: 'done', plan } })
			},
			(error) => {
				if (alive) setSettled({ promise: assessPromise, state: { status: 'error', error } })
			},
		)
		return () => {
			alive = false
		}
	}, [assessPromise])

	const assess: AssessState =
		!assessPromise
			? { status: 'pending', plan: null, error: null }
			: settled && settled.promise === assessPromise
				? settled.state.status === 'done'
					? { status: 'done', plan: settled.state.plan!, error: null }
					: { status: 'error', plan: null, error: settled.state.error! }
				: { status: 'pending', plan: null, error: null }

	const plan: Plan | null = assess.status === 'done' ? assess.plan : null

	// Corridor forecast (stage 3): the backend can only build the grid once
	// assessment has stored the recommended route's geometry, so the fetch
	// starts HERE — after the assess promise settles — instead of racing
	// stage 1. The promise is created in this already-committed parent and
	// handed to the lazy child, so its use() can never mint a fresh promise
	// mid-suspension; a retry swaps it from the retryHeatmap handler below.
	const [heat, setHeat] = useState<{ planId: string; promise: Promise<HeatmapResult> } | null>(
		null,
	)
	// Ref guard: StrictMode double-runs this effect before the first setHeat
	// lands, and two queued updaters would both see `prev === null` and mint
	// two corridor fetches. The ref makes it strictly one fetch per plan.
	const heatKeyRef = useRef<string | null>(null)
	useEffect(() => {
		const planId = request.planId
		if (!plan || !planId || heatKeyRef.current === planId) return
		heatKeyRef.current = planId
		setHeat({ planId, promise: fetchHeatmapSafe(planId) })
	}, [plan, request.planId])
	const retryHeatmap = () => {
		const planId = request.planId
		if (!planId) return
		heatKeyRef.current = planId
		setHeat({ planId, promise: fetchHeatmapSafe(planId) })
	}

	// Snap the selection to the recommended route once risk lands — unless
	// the user already picked one while the forecast was loading.
	useEffect(() => {
		if (plan && !pickedRef.current) setSelectedId(plan.recommendation.route_id)
	}, [plan])

	const pick = (id: string) => {
		pickedRef.current = true
		setSelectedId(id)
	}

	const selectedSummary: RouteSummary | null =
		plan?.routes.find((r) => r.id === selectedId) ?? null
	const selectedIndex = Math.max(
		routed.routes.findIndex((r) => r.id === selectedId),
		0,
	)
	const checkpointCount = selectedSummary?.checkpoints.length ??
		routed.routes[selectedIndex]?.checkpoints.length ?? 0
	const reduceMotion = useReducedMotion()
	const recIndex = plan ? plan.routes.findIndex((r) => r.id === plan.recommendation.route_id) : -1

	// An expired plan (404 from assess) needs a full replan — the store lost
	// it. Any other assess failure only needs stage 2 again.
	const assessExpired =
		assess.status === 'error' && assess.error instanceof ApiError && assess.error.kind === 'expired'
	const onAssessRetry = () => {
		if (assess.status !== 'error') return
		if (assess.error instanceof ApiError && assess.error.kind === 'expired') onReplan()
		else onRetryAssess(request)
	}

	return (
		<>
			<p className="visually-hidden" role="status">
				{routed.routes.length} routes found.
				{plan
					? recIndex >= 0
						? ` Route ${recIndex + 1} is recommended.`
						: ''
					: ' Assessing weather risk…'}
			</p>

			<div className="plan-grid">
				<section className="panel">
					<div className="panel-head">
						<h3 className="panel-title">Trip map</h3>
						{/* trip summary moved here when the recommendation banner was removed */}
						<span className="panel-note">
							{routed.trip.origin} → {routed.trip.destination} ·{' '}
							{fmtLocal(routed.trip.departure_utc)} · {fmtLoad(routed.trip.load_weight_lb)}
						</span>
					</div>
					<Suspense fallback={<MapSkeleton />}>
						<RouteMap routed={routed} plan={plan} selectedId={selectedId} onSelect={pick} />
					</Suspense>
				</section>

				<motion.section
					className="routes-col"
					role="radiogroup"
					aria-label="Route to focus on the map"
					variants={reduceMotion ? undefined : listVariants}
					initial={reduceMotion ? undefined : 'hidden'}
					animate="show"
				>
					{routed.routes.map((base, index) => (
						<motion.div key={base.id} variants={reduceMotion ? undefined : itemVariants}>
							<RouteCard
								base={base}
								summary={plan?.routes.find((r) => r.id === base.id) ?? null}
								index={index}
								selected={base.id === selectedId}
								onSelect={pick}
							/>
						</motion.div>
					))}
				</motion.section>
			</div>

			{assess.status === 'error' ? (
				<PanelError
					error={assess.error}
					onRetry={onAssessRetry}
					retryLabel={assessExpired ? 'Plan the trip again' : undefined}
				/>
			) : (
				<section className="panel">
					<div className="panel-head">
						<h3 className="panel-title">Checkpoints</h3>
						<span className="panel-note">
							Route {selectedIndex + 1} · {checkpointCount} checkpoints
						</span>
					</div>
					{selectedSummary ? (
						<Checkpoints route={selectedSummary} index={selectedIndex} />
					) : (
						<CkptSkeleton />
					)}
				</section>
			)}

			{heat && (
				<section className="panel">
					<div className="panel-head">
						<h3 className="panel-title">Corridor forecast</h3>
						<span className="panel-note">
							Weather-only risk around the recommended route · 48 h lookahead
						</span>
					</div>
					<Suspense fallback={<HeatmapSkeleton />}>
						<Heatmap promise={heat.promise} onReplan={onReplan} onRetry={retryHeatmap} />
					</Suspense>
				</section>
			)}
		</>
	)
}

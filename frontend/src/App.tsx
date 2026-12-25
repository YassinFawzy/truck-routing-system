import { useCallback, useRef, useState } from 'react'
import { motion, useReducedMotion } from 'motion/react'
import { assessPlan, fieldErrorsOf, submitPlanRoutes } from './lib/api'
import type { FieldErrors, PlanInput, PlanRequestState } from './lib/types'
import { Planner } from './components/Planner'
import Results from './components/Results'

export default function App() {
	const [request, setRequest] = useState<PlanRequestState | null>(null)
	const [serverErrors, setServerErrors] = useState<FieldErrors | null>(null)
	const abortRef = useRef<AbortController | null>(null)
	const reduceMotion = useReducedMotion()

	/**
	 * Stage 2: assess a stored plan (weather risk + recommendation). Runs
	 * after stage 1 resolves, and again on "Try again" after an assess
	 * failure — the plan stays in the backend store for 15 minutes. Both
	 * promises are created here, in a committed parent, never in a
	 * component's own render (React 19 suspense loop-hazard).
	 */
	const startAssess = useCallback((key: number, planId: string, loadWeightLb: number) => {
		const controller = new AbortController()
		abortRef.current = controller
		const assessPromise = assessPlan(
			{ plan_id: planId, load_weight_lb: loadWeightLb },
			controller.signal,
		)
		assessPromise.catch(() => {}) // rejections surface in the risk panels; keep the console clean

		const settle = () => setRequest((r) => (r && r.key === key ? { ...r, phase: 'done' } : r))
		assessPromise.then(settle, (err: unknown) => {
			settle()
			const fields = fieldErrorsOf(err)
			if (fields) setServerErrors(fields)
		})

		setRequest((r) =>
			r && r.key === key ? { ...r, phase: 'assessing', planId, assessPromise } : r,
		)
	}, [])

	const plan = useCallback(
		(params: PlanInput) => {
			abortRef.current?.abort()
			const controller = new AbortController()
			abortRef.current = controller
			const key = Date.now()
			setServerErrors(null)

			// Stage 1: routes + checkpoints. The map and route cards render as
			// soon as this resolves; weather risk fills in after.
			const routesPromise = submitPlanRoutes(params, controller.signal)
			routesPromise.catch(() => {})
			setRequest({ key, params, phase: 'routing', planId: null, routesPromise, assessPromise: null })

			routesPromise.then(
				(routed) => startAssess(key, routed.plan_id, params.load_weight_lb),
				(err: unknown) => {
					setRequest((r) => (r && r.key === key ? { ...r, phase: 'done' } : r))
					const fields = fieldErrorsOf(err)
					if (fields) setServerErrors(fields)
				},
			)
		},
		[startAssess],
	)

	const retryAssess = useCallback(
		(r: PlanRequestState) => {
			if (!r.planId) return
			startAssess(r.key, r.planId, r.params.load_weight_lb)
		},
		[startAssess],
	)

	const planning = request ? request.phase !== 'done' : false
	const entrance = reduceMotion
		? {}
		: { initial: { opacity: 0, y: 12 }, animate: { opacity: 1, y: 0 }, transition: { duration: 0.4 } }

	return (
		<div className="shell">
			<div className="main">
				<motion.aside className="rail" {...entrance}>
					<Planner planning={planning} serverErrors={serverErrors} onPlan={plan} />
				</motion.aside>
				<main className="results" id="results">
					<Results
						request={request}
						onReplan={() => request && plan(request.params)}
						onRetryAssess={retryAssess}
					/>
				</main>
			</div>
		</div>
	)
}

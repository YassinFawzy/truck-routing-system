/**
 * Switch for the results column:
 *   - no request -> blank Americas map, the empty state (lazy-loaded)
 *   - a request  -> PlanView inside an ErrorBoundary keyed by request.key,
 *     so each new plan starts with a clean error slate.
 */
import { Suspense, lazy } from 'react'
import type { PlanRequestState } from '../lib/types'
import PlanView from './PlanView'
import { ErrorBoundary } from './ErrorBoundary'
import { MapSkeleton, PlanSkeleton } from './Skeletons'

const BlankMap = lazy(() => import('./BlankMap'))

interface Props {
	request: PlanRequestState | null
	onReplan: () => void
	onRetryAssess: (request: PlanRequestState) => void
}

export default function Results({ request, onReplan, onRetryAssess }: Props) {
	if (!request) {
		// Empty state: interactive map of the Americas, the operating area.
		return (
			<section className="panel">
				<Suspense fallback={<MapSkeleton />}>
					<BlankMap />
				</Suspense>
			</section>
		)
	}

	return (
		// Keyed by request: a new plan remounts the boundary, clearing stale errors.
		<ErrorBoundary key={request.key} onRetry={onReplan}>
			<Suspense fallback={<PlanSkeleton />}>
				<PlanView request={request} onReplan={onReplan} onRetryAssess={onRetryAssess} />
			</Suspense>
		</ErrorBoundary>
	)
}

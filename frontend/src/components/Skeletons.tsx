/**
 * Shape-holding skeleton fallbacks. Containers carry aria-busy + inert +
 * aria-hidden so assistive tech skips the placeholders; a live region in
 * PlanView announces the outcome once content lands.
 */
export function PlanSkeleton() {
	return (
		<div className="results-skeleton" aria-busy="true" inert aria-hidden="true" style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
			<div className="plan-grid">
				<div className="sk sk-map" />
				<div className="routes-col">
					<RouteCardSkeleton />
					<RouteCardSkeleton />
					<RouteCardSkeleton />
				</div>
			</div>
		</div>
	)
}

function RouteCardSkeleton() {
	return (
		<div className="sk-card">
			<div className="sk sk-line w40" />
			<div className="sk sk-line w85" />
			<div className="sk sk-bar" />
			<div className="sk sk-line w60" />
		</div>
	)
}

export function MapSkeleton() {
	return (
		<div className="sk sk-map" aria-busy="true" inert aria-hidden="true" style={{ borderRadius: 'var(--radius-panel)' }} />
	)
}

/** Placeholder rows where the selected route's checkpoint table appears. */
export function CkptSkeleton() {
	return (
		<div className="ckpt-body" aria-busy="true" inert aria-hidden="true">
			<div className="sk sk-line w85" />
			<div className="sk sk-line w60" />
			<div className="sk sk-line w85" />
			<div className="sk sk-line w40" />
		</div>
	)
}

export function HeatmapSkeleton() {
	return (
		<div className="sk sk-heat" aria-busy="true" inert aria-hidden="true" style={{ borderRadius: 'var(--radius-panel)' }} />
	)
}

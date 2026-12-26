import { Warning } from '@phosphor-icons/react'
import { fmtDistance, fmtDuration, riskSummaryLine } from '../lib/format'
import type { RouteSummary, RoutedRoute } from '../lib/types'
import { RiskBar } from './RiskBar'

interface Props {
	/** Geometry + timing, known right after routing. */
	base: RoutedRoute
	/** Weather risk, null until the assess stage resolves. */
	summary: RouteSummary | null
	index: number
	selected: boolean
	onSelect: (id: string) => void
}

export function RouteCard({ base, summary, index, selected, onSelect }: Props) {
	const radioId = `route-radio-${base.id}`

	return (
		<article className="route-card">
			{/*
				Selection is a native radio group: 3 mutually exclusive routes,
				arrow-key navigation and label-click selection for free.
			*/}
			<input
				type="radio"
				name="route-view"
				id={radioId}
				className="route-radio visually-hidden"
				value={base.id}
				checked={selected}
				onChange={() => onSelect(base.id)}
			/>
			<label htmlFor={radioId} style={{ display: 'block', cursor: 'pointer' }}>
				<div className="route-head">
					<span className="route-name">Route {index + 1}</span>
					{summary?.recommended && <span className="route-chip chip--accent">Recommended</span>}
					{summary?.blocked && <span className="route-chip chip--blocked">No travel</span>}
					{summary?.unusable && !summary.blocked && (
						<span className="route-chip chip--warn">Sparse forecast</span>
					)}
				</div>

				<div className="route-stats">
					<span className="stat">
						<b>{fmtDistance(base.distance_mi)}</b>
					</span>
					<span className="stat">
						<b>{fmtDuration(base.duration_h)}</b> drive
					</span>
					<span className="stat">
						avg risk <b>{summary?.avg_risk != null ? summary.avg_risk.toFixed(1) : '–'}</b>/4
					</span>
				</div>

				<div className="route-body">
					{summary ? (
						<>
							<RiskBar route={summary} />
							<p className="risk-summary">{riskSummaryLine(summary)}</p>

							{summary.warnings.length > 0 && (
								<div className="route-warnings">
									{summary.warnings.map((warning) => (
										<p key={warning} className="route-warning">
											<Warning size={13} aria-hidden="true" />
											{warning}
										</p>
									))}
								</div>
							)}
						</>
					) : (
						<div className="risk-pending" aria-hidden="true">
							<div className="sk sk-bar" />
							<div className="sk sk-line w60" />
						</div>
					)}
				</div>
			</label>
		</article>
	)
}

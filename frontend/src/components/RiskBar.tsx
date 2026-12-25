import { RISK_HEX, RISK_LABEL, RISK_ORDER, UNKNOWN_HEX, fmtDistance } from '../lib/format'
import type { RouteSummary } from '../lib/types'

/** Stacked worst-first bar of owned risk miles. Data colors only. */
export function RiskBar({ route }: { route: RouteSummary }) {
	const total = route.distance_mi > 0 ? route.distance_mi : 1
	const segments = RISK_ORDER.map((level) => ({ level, miles: route.risk_miles[level] ?? 0 })).filter(
		(s) => s.miles > 0,
	)
	const hasUnknown = route.unknown_miles > 0

	const label = [
		...segments.map((s) => `${Math.round(s.miles)} mi at ${RISK_LABEL[s.level].toLowerCase()} risk`),
		...(hasUnknown ? [`${Math.round(route.unknown_miles)} mi with no forecast`] : []),
	].join(', ')

	return (
		<div
			className="riskbar"
			role="img"
			aria-label={`Weather risk across ${fmtDistance(route.distance_mi)}: ${label}.`}
		>
			{segments.map((s) => (
				<span
					key={s.level}
					className="riskbar-seg"
					style={{ width: `${(s.miles / total) * 100}%`, backgroundColor: RISK_HEX[s.level] }}
				/>
			))}
			{hasUnknown && (
				<span
					className="riskbar-seg"
					style={{ width: `${(route.unknown_miles / total) * 100}%`, backgroundColor: UNKNOWN_HEX }}
				/>
			)}
		</div>
	)
}

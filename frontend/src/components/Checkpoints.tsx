import {
	RISK_HEX,
	RISK_LABEL,
	RISK_TEXT,
	UNKNOWN_HEX,
	UNKNOWN_LABEL,
	UNKNOWN_TEXT,
	fmtLocal,
	fmtRain,
	fmtSnow,
	fmtWind,
} from '../lib/format'
import type { Checkpoint, RouteSummary } from '../lib/types'

function LevelChip({ cp }: { cp: Checkpoint }) {
	if (cp.unknown || !cp.level) {
		return (
			<span className="level-chip" style={{ color: UNKNOWN_TEXT }}>
				<span className="dot" style={{ backgroundColor: UNKNOWN_HEX }} aria-hidden="true" />
				{UNKNOWN_LABEL}
			</span>
		)
	}
	return (
		<span className="level-chip" style={{ color: RISK_TEXT[cp.level] }}>
			<span className="dot" style={{ backgroundColor: RISK_HEX[cp.level] }} aria-hidden="true" />
			{RISK_LABEL[cp.level]}
		</span>
	)
}

interface Props {
	/** The selected route, with weather assessed. */
	route: RouteSummary
	/** Zero-based position in the plan; used for the a11y caption. */
	index: number
}

/**
 * Checkpoint weather table for the selected route — one shared panel that
 * swaps its rows when the route selection changes (replaces the old
 * per-card expandable box).
 */
export function Checkpoints({ route, index }: Props) {
	return (
		<div className="ckpt-body">
			<table className="ckpt">
				<caption className="visually-hidden">
					Weather checkpoints for route {index + 1}, local time
				</caption>
				<thead>
					<tr>
						<th scope="col">Mile</th>
						<th scope="col">ETA</th>
						<th scope="col">Wind</th>
						<th scope="col">Rain</th>
						<th scope="col">Snow</th>
						<th scope="col">Risk</th>
					</tr>
				</thead>
				<tbody>
					{route.checkpoints.map((cp, i) => (
						<tr key={`${cp.mile}-${i}`}>
							<td>{Math.round(cp.mile)}</td>
							<td>{fmtLocal(cp.eta_utc)}</td>
							<td>{fmtWind(cp.wind_mph)}</td>
							<td>{fmtRain(cp.rain_in_hr)}</td>
							<td>{fmtSnow(cp.snow_in_hr)}</td>
							<td>
								<LevelChip cp={cp} />
							</td>
						</tr>
					))}
				</tbody>
			</table>
		</div>
	)
}

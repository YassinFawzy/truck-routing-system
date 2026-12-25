import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { MapPin, MapPinLine, Scales } from '@phosphor-icons/react'
import { displayLabel } from '../lib/geocode'
import type { PlaceSuggestion } from '../lib/geocode'
import type { FieldErrors, PlanInput } from '../lib/types'
import { DeparturePicker } from './DeparturePicker'
import { PlaceInput } from './PlaceInput'

interface Props {
	planning: boolean
	serverErrors: FieldErrors | null
	onPlan: (params: PlanInput) => void
}

/** Server field keys whose focusable element id differs from the key. */
const FIELD_TARGETS: Record<string, string> = {
	departure_local: 'departure-time',
	load_weight_lb: 'load',
}

export function Planner({ planning, serverErrors, onPlan }: Props) {
	const [clientErrors, setClientErrors] = useState<FieldErrors | null>(null)
	const originPickRef = useRef<PlaceSuggestion | null>(null)
	const destPickRef = useRef<PlaceSuggestion | null>(null)

	// Move focus to the first field the service flagged, so its error is announced.
	// serverErrors keys are this form's field ids (mapped at the api layer).
	useEffect(() => {
		if (!serverErrors) return
		const first = Object.keys(serverErrors)[0]
		if (first) document.getElementById(FIELD_TARGETS[first] ?? first)?.focus()
	}, [serverErrors])

	function clearClientError(field: string) {
		setClientErrors((prev) => {
			if (!prev || !(field in prev)) return prev
			const next = { ...prev }
			delete next[field]
			return Object.keys(next).length > 0 ? next : null
		})
	}

	function handleSubmit(event: FormEvent<HTMLFormElement>) {
		event.preventDefault()
		const data = new FormData(event.currentTarget)

		// Only a picked place can be submitted — its exact coordinates and
		// timezone ride along, so the backend never has to guess.
		const originPick = originPickRef.current
		const destPick = destPickRef.current
		if (!originPick || !destPick) {
			const problems: FieldErrors = {}
			if (!originPick) problems.origin = ['Choose a place from the list — type a town and pick a match.']
			if (!destPick) problems.destination = ['Choose a place from the list — type a town and pick a match.']
			setClientErrors(problems)
			const first = Object.keys(problems)[0]
			document.getElementById(first)?.focus()
			return
		}

		setClientErrors(null)
		onPlan({
			origin: displayLabel(originPick),
			destination: displayLabel(destPick),
			origin_coords: [originPick.latitude, originPick.longitude],
			origin_timezone: originPick.timezone,
			destination_coords: [destPick.latitude, destPick.longitude],
			destination_timezone: destPick.timezone,
			departure_local: String(data.get('departure') ?? ''),
			load_weight_lb: Number(data.get('load')),
		})
	}

	// Client problems are the freshest verdict; server errors apply otherwise.
	const errors = clientErrors ?? serverErrors

	const errorFor = (field: string): string | undefined =>
		errors?.[field]?.join(' ') ?? undefined

	const describedBy = (id: string, field: string): string | undefined => {
		const hasError = Boolean(errorFor(field))
		return hasError ? `${id}-hint ${id}-error` : `${id}-hint`
	}

	return (
		<>
			<h2 className="planner-title">Plan a trip</h2>
			<p className="planner-lede">
				Three routes, weather risk at every checkpoint, and one recommended plan.
			</p>

			<form className="planner-form" onSubmit={handleSubmit} aria-busy={planning || undefined}>
				<div className="field">
					<label htmlFor="origin">Origin</label>
					<PlaceInput
						id="origin"
						name="origin"
						placeholder="Town or city"
						icon={<MapPin size={16} />}
						describedBy={describedBy('origin', 'origin') ?? ''}
						invalid={Boolean(errorFor('origin'))}
						onPick={(place) => {
							originPickRef.current = place
							if (place) clearClientError('origin')
						}}
					/>
					<p className="hint" id="origin-hint">Where the trip starts — local to the departure time.</p>
					<p className="error-msg" id="origin-error" data-shown={errorFor('origin') ? 'true' : undefined}>
						{errorFor('origin')}
					</p>
				</div>

				<div className="field">
					<label htmlFor="destination">Destination</label>
					<PlaceInput
						id="destination"
						name="destination"
						placeholder="Town or city"
						icon={<MapPinLine size={16} />}
						describedBy={describedBy('destination', 'destination') ?? ''}
						invalid={Boolean(errorFor('destination'))}
						onPick={(place) => {
							destPickRef.current = place
							if (place) clearClientError('destination')
						}}
					/>
					<p className="hint" id="destination-hint">Must differ from the origin.</p>
					<p className="error-msg" id="destination-error" data-shown={errorFor('destination') ? 'true' : undefined}>
						{errorFor('destination')}
					</p>
				</div>

				<div className="field">
					<label htmlFor="departure">Departure</label>
					<DeparturePicker
						id="departure"
						name="departure"
						describedBy={describedBy('departure', 'departure_local') ?? ''}
						invalid={Boolean(errorFor('departure_local'))}
					/>
					<p className="hint" id="departure-hint">Local time at the origin. Forecasts reach about 16 days ahead.</p>
					<p className="error-msg" id="departure-error" data-shown={errorFor('departure_local') ? 'true' : undefined}>
						{errorFor('departure_local')}
					</p>
				</div>

				<div className="field">
					<label htmlFor="load">Load weight (lb)</label>
					<div className="ico-wrap">
						<Scales size={16} className="lead-ico" aria-hidden="true" />
						<input
							id="load"
							name="load"
							className="input input--ico"
							type="number"
							required
							min={1}
							step="any"
							inputMode="numeric"
							placeholder="e.g. 32000"
							aria-describedby={describedBy('load', 'load_weight_lb')}
							aria-invalid={errorFor('load_weight_lb') ? true : undefined}
						/>
					</div>
					<p className="hint" id="load-hint">
						Vehicle plus cargo, in pounds. Wind rules tighten above 30,000 lb and 40,000 lb.
					</p>
					<p className="error-msg" id="load-error" data-shown={errorFor('load_weight_lb') ? 'true' : undefined}>
						{errorFor('load_weight_lb')}
					</p>
				</div>

				<div className="planner-submit">
					<button type="submit" className="btn btn-primary" disabled={planning}>
						{planning ? 'Planning route…' : 'Plan route'}
					</button>
				</div>
			</form>
		</>
	)
}

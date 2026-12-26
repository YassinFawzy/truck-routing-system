import { useEffect, useRef, useState } from 'react'
import { DayPicker } from 'react-day-picker'
import { CalendarBlank, CaretDown } from '@phosphor-icons/react'

interface Props {
	id: string
	name: string
	describedBy: string
	invalid: boolean
}

function pad(n: number): string {
	return String(n).padStart(2, '0')
}

/** Local calendar-day key: "2026-12-25". */
function dateKey(d: Date): string {
	return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
}

function startOfToday(): Date {
	const d = new Date()
	d.setHours(0, 0, 0, 0)
	return d
}

/** Now + 30 minutes, seconds zeroed, minutes rounded up to the 5. */
function currentClock(): string {
	const d = new Date()
	return `${pad(d.getHours())}:${pad(d.getMinutes())}`
}

/** Tomorrow at local midnight — the default departure date. */
function tomorrow(): Date {
	const d = startOfToday()
	d.setDate(d.getDate() + 1)
	return d
}

/** Last selectable departure day: met.no's forecast covers ~9.5 days, so
    day +9 is the cutoff (hours past it degrade to unknown checkpoints). */
function horizonEnd(): Date {
	const d = startOfToday()
	d.setDate(d.getDate() + 9)
	return d
}

/** First day of d's month — v10 compares the displayed month's first day
    against start/endMonth bounds, so the bounds must be month starts. */
function monthStart(d: Date): Date {
	return new Date(d.getFullYear(), d.getMonth(), 1)
}

const dateFmt = new Intl.DateTimeFormat('en-US', {
	weekday: 'short',
	month: 'short',
	day: 'numeric',
})

/* react-day-picker v10 UI keys, mapped to the design system. */
const dayPickerClasses = {
	root: 'dpd-root',
	months: 'dpd-months',
	month: 'dpd-month',
	month_caption: 'dpd-caption',
	caption_label: 'dpd-caption-label',
	nav: 'dpd-nav',
	button_previous: 'dpd-nav-btn',
	button_next: 'dpd-nav-btn',
	chevron: 'dpd-chevron',
	month_grid: 'dpd-grid',
	weekdays: 'dpd-weekdays',
	weekday: 'dpd-weekday',
	weeks: 'dpd-weeks',
	week: 'dpd-week',
	day: 'dpd-day',
	day_button: 'dpd-day-btn',
}

/**
 * Departure field: a styled calendar popover for the date plus a compact
 * time field. Emits the exact same naive local string the old native
 * `datetime-local` input produced — "2026-12-25T08:00" — so the backend
 * contract is untouched.
 */
export function DeparturePicker({ id, name, describedBy, invalid }: Props) {
	const [date, setDate] = useState<Date>(() => tomorrow())
	const [time, setTime] = useState('15:00')
	const [minClock] = useState(currentClock)
	const [open, setOpen] = useState(false)

	const rootRef = useRef<HTMLDivElement | null>(null)
	const buttonRef = useRef<HTMLButtonElement | null>(null)
	const calId = `${id}-calendar`

	// Close on click-away and Escape, returning focus to the field.
	useEffect(() => {
		if (!open) return
		const onDown = (e: PointerEvent) => {
			if (rootRef.current && !rootRef.current.contains(e.target as Node)) setOpen(false)
		}
		const onKey = (e: globalThis.KeyboardEvent) => {
			if (e.key === 'Escape') {
				setOpen(false)
				buttonRef.current?.focus()
			}
		}
		document.addEventListener('pointerdown', onDown)
		document.addEventListener('keydown', onKey)
		return () => {
			document.removeEventListener('pointerdown', onDown)
			document.removeEventListener('keydown', onKey)
		}
	}, [open])

	const isToday = dateKey(date) === dateKey(startOfToday())
	const combined = `${dateKey(date)}T${time}`

	return (
		<div className="dp" ref={rootRef}>
			{/* The two visible controls never carry names; this hidden input
			    is the single form field the FormData reads. */}
			<input type="hidden" name={name} value={combined} />

			<div className="dp-row">
				<button
					id={id}
					ref={buttonRef}
					type="button"
					className="input dp-date"
					onClick={() => setOpen((v) => !v)}
					aria-haspopup="dialog"
					aria-expanded={open}
					aria-controls={open ? calId : undefined}
					aria-describedby={describedBy}
					aria-invalid={invalid || undefined}
				>
					<CalendarBlank size={16} className="dp-date-icon" aria-hidden="true" />
					<span>{dateFmt.format(date)}</span>
					<CaretDown size={13} weight="bold" className="dp-caret" aria-hidden="true" />
				</button>
				<input
					id={`${id}-time`}
					className="input dp-time"
					type="time"
					/* No `step`: `min` anchors the step grid at the current minute, so a
					   5-minute step rejects most typed times. The default step (60 s)
					   accepts every whole minute while `min` still blocks past times. */
					min={isToday ? minClock : undefined}
					value={time}
					onChange={(e) => setTime(e.target.value)}
					required
					aria-label="Departure time, local to the origin"
					aria-describedby={describedBy}
					aria-invalid={invalid || undefined}
				/>
			</div>

			{open && (
				<div
					className="dp-pop"
					id={calId}
					role="dialog"
					aria-label="Choose the departure date"
				>
					<DayPicker
						mode="single"
						autoFocus
						weekStartsOn={1}
						showOutsideDays
						selected={date}
						defaultMonth={date}
						startMonth={monthStart(startOfToday())}
						endMonth={monthStart(horizonEnd())}
						disabled={[{ before: startOfToday() }, { after: horizonEnd() }]}
						/* v10 emits modifier classes as rdp-*; map them to the
						   dpd--* names the stylesheet actually targets. */
						modifiersClassNames={{
							selected: 'dpd--selected',
							today: 'dpd--today',
							disabled: 'dpd--disabled',
							outside: 'dpd--outside',
						}}
						onSelect={(d) => {
							if (d) setDate(d)
							setOpen(false)
							buttonRef.current?.focus()
						}}
						classNames={dayPickerClasses}
					/>
				</div>
			)}
		</div>
	)
}

import { useEffect, useRef, useState } from 'react'
import type { KeyboardEvent as ReactKeyboardEvent, ReactNode } from 'react'
import { Compass, CircleNotch, WarningCircle } from '@phosphor-icons/react'
import {
	canonicalPlace,
	suggestPlaces,
	DEFAULT_COUNTRY,
	PLACE_COUNTRIES,
	SUGGEST_MIN_CHARS,
} from '../lib/geocode'
import type { PlaceSuggestion } from '../lib/geocode'

/** Rows shown in the dropdown. */
const DISPLAY_LIMIT = 8

interface Props {
	id: string
	name: string
	placeholder: string
	describedBy: string
	invalid: boolean
	/** Lead icon rendered inside the field, left of the text. */
	icon?: ReactNode
	onPick: (place: PlaceSuggestion | null) => void
}

type Status = 'idle' | 'loading' | 'empty' | 'error'

/**
 * Typeahead place field (ARIA 1.2 combobox). The user types loosely, the
 * dropdown lists towns, and picking one hands the exact place — with
 * coordinates and timezone — back to the form. Free-form text is not
 * submitted: the form requires a pick, so the payload is never a guess.
 */
export function PlaceInput({ id, name, placeholder, describedBy, invalid, icon, onPick }: Props) {
	const [text, setText] = useState('')
	const [options, setOptions] = useState<PlaceSuggestion[]>([])
	const [open, setOpen] = useState(false)
	const [status, setStatus] = useState<Status>('idle')
	const [activeIndex, setActiveIndex] = useState(-1)
	const [country, setCountry] = useState(DEFAULT_COUNTRY)

	const abortRef = useRef<AbortController | null>(null)
	const rootRef = useRef<HTMLDivElement | null>(null)
	const inputRef = useRef<HTMLInputElement | null>(null)
	const lastPickRef = useRef<string | null>(null)
	const listId = `${id}-listbox`

	const runSearch = (raw: string) => {
		const q = raw.trim()
		abortRef.current?.abort()
		if (q.length < SUGGEST_MIN_CHARS) {
			setOptions([])
			setStatus('idle')
			setOpen(false)
			return
		}
		const controller = new AbortController()
		abortRef.current = controller
		setStatus('loading')
		setOpen(true)
		suggestPlaces(q, country, controller.signal)
			.then((results) => {
				if (controller.signal.aborted) return
				setOptions(results)
				setStatus(results.length > 0 ? 'idle' : 'empty')
				setActiveIndex(results.length > 0 ? 0 : -1)
			})
			.catch((err: unknown) => {
				if (controller.signal.aborted || (err as Error).name === 'AbortError') return
				setOptions([])
				setStatus('error')
				setActiveIndex(-1)
			})
	}

	// Debounced search while typing or after a country-chip change; re-typed
	// queries replay from cache. (A too-short query closes the popup at the
	// onChange site instead.)
	useEffect(() => {
		if (text.trim().length < SUGGEST_MIN_CHARS) return
		// A pick also changes `text` — but the dropdown must stay closed then.
		if (lastPickRef.current !== null && text === lastPickRef.current) return
		const timer = window.setTimeout(() => runSearch(text), 250)
		return () => window.clearTimeout(timer)
	}, [text, country]) // eslint-disable-line react-hooks/exhaustive-deps

	// Close on click-away; Escape handled globally while open.
	useEffect(() => {
		if (!open) return
		const onDown = (e: PointerEvent) => {
			if (rootRef.current && !rootRef.current.contains(e.target as Node)) setOpen(false)
		}
		const onKey = (e: globalThis.KeyboardEvent) => {
			if (e.key === 'Escape') setOpen(false)
		}
		document.addEventListener('pointerdown', onDown)
		document.addEventListener('keydown', onKey)
		return () => {
			document.removeEventListener('pointerdown', onDown)
			document.removeEventListener('keydown', onKey)
		}
	}, [open])

	// Keep the active option in view.
	useEffect(() => {
		if (!open || activeIndex < 0) return
		document.getElementById(`${id}-opt-${activeIndex}`)?.scrollIntoView({ block: 'nearest' })
	}, [activeIndex, open, id])

	const visible = options.slice(0, DISPLAY_LIMIT)

	function pick(place: PlaceSuggestion) {
		abortRef.current?.abort()
		const label = canonicalPlace(place)
		lastPickRef.current = label
		setText(label)
		onPick(place)
		setOptions([])
		setOpen(false)
		setStatus('idle')
		setActiveIndex(-1)
		// Move the caret to the end so the next keystroke edits naturally.
		requestAnimationFrame(() => {
			const input = inputRef.current
			if (input) input.setSelectionRange(label.length, label.length)
		})
	}

	function onKeyDown(e: ReactKeyboardEvent<HTMLInputElement>) {
		if (e.key === 'ArrowDown') {
			e.preventDefault()
			if (!open) {
				if (options.length > 0) setOpen(true)
				else runSearch(text)
				return
			}
			setActiveIndex((i) => Math.min(i + 1, visible.length - 1))
		} else if (e.key === 'ArrowUp') {
			e.preventDefault()
			setActiveIndex((i) => Math.max(i - 1, 0))
		} else if (e.key === 'Home' && open) {
			e.preventDefault()
			setActiveIndex(0)
		} else if (e.key === 'End' && open) {
			e.preventDefault()
			setActiveIndex(Math.max(visible.length - 1, 0))
		} else if (e.key === 'Enter' && open && activeIndex >= 0 && visible[activeIndex]) {
			e.preventDefault()
			pick(visible[activeIndex])
		} else if (e.key === 'Tab' && open) {
			setOpen(false)
		}
	}

	function onChange(next: string) {
		lastPickRef.current = null // user typed past the pick — search resumes
		setText(next)
		onPick(null) // typed past the pick — the form needs a fresh choice
		if (next.trim().length < SUGGEST_MIN_CHARS) setOpen(false)
	}

	const activedescendant = open && activeIndex >= 0 ? `${id}-opt-${activeIndex}` : undefined
	const showNote = open && visible.length === 0 && (status === 'loading' || status === 'empty' || status === 'error')

	return (
		<div className="combo" ref={rootRef}>
			{icon && (
				<span className="lead-ico" aria-hidden="true">
					{icon}
				</span>
			)}
			<input
				id={id}
				name={name}
				ref={inputRef}
				className="input input--ico"
				type="text"
				required
				minLength={SUGGEST_MIN_CHARS}
				maxLength={200}
				placeholder={placeholder}
				value={text}
				onChange={(e) => onChange(e.target.value)}
				onFocus={() => {
					if (options.length > 0) setOpen(true)
				}}
				onClick={() => {
					// Reopen affordance: the field may be focused but closed after
					// Escape, since the old chevron toggle is gone.
					if (!open && options.length > 0) setOpen(true)
				}}
				onKeyDown={onKeyDown}
				role="combobox"
				aria-expanded={open}
				aria-controls={open ? listId : undefined}
				aria-autocomplete="list"
				aria-activedescendant={activedescendant}
				aria-describedby={describedBy}
				aria-invalid={invalid || undefined}
				autoComplete="off"
				autoCorrect="off"
				autoCapitalize="none"
				spellCheck={false}
				enterKeyHint="search"
			/>

			{open && (
				<div className="combo-pop">
					<div className="combo-chips" role="group" aria-label="Search country">
						{PLACE_COUNTRIES.map((c) => (
							<button
								key={c.code}
								type="button"
								className="combo-chip"
								aria-pressed={c.code === country}
								onClick={() => setCountry(c.code)}
							>
								{c.label}
							</button>
						))}
					</div>

					{visible.length > 0 && (
						<ul role="listbox" id={listId} aria-label="Places">
							{visible.map((o, i) => (
								<li
									key={o.id}
									role="option"
									id={`${id}-opt-${i}`}
									className="combo-opt"
									aria-selected={i === activeIndex}
									onMouseDown={(e) => e.preventDefault()}
									onClick={() => pick(o)}
								>
									<b>{o.name}</b>
									<span>{o.admin1 ?? 'United States'}</span>
								</li>
							))}
						</ul>
					)}

					{showNote && (
						<p className="combo-note" role="status">
							{status === 'loading' && (
								<>
									<CircleNotch size={14} className="combo-spin" /> Searching places…
								</>
							)}
							{status === 'empty' && (
								<>
									<Compass size={14} /> No towns matched “{text.trim()}”. Try another
									spelling.
								</>
							)}
							{status === 'error' && (
								<>
									<WarningCircle size={14} /> Search is unavailable right now — check
									your connection and try again.
								</>
							)}
						</p>
					)}
				</div>
			)}
		</div>
	)
}

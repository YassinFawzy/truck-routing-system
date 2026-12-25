import { Component, type ReactNode } from 'react'
import { ApiError } from '../lib/api'

interface Props {
	children: ReactNode
	/** Retry from the source: re-plan the trip (data promises can't be reused). */
	onRetry?: () => void
}

interface State {
	error: unknown
}

/**
 * Panel-level boundary. Shows authored, safe messages only — raw exception
 * text never reaches the interface.
 */
export class ErrorBoundary extends Component<Props, State> {
	override state: State = { error: undefined }

	static getDerivedStateFromError(error: unknown): State {
		return { error }
	}

	override componentDidCatch(error: unknown, info: unknown) {
		// Diagnostic detail stays in the console, not in the UI.
		console.error('[route-planner] panel error', error, info)
	}

	override render() {
		const { error } = this.state
		if (error === undefined) return this.props.children
		return <PanelError error={error} onRetry={this.props.onRetry ? () => this.props.onRetry?.() : undefined} />
	}
}

interface PanelErrorProps {
	error: unknown
	/** Present only when a retry is meaningful (e.g. a fresh plan request). */
	onRetry?: () => void
	/** Overrides the default button label (e.g. "Plan the trip again"). */
	retryLabel?: string
}

/** Authored error panel shared by the boundary and staged-flow failures. */
export function PanelError({ error, onRetry, retryLabel }: PanelErrorProps) {
	const message =
		error instanceof ApiError
			? error.message
			: 'This panel couldn’t load. The rest of the page is still available.'

	return (
		<div className="panel panel-error" role="alert">
			<h3>Something went wrong here</h3>
			<p>{message}</p>
			{onRetry && (
				<button type="button" className="btn btn-ghost" onClick={onRetry}>
					{retryLabel ?? 'Try again'}
				</button>
			)}
		</div>
	)
}

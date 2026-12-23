import { useEffect, useState } from 'react'
import './App.css'

const API_URL = import.meta.env.VITE_API_URL ?? 'http://localhost:8000'

type BackendStatus = 'checking' | 'ok' | 'down'

function App() {
  const [backend, setBackend] = useState<BackendStatus>('checking')

  useEffect(() => {
    fetch(`${API_URL}/api/health/`)
      .then((res) => setBackend(res.ok ? 'ok' : 'down'))
      .catch(() => setBackend('down'))
  }, [])

  return (
    <main className="app">
      <header className="header">
        <h1>Truck Routing System</h1>
        <p className="subtitle">
          Weather-aware route planning for truck drivers
        </p>
      </header>

      <section className="panel">
        <div className="status-row">
          <span className="label">Backend</span>
          <span className={`badge badge--${backend}`}>
            {backend === 'checking' ? 'Checking…' : backend === 'ok' ? 'Connected' : 'Offline'}
          </span>
        </div>
        <p className="hint">
          API: <code>{API_URL}</code>
        </p>
        <p className="hint">
          Trip planner, route map, and weather heatmap arrive in the next build
          phases.
        </p>
      </section>
    </main>
  )
}

export default App

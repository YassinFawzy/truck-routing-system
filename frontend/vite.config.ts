import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// https://vite.dev/config/
export default defineConfig({
	plugins: [react()],
	// maplibre-gl ships its rendering worker with its own URL wiring; Vite's
	// dep optimizer breaks that in dev ("Worker failed to load"), so keep it
	// un-optimized. Production builds are unaffected.
	optimizeDeps: { exclude: ['maplibre-gl'] },
})

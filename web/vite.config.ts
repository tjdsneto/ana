import react from "@vitejs/plugin-react"
import { defineConfig } from "vite"

// In dev the Vite server proxies the API and the WebSocket to the ana server.
export default defineConfig({
	plugins: [react()],
	server: {
		proxy: {
			"/api": "http://localhost:8796",
			"/ws": { target: "ws://localhost:8796", ws: true },
		},
	},
})

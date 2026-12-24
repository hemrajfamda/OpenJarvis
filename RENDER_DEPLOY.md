# Deploy JARVIS // OS v5.0 Live on Render

This deploys your interactive **JARVIS // OS v5.0** web app to a live **free HTTPS URL** on Render (with zero build wait and no required API key during deployment).

## Steps (Takes ~1 Minute)

1. **Merge `feat/jarvis-os-v5-ui` into `main`** on GitHub (or select `feat/jarvis-os-v5-ui` when connecting in Render):
   - https://github.com/hemrajfamda/OpenJarvis/pull/new/feat/jarvis-os-v5-ui
2. **Open Render Blueprint Deploy Link:**
   - https://dashboard.render.com/blueprint/new?repo=https://github.com/hemrajfamda/OpenJarvis
3. **Click `Apply` / `Deploy Blueprint`:**
   - Render creates the free static site **`jarvis-os-web`** serving `jarvis-web/index.html`.
   - Within ~15–30 seconds you get your live HTTPS link:
     `https://jarvis-os-web.onrender.com` (or the unique `.onrender.com` URL shown in your Render dashboard).
4. **Add Your Gemini API Key (Optional for Full AI Chat):**
   - Open your live Render link.
   - Click **`API KEYS`** in the left sidebar.
   - Paste your Gemini API key and click **`Save & Activate Gemini`**.
   - The key stays safely in your browser's `localStorage` — never uploaded to GitHub.
5. **Talk or Type Commands:**
   - Type commands like `/status`, `/schedule`, `/uploaded`, `/failed`, or any message.
   - Click the **Mic** icon to speak in Hindi/English (works over HTTPS in Chrome/Edge/Android).

> The original upstream Docker FastAPI server blueprint is saved at `deploy/docker/render.server.yaml` for when you want to add a dedicated Python backend service later.

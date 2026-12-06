# errordownloads

Paste a link from YouTube, Instagram, TikTok, X, Vimeo, Reddit, Facebook and 1000+ other sites and download it
in the quality, frame rate, codec and format you choose.

Only download videos you own or have permission to save.

Runs on Render (free web service) using the Dockerfile in this folder.

## Owner settings (Render -> Environment)

- `NTFY_TOPIC`: secret ntfy channel name. Subscribe to it in the free ntfy phone app to get an alert for each new visitor (IP, country, language, referring site, device) and each lookup or download.
- `NTFY_ALL=1`: also alert for bots (link previews, uptime checkers).
- `GEMINI_API_KEY`: turns on the AI chat.
- `ADMIN_KEY`: private visitor list at `/admin?key=...`.
- `GMAIL_USER`, `GMAIL_APP_PASSWORD`, `NOTIFY_TO`: visitor e-mail digest every 30 minutes.

After changing a setting, redeploy so the server picks it up (Manual Deploy, or any new commit).

# errordownloads

Paste a link from YouTube, Instagram, TikTok, X, Vimeo, Reddit, Facebook and 1000+ other sites and download it
in the quality, frame rate, codec and format you choose.

Only download videos you own or have permission to save.

## Features

- Pick the quality, frame rate, codec and file type (MP4, MKV, WebM, MP3, M4A, Opus, or the original sound as the site has it, with no re-encoding).
- Sound language: when a video has several audio tracks (for example dubbed versions), choose which one to keep.
- Captions: pick up to 5 languages at once, and keep them inside the video, as separate .srt files, or both. AI captions for videos that have none.
- Link check: while you paste, the page says which site the link is from and whether it is a single video, a playlist or a profile page, before anything is looked up.
- Choose videos: for playlists, channels and posts with several videos, tick only the ones you want and download them in a queue.
- Photo posts: for Bluesky, X, Flickr and Reddit posts that have photos and no video, save the photos one by one or as a ZIP.
- Remembered settings: your last quality, format and caption choices are kept in this browser (nothing is sent or stored on the server). One click resets them.
- Clear error messages: when a download can't work (private, age-limited, region-locked, removed, not a video page, site busy...), the page says why in plain words and what to try next.
- Fake-file check: warns when a finished file looks like it has no real video or sound.
- Stop button: stops a download (or a video in the batch queue) at once and frees your place on the server, so you can pick other options. Waiting batch videos can be taken out of the line.
- "Tell me when it's ready": an optional browser notification when a download is ready or fails (permission is only asked when you press the button), the progress in the tab title, and a short buzz on phones.
- Plain explanations: the ⓘ buttons explain codecs (H.264, H.265, VP9, AV1), HDR and file types, and a line under the Download button warns when your choice may not play on older phones, TVs or iPhones.
- Copied link: when you come back to the page with a video link copied, it offers to use it in one tap (only in browsers where you already allowed clipboard access; it never asks).
- Keeps sites working: yt-dlp is updated daily, and sooner when several downloads in an hour fail because a site changed. A new version that doesn't start is replaced by the previous one. `/health` shows the version (`YTDLP_CHANNEL=nightly` uses yt-dlp's nightly builds).
- Long videos are streamed straight to you; files are deleted from the server after one hour.

Runs on Render (free web service) using the Dockerfile in this folder.

## Phone server (Android, Termux)

`phone/setup.sh` installs it and `phone/run.sh` runs it behind a free Cloudflare tunnel. run.sh updates itself: every 10 minutes it checks GitHub for new code and, once nothing is downloading (`/health` shows `active=0`), takes it and restarts only the server (about 5 seconds; the link stays the same). A change to run.sh itself restarts the whole script. `UPDATE_EVERY=seconds` in `~/.errordownloads.env` changes the interval (`0` turns it off).

## Owner settings (Render -> Environment)

- `NTFY_TOPIC`: secret ntfy channel name. Subscribe to it in the free ntfy phone app to get an alert for each new visitor (IP, country, language, referring site, device) and each lookup or download.
- `NTFY_ALL=1`: also alert for bots (link previews, uptime checkers).
- `CLOUDFLARE_ACCOUNT_ID` and `CLOUDFLARE_AI_TOKEN` (free), `ANTHROPIC_API_KEY` (Claude, paid) or `GEMINI_API_KEY`: turns on the AI chat.
- `ADMIN_KEY`: private visitor list at `/admin?key=...`.
- `GMAIL_USER`, `GMAIL_APP_PASSWORD`, `NOTIFY_TO`: visitor e-mail digest every 30 minutes.

After changing a setting, redeploy so the server picks it up (Manual Deploy, or any new commit).

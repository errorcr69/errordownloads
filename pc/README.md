# ErrorDownloads backup server on a Windows PC

While this PC runs the backup, the website (https://errordownloads.uhackederror.workers.dev) uses the PC
by itself whenever the phone server is off (it is off now, so the PC runs the website). If the phone ever
returns, the website goes back to it. You do not need to change anything on the website.

## Set it up (once): one command

Open **PowerShell** (Start menu, type `PowerShell`, press Enter), copy in this one line and press Enter:

```powershell
irm https://raw.githubusercontent.com/errorcr69/errordownloads/main/pc/setup.ps1 -OutFile "$env:TEMP\ed-setup.ps1"; powershell -NoProfile -ExecutionPolicy Bypass -File "$env:TEMP\ed-setup.ps1" -Auto
```

It takes 5-15 minutes and asks no questions. It installs what is missing, turns on autostart (the backup
then starts hidden every time you sign in to Windows), starts the backup and tells you when the website is online.

- Windows can ask "Do you want to allow this app to make changes?" while programs install. Click **Yes**.
  If nothing moves for a minute, look for a flashing shield icon in the taskbar and click it.
- No GitHub token is needed: it uses the GitHub sign-in that Git already has on this PC. If there is none, a
  sign-in window opens once. Choose "Sign in with your browser" and sign in as the owner of errordownloads.
- Good to know about that sign-in: it is the normal Git sign-in, and it can change all your GitHub projects,
  not only errordownloads. The backup uses it only to save its link. If you prefer a key that can touch
  errordownloads only, use the separate steps below and type a fine-grained token instead.
- If it ends with a red or yellow message, do what the message says; running the command again is safe.

### The same in separate steps (if you prefer)

1. Install everything. This form asks its questions (keep a saved token, alert channel name from your ntfy app;
   press Enter to skip). If the GitHub sign-in cannot be used it asks for a token made **just for this PC**:
   on github.com go to Settings > Developer settings > Fine-grained tokens > Generate new token. Repository
   access: "Only select repositories" > errordownloads. Permissions: "Contents" = "Read and write", nothing else.
   A typed old "classic" token (starting with `ghp_`) is refused.

   ```powershell
   irm https://raw.githubusercontent.com/errorcr69/errordownloads/main/pc/setup.ps1 -OutFile "$env:TEMP\ed-setup.ps1"; powershell -NoProfile -ExecutionPolicy Bypass -File "$env:TEMP\ed-setup.ps1"
   ```

2. Start the backup server (leave the window open):

   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File "$env:USERPROFILE\errordownloads\pc\run.ps1"
   ```

3. Optional: start it by itself every time you sign in to Windows (hidden, no window):

   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File "$env:USERPROFILE\errordownloads\pc\install-autostart.ps1"
   ```

## Stop it

- If its window is open: click the window and press **Ctrl+C**.
- Otherwise (or if autostart is on):

  ```powershell
  powershell -NoProfile -ExecutionPolicy Bypass -File "$env:USERPROFILE\errordownloads\pc\stop.ps1"
  ```

- To turn autostart off for good: run `pc\uninstall-autostart.ps1` the same way.

## Good to know

- The PC must stay on and connected to the internet. While the backup runs it stops Windows from
  going to sleep by itself (the screen can still turn off). On a laptop, keep it plugged in and the lid open.
- Updates arrive by themselves: at each start, and every 10 minutes while nobody is using the website (the website
  then restarts, a few seconds). Only a change of `pc\run.ps1` itself waits for the next start.
- To repeat the setup, run the command again. It is safe to run any number of times.
- Messages are saved in `errordownloads-pc.log` in your user folder.
- The GitHub sign-in stays where Git keeps it (Windows Credential Manager); the backup only reads it while it
  runs and never writes it to a file. If you typed a token instead, it is kept in `.errordownloads.env` in your
  user folder, readable only by your Windows account. Never share that file or post it anywhere.
- To remove the GitHub sign-in from this PC later: open "Credential Manager" from the Start menu > Windows
  Credentials, and remove `git:https://github.com`.
- Extra safety (recommended): the phone and the PC download the newest code from `main` at every start, so stop
  any token from changing `main` directly. On github.com open errordownloads > Settings > Rules > Rulesets >
  New branch ruleset: name it `protect main`, Enforcement "Active", no bypass list, Target "Include default
  branch", tick "Require a pull request before merging" (0 approvals) and "Block force pushes", then Create.
  The backup only writes to the `tunnel` branch, so it keeps working. Code changes then go in through pull requests.

## Automatic subtitles (optional)

The Convert box can write subtitles by listening to the video, on this PC, without an account. It needs the free
faster-whisper program (about 300 MB on the disk) and its `tiny` speech model (75 MB), both in `errordownloads-models`
in your user folder:

    python -m pip install --only-binary :all: --target %USERPROFILE%\errordownloads-models\fw faster-whisper

Put `config.json`, `tokenizer.json`, `vocabulary.txt` and `model.bin` from
https://huggingface.co/Systran/faster-whisper-tiny in `errordownloads-models\fw-tiny`, then start the server again.
Without them the choice is simply not shown. With a `GROQ_API_KEY` set, Groq is used instead (faster, more exact).

The server already listens while a file is still uploading, one upload at a time and only when 700 MB of memory is free
(`EARLY_MEMORY` changes that number); otherwise it listens after the upload. When a video is ready, the page says how many
of the words were heard clearly and which places to look at. That comes from the speech model's own score for every word:
it finds doubtful places, it doesn't prove that the rest is right.
Speech that got no words at all is listened to a second time; if it still gets none, the page names that place too.

Keys go in `.errordownloads.env` in your user folder, one `NAME=value` per line. The AI chat turns on
with `CLOUDFLARE_ACCOUNT_ID` and `CLOUDFLARE_AI_TOKEN` (free), `ANTHROPIC_API_KEY` (Claude, paid) or `GEMINI_API_KEY`.
Save the file and the website takes the key by itself.

# ErrorDownloads backup server on a Windows PC

The old phone is still the main server. This PC is the **backup**: while it runs, the website
(https://errordownloads.uhackederror.workers.dev) switches to the PC by itself whenever the phone is off,
and back to the phone when it returns. You do not need to change anything on the website.

## Set it up (once)

Open **PowerShell** (Start menu, type `PowerShell`, press Enter) and copy in these commands one at a time.

Before you start, make a **new GitHub token just for this PC** (do not reuse the phone's): on github.com go to
Settings > Developer settings > Fine-grained tokens > Generate new token. Repository access: "Only select
repositories" > errordownloads. Permissions: "Contents" = "Read and write", nothing else. Old "classic" tokens
(starting with `ghp_`) are refused because they can change all your projects.

1. Install everything (5-15 minutes; it asks for your GitHub token once, and nothing shows while you type it.
   It can also ask for the alert channel name from your ntfy app (starts with `ev-`) so the PC can warn you too;
   press Enter to skip):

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
- Updates arrive by themselves: each start downloads the newest code.
- To repeat the setup or change the token, run step 1 again. It is safe to run any number of times.
- Messages are saved in `errordownloads-pc.log` in your user folder.
- Your GitHub token is kept in `.errordownloads.env` in your user folder, readable only by your Windows account.
  Never share that file or post it anywhere.
- Extra safety (recommended): the phone and the PC download the newest code from `main` at every start, so stop
  any token from changing `main` directly. On github.com open errordownloads > Settings > Rules > Rulesets >
  New branch ruleset: name it `protect main`, Enforcement "Active", no bypass list, Target "Include default
  branch", tick "Require a pull request before merging" (0 approvals) and "Block force pushes", then Create.
  The backup only writes to the `tunnel` branch, so it keeps working. Code changes then go in through pull requests.

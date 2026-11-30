# Run, change and test Market Desk on this Windows PC

All commands are for **PowerShell**, starting in the project folder:

```powershell
cd C:\Users\Admin\Desktop\derivatives-analyzer\derivatives-analyzer\FinalMarketDesk
```

> **Do not use a virtual environment (`.venv`) on this PC.** Windows Smart App Control blocks
> newly downloaded compiled files inside it (for example the Nubra SDK's `msgspec`), and the app
> then fails with "An Application Control policy has blocked this file". Use your main Python
> (`C:\Python314\python.exe`), which already has every package. If a `(.venv)` prompt is showing,
> type `deactivate` first.

## 1. One-time setup

```powershell
python -m pip install -r requirements.txt     # Python packages (use "python -m pip", plain "pip" is blocked)
cd web; npm ci; cd ..                          # web interface packages
```

Your settings live in `.env` in this folder: real `PHONE_NO`, `MPIN` and `NUBRA_TOTP_SECRET`, with
`USE_MOCK=0`. It is never pushed to GitHub. If it is missing, the run script copies it from the
parent folder.

## 2. Run the app

| What you want | Command | Open |
|---|---|---|
| Normal (live Nubra + Binance) | `.\scripts\run-local.ps1` | http://127.0.0.1:8000 |
| Also on your phone (same Wi-Fi) | `.\scripts\run-local.ps1 -Mobile` | the "On phone" address it prints |
| Synthetic data, no Nubra login | `.\scripts\run-local.ps1 -Mock` | http://127.0.0.1:8000 |
| Force a web rebuild first | `.\scripts\run-local.ps1 -Build` | |
| Use another port | `.\scripts\run-local.ps1 -Port 8001` | http://127.0.0.1:8001 |

The switches can be combined, for example `.\scripts\run-local.ps1 -Mock -Mobile`.

If PowerShell says *"running scripts is disabled on this system"*, run this once in that window:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
```

**Stop the app:** press **Ctrl + C**.

What the script does:

1. It checks the Python packages and installs them if any are missing.
2. It checks `.env`.
3. It rebuilds the web interface if anything in `web/src` changed.
4. It starts the server with in-memory storage. ClickHouse isn't installed on this PC, so nothing
   is saved between runs.

Nubra data appears about a minute after start, once the login finishes. Outside market hours you
see the last-close prices, refreshed every 5 minutes.

## 3. The change-and-test loop

| You changed | What to do |
|---|---|
| Python code (`app/...`) | Ctrl + C, then run the script again |
| `config/recorder.toml` or `.env` | Ctrl + C, then run the script again |
| Web interface (`web/src/...`) | Ctrl + C, then run the script again (it rebuilds automatically), then refresh the browser. Or use instant reload, below |

**Instant reload for UI work.** The page updates as you save, with no rebuild or restart. Use two
PowerShell windows:

```powershell
# window 1 - the backend
.\scripts\run-local.ps1 -Mock          # or without -Mock for live data

# window 2 - the web dev server
cd web
npm run dev
```

Open **http://localhost:5173** (not 8000). Every time you save a file in `web/src`, the page
updates by itself. Backend changes still need a restart of window 1.

## 4. Run the tests

```powershell
python -m pytest -q                 # backend (about 1-2 minutes)
cd web; npm test; cd ..             # frontend
cd web; npx tsc -b; cd ..           # type check of the web code
```

Run all three before pushing.

## 5. Save your work to GitHub

```powershell
git status                          # what changed
git add -A
git commit -m "Describe what you changed"
git push                            # goes to github.com/devpatel2312/FinalMarketDesk (main)
```

`.env`, `data/`, `web/node_modules` and `web/dist` are ignored by git, so your credentials are never
pushed.

## 6. Update the live server (Google Cloud)

After pushing, ship the same code to the server. The first-time setup is in the README, under
"Deploy to a server".

```powershell
.\scripts\deploy.ps1 -Server deploy@<server-ip> -Key C:\keys\gcp
```

The server keeps its own `.env`. Only the code is replaced.

## 7. If something goes wrong

| Message | Fix |
|---|---|
| `An Application Control policy has blocked this file` | You're inside `.venv`: `deactivate`, then use the commands above. If it names a file in `web\node_modules`, tell your assistant which file |
| `No module named 'uvicorn'` (or another package) | `python -m pip install -r requirements.txt` |
| `Configuration error: PHONE_NO ...` / `MPIN ...` | `.env` has placeholders or a typo: phone must be 10 digits, MPIN 4 digits |
| Page loads but India data stays empty | Wait a minute for the login. Check the window for `Nubra login ok`. If you see `Read timed out` or `503`, Nubra's servers are slow or down; the app keeps retrying |
| `address already in use` / port 8000 busy | Another copy is running: close it, or use `-Port 8001` |
| Phone can't open the page | Use `-Mobile`, make sure the phone is on the same Wi-Fi (not mobile data), and use `http://` (not https) |
| Web build errors after editing `web/src` | Read the first error (file and line); `cd web; npx tsc -b` shows type errors on their own |

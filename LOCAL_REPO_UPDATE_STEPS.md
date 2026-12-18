# LOCAL REPO UPDATE STEPS — Local AI moved to the Browser

> Hinglish quick note: ye commit tumhare local git repo me `git pull`
> karke sync hoga. Neeche har step order me likha hai — bas top se
> bottom follow karo. Kuch bhi delete/rename karne ki zaroorat NAHI
> hai; sirf `.env` files me 2 chhoti changes + restart karna hai.

This release changes WHERE the AI inference runs:

    Before:  backend machine → Ollama (model had to be reachable from the backend)
    Now:     user's browser → Ollama on the user's own computer
             (backend parks AI prompts; the open frontend tab runs
              them on the local model and posts answers back)

Repo changes in this release (for reference):

- NEW  backend/app/services/ai_broker.py     — AI bridge broker
- NEW  frontend/src/lib/localAI.ts           — Ollama client in the browser
- NEW  frontend/src/hooks/useAIBridge.ts     — run-time AI relay
- NEW  frontend/src/hooks/useLocalAIStatus.ts — header chip probe
- EDIT backend: main.py, routers/user_data.py, schemas.py,
       services/runner.py, services/resume_parser.py,
       automation/job_details/eligibility_checker.py,
       automation/application/ai_mapper.py, automation/application/applyer.py,
       core/config.py, .env.example
- EDIT frontend: App.tsx, api.ts, types.ts, components/MyDataPanel.tsx, .env.example
- EDIT docker-compose.yml, README.md
- DELETE backend/app/runner.py, backend/app/resume_parser.py  (old dead duplicates)

---

## Step 0 — Save your local work (only if you have uncommitted changes)

```bash
cd /path/to/intern_assist
git status
```

If `git status` shows modified files, keep them safe first:

```bash
git stash push -m "my local changes before local-AI-move"
```

(They come back later with `git stash pop` — Step 6.)

## Step 1 — Fetch and pull this release

```bash
git remote -v                 # should point to github.com/dawarkhan-ai/intern_assist
git fetch origin
git pull origin main
```

If you get merge conflicts: you had local edits on the same files.
Easiest path:

```bash
git stash list                # confirm your changes are stashed
git reset --hard origin/main  # WARNING: discards local commits (not the stash)
```

If you had committed local work instead of stashing, prefer merging:

```bash
git pull origin main          # resolve conflicts, then git commit
```

## Step 2 — Update frontend/.env

Open `frontend/.env` (create it from the example if missing) and add
the two new variables:

```env
VITE_OLLAMA_URL=http://localhost:11434
VITE_OLLAMA_MODEL=phi4-mini:3.8b-q4_K_M
```

`VITE_API_URL` stays as it is.

Reference file: `frontend/.env.example`.

## Step 3 — Update backend/.env

Open `backend/.env`:

1. `OLLAMA_HOST` — you can now REMOVE it or leave it empty
   (`OLLAMA_HOST=`). The browser talks to Ollama directly; this is
   only the backend-side fallback setting.
2. Optional new setting (default is already 90, add only if you want
   a different value):

   ```env
   AI_BRIDGE_TIMEOUT_SECONDS=90
   ```

3. Keep `DATABASE_URL` and `JWT_SECRET_KEY` unchanged.

## Step 4 — Ollama side (on the machine where you use the app)

```cmd
ollama pull phi4-mini:3.8b-q4_K_M
```

Verify: `http://localhost:11434` must say "Ollama is running".

- The old requirements ("Expose Ollama to the network", Windows
  firewall rule, WSL2 gateway IP in `OLLAMA_HOST`) are NO LONGER
  needed for the normal local setup. You can leave them on — they
  only affect the optional backend fallback.
- ONLY if you host the frontend on a remote site (not localhost):
  set CORS on the Ollama machine and restart Ollama completely:

  ```cmd
  setx OLLAMA_ORIGINS "*"
  ```

## Step 5 — Restart everything

```bash
# backend (from the repo root)
docker compose down
docker compose up --build -d
docker compose logs -f backend        # Ctrl+C to stop watching
```

```powershell
# frontend (separate terminal)
cd path\to\intern_assist\frontend
npm.cmd install
npm.cmd run dev
```

## Step 6 — Restore your stashed changes (only if you did Step 0)

```bash
git stash pop
```

Resolve any overlaps, then `git add` + `git commit` as usual.

## Step 7 — Verify (2 minutes)

1. Open `http://localhost:5173`. The header chip must show
   **AI: ready** (green). Hover it — it should mention your local
   Ollama URL. If red, hover for the exact reason.
2. My data → upload a resume PDF → the banner should end on
   "Parsed ✓ — structured resume ready" (parsing now happens in YOUR
   browser). If it fails, press **"Parse with local AI"** after
   fixing the chip.
3. Start a run with the app tab OPEN. The run log should pass the
   "Checking eligibility (local AI via your browser)…" step, and the
   backend log shows the AI bridge handing tasks to the browser.
   A closed tab does NOT break runs — the backend falls back / skips
   AI steps after ~90 s per task.

## Rollback (if something breaks)

```bash
git log --oneline -5                    # find this release's commit hash
git revert <hash> --no-edit             # creates a revert commit
# or, to move back temporarily:
git reset --hard <previous-hash>
```

## FAQ

**Q: Backend cloud par hoga to AI kaam karega?**
Haan — yahi is change ka maqsad hai. Browser user ke computer par
chalta hai, wahi Ollama se baat karta hai, aur result backend ko
bhej deta hai. Backend ko model tak pahunchne ki zaroorat nahi.

**Q: Tab band kar diya run ke dauran to?**
Run rukta nahi. Har AI task ~90 s ka timeout hai; backend apne
fallback model ko try karta hai (agar reachable hai) warna AI step
skip karke aage badhta hai.

**Q: Local git status remote ke barabar kaise check karun?**
`git fetch origin` → `git status` should say
"Your branch is up to date with 'origin/main'".

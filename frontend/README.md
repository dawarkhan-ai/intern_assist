# intern_assist — Frontend

React + TypeScript + Vite UI for the intern_assist backend. Start a job
application, watch it live (status badge + progress log), do the manual
work in the Chrome window the backend opens, then resume the run — and
always do the final Submit yourself.

## Setup

```bash
cd frontend
npm install
npm run dev          # http://localhost:5173
```

The backend must be running first (see `../backend/README.md`); the UI
expects it at `http://localhost:8000`. Point it somewhere else by editing
`.env`:

```
VITE_API_URL=http://localhost:8000
```

## What each file does

```
src/
├── main.tsx                  QueryClientProvider + App mount
├── App.tsx                   page layout, assembles the components
├── index.css                 all styling (dark, responsive)
├── api.ts                    backend calls: getRun, startRun, resume, cancel, health
├── types.ts                  Run, RunStatus, TERMINAL, WAITING
├── hooks/useRun.ts           polling (2s, stops when terminal) + start/resume/cancel
│                             mutations; remembers the active run in localStorage
└── components/
    ├── StartForm.tsx         job URL input + Start button
    ├── StatusCard.tsx        status badge, eligibility verdict, cancel
    ├── WaitingBanner.tsx     shows the pause reason + Resume button
    └── LogsPanel.tsx         progress log, auto-scrolled to the newest entry
```

## How the UI behaves

- **Start** → `POST /applications`; the new run is polled every 2 seconds.
- **Running** → blue pulsing badge, progress log grows at the bottom.
- **Waiting for you** → amber banner with the exact reason from the
  backend; fill the manual fields in the Chrome window, then press
  **Resume run**.
- **Completed** → green badge; the form sits at the Submit step — review
  and submit it yourself.
- **Failed / Cancelled** → red badge with the recorded error; a run that
  is not resumed within the backend's timeout also lands here.
- The active run id is kept in localStorage, so a page refresh reattaches
  to the run still going in the Chrome window.

## Production build

```bash
npm run build        # type-checks (tsc -b) then bundles into dist/
npm run lint         # eslint
npm run preview      # serve the dist/ build locally
```

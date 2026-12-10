"""intern_assist backend.

Package layout (one module per build step):

- ``app.config``         Step 1 — settings loaded from .env
- ``app.automation``     Step 2 — browser automation (job_details, application)
- ``app.storage``        Step 3 — candidate profile / resume data access
- ``app.session_store``  Step 4 — in-memory application session registry
- ``app.runner``         Step 7 — end-to-end application orchestration
- ``app.main``           Step 8 — FastAPI wiring (created in Step 1)
"""

__version__ = "0.2.0"

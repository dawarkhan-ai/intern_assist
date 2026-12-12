"""intern_assist backend.

Package layout:

- ``app.config``         settings loaded from .env
- ``app.automation``     browser automation (job_details, application)
- ``app.storage``        candidate profile / resume data access
- ``app.session_store``  in-memory application session registry
- ``app.runner``         end-to-end application orchestration
- ``app.main``           FastAPI wiring
"""

__version__ = "0.2.0"

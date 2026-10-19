"""Run the web service on this machine, for development and testing.

    python scripts/run_local.py

Reads settings from ``.env`` and switches on email-and-password sign-in for
test accounts (spec decision 9) — never set in production, where sign-in is
Google only. Listens on localhost only.
"""

import os
import pathlib
import sys

import uvicorn

ROOT = pathlib.Path(__file__).resolve().parent.parent
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))
os.environ.setdefault("WEB_PASSWORD_LOGIN", "1")

if __name__ == "__main__":
    # uvicorn announces 127.0.0.1; the pages live at localhost (see
    # PUBLIC_BASE_URL), and 127.0.0.1 now redirects there anyway.
    print("\n  Open http://localhost:8000 in your browser.\n", flush=True)
    uvicorn.run("app.main:app", host="127.0.0.1", port=8000, env_file=str(ROOT / ".env"))

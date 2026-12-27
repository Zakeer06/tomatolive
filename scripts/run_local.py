"""One-command local development runner for Tomato Live (SQLite + eager Celery)."""

import os
from pathlib import Path
import subprocess
import sys

ROOT_DIR = Path(__file__).resolve().parents[1]


def main() -> None:
    os.chdir(ROOT_DIR)
    env = os.environ.copy()
    env.setdefault("DATABASE_URL", "sqlite:///./tomato_live.db")
    env.setdefault("CELERY_TASK_ALWAYS_EAGER", "true")
    env.setdefault("APP_ENV", "development")

    python_exe = sys.executable

    print("[1/4] Applying database migrations...")
    subprocess.run([python_exe, "-m", "alembic", "upgrade", "head"], env=env, check=True)

    print("[2/4] Creating default admin user...")
    subprocess.run([python_exe, "scripts/create_admin.py"], env=env, check=True)

    print("[3/4] Seeding sample restaurant, customer, and riders...")
    subprocess.run([python_exe, "scripts/seed_data.py"], env=env, check=True)

    print("[4/4] Starting Tomato Live API at http://localhost:8000 (Swagger UI: /docs)...")
    subprocess.run(
        [python_exe, "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"],
        env=env,
        check=True,
    )


if __name__ == "__main__":
    main()

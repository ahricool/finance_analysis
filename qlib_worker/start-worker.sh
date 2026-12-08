#!/bin/sh
set -eu

# Keep scientific imports in a short-lived interpreter, outside the prefork parent.
python - <<'PYTHON'
import qlib

if qlib.__version__ != "0.9.7":
    raise RuntimeError(f"Expected Qlib 0.9.7, found {qlib.__version__}")
PYTHON

exec celery -A qlib_worker.celery_app:celery_app worker -Q qlib --loglevel=INFO \
    --concurrency=1 --prefetch-multiplier=1 --max-tasks-per-child=1

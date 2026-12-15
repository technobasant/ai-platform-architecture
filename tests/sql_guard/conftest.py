"""Tests of the SQL guard service (service/sql-guard).

The service imports the study's `sqlgen` and `eval` packages and reads its `data/` files, so these tests need a checkout of
the study at the commit in service/sql-guard/STUDY_COMMIT, named by the environment variable STUDY_DIR:

    git clone https://github.com/technobasant/lakehouse-sql-slm study
    git -C study checkout "$(cat service/sql-guard/STUDY_COMMIT)"
    STUDY_DIR=study uv run --group guard pytest tests/sql_guard

Without STUDY_DIR every test file in this folder is left out and test_study_dir.py reports why.
"""

import os
import sys
from pathlib import Path

STUDY_DIR = os.environ.get("STUDY_DIR", "")
SERVICE_DIR = Path(__file__).resolve().parents[2] / "service" / "sql-guard"

if STUDY_DIR:
    for path in (str(SERVICE_DIR), str(Path(STUDY_DIR).resolve())):
        if path not in sys.path:
            sys.path.insert(0, path)
    collect_ignore: list[str] = []
else:
    collect_ignore = sorted(
        p.name for p in Path(__file__).parent.glob("test_*.py") if p.name != "test_study_dir.py"
    )

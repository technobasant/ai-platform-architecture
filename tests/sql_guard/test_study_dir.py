import os

import pytest

if not os.environ.get("STUDY_DIR"):
    pytest.skip(
        "STUDY_DIR is not set: the guard tests need a checkout of the study (service/sql-guard/STUDY_COMMIT)",
        allow_module_level=True,
    )

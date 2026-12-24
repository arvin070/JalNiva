"""Importing this module registers every job handler with app.processing.jobs."""

from app.processing import (
    candidates_job,  # noqa: F401  (M11)
    drainage_job,  # noqa: F401  (M08)
    groundwater_job,  # noqa: F401  (M10)
    hydrology_job,  # noqa: F401  (M07)
    preprocess,  # noqa: F401  (M05)
    terrain_job,  # noqa: F401  (M06)
)

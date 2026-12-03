import numpy as np
import pytest

from app.schemas.stats import FeatureTable


def make_table(
    features: dict[str, list[float | None] | np.ndarray], focus: list[str] | None = None
) -> FeatureTable:
    n = len(next(iter(features.values())))
    return FeatureTable(
        row_ids=[f"B{i:03d}" for i in range(n)],
        features={
            name: [None if v is None or np.isnan(v) else float(v) for v in values]
            for name, values in features.items()
        },
        focus_row_ids=focus or [],
    )


@pytest.fixture
def rng() -> np.random.Generator:
    return np.random.default_rng(0)

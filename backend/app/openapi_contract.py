"""Generate the shared OpenAPI contract snapshot (backend/openapi.json).

All routes — including A's enrollment and dev routes — are now mounted on the real app,
so the snapshot is simply the app's own schema. Regenerate after any route change:

    python -m app.openapi_contract
"""

import json
from pathlib import Path

from app.main import create_app

SNAPSHOT = Path(__file__).resolve().parents[1] / "openapi.json"


def build_contract() -> dict:
    return create_app().openapi()


if __name__ == "__main__":
    SNAPSHOT.write_text(
        json.dumps(build_contract(), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

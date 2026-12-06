"""The source declaration scanned by Synapse Auto; the loopback bridge implements it."""
from typing import Literal

from fastapi import FastAPI

app = FastAPI()


@app.post("/replay/{probe}")
def capture_sort_menu(probe: Literal["sort-menu"]) -> dict:
    """Capture the pinned Datasette sort menu and its fixture control responses. Uses the pinned readback fixture."""
    raise NotImplementedError("Declaration for the local tool generator; not an app server")

"""The reviewed declaration scanned by Synapse Auto for Datasette #512."""
from typing import Literal

from fastapi import FastAPI

app = FastAPI()


@app.post("/replay/{probe}")
def capture_about_footer(probe: Literal["about-footer"]) -> dict:
    """Capture the pinned Datasette attribution footer and its control responses. Uses the pinned attribution fixture."""
    raise NotImplementedError("Declaration for the local tool generator; not an app server")

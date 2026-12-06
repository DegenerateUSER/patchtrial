"""Synapse scans this declaration; only the sealed replay bridge implements it."""
from fastapi import FastAPI

app = FastAPI()


@app.post("/kanboard/tasks/{task_id}/move/{column_id}/capture-estimate")
def move_task_and_capture_estimate(task_id: int, column_id: int):
    """Move the approved task in a disposable Kanboard fixture and capture its estimate. Uses the pinned readback fixture."""
    raise NotImplementedError("Only used as a Synapse route declaration")

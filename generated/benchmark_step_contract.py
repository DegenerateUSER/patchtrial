"""Synapse scans this contract; the trusted replay bridge implements the route."""
from fastapi import FastAPI

app = FastAPI()


@app.post("/steps/{step_id}")
def run_benchmark_step(step_id: str):
    """Run the next approved fixture step in a disposable benchmark copy."""
    raise NotImplementedError("Only used as a Synapse route declaration")

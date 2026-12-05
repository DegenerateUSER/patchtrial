"""Sample SaaS under test. Uses only local SQLite and has no external providers."""
from contextlib import closing
import os
import socket
import sqlite3
import sys

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse

from activation import perform_activation

app = FastAPI(title="Workspace provisioning sample")


def database():
    connection = sqlite3.connect(os.environ["PATCHTRIAL_DB"])
    connection.row_factory = sqlite3.Row
    return connection


@app.get("/health")
def health():
    """Check that the disposable sample process has started."""
    return {"service": "workspace-sandbox"}


@app.post("/activations/{activation_id}")
def activate(activation_id: str):
    """Replay a stored activation by ID in the disposable workspace service."""
    with closing(database()) as connection, connection:
        row = connection.execute(
            "SELECT customer_id, retry_flag FROM activations WHERE activation_id = ?", (activation_id,)
        ).fetchone()
        if row is None:
            raise HTTPException(404, "Unknown activation")
        status, response = perform_activation(connection, activation_id, row["customer_id"], row["retry_flag"])
    return JSONResponse(response, status_code=status)


@app.get("/recovery-jobs/{job_id}")
def get_recovery_job(job_id: str):
    """Read the last known durable workspace outcome for an existing recovery job."""
    with closing(database()) as connection:
        job = connection.execute(
            "SELECT job_id, activation_id, customer_id, evidence_known FROM recovery_jobs WHERE job_id = ?", (job_id,)
        ).fetchone()
        if job is None:
            raise HTTPException(404, "Unknown recovery job")
        matching = connection.execute(
            "SELECT workspace_id, customer_id, status FROM workspaces WHERE activation_id = ? ORDER BY workspace_id",
            (job["activation_id"],),
        ).fetchall() if job["evidence_known"] else []
        return {
            "job_id": job["job_id"], "customer_id": job["customer_id"],
            "evidence_known": bool(job["evidence_known"]), "workspaces": [dict(row) for row in matching],
        }


if __name__ == "__main__":
    import uvicorn

    with socket.socket(fileno=int(sys.argv[1])) as listener:
        configuration = uvicorn.Config(app, log_level="error", lifespan="off", access_log=False)
        uvicorn.Server(configuration).run(sockets=[listener])

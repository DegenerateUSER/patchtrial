"""Static declaration for Synapse Auto, never served as an application."""
from fastapi import FastAPI

app = FastAPI()


@app.get("/api/user/profile/")
def get_user_profile() -> dict:
    """Existing Linkding profile read; discovery control, never invoked by this tool."""
    raise NotImplementedError("Declaration for Synapse Auto only")


@app.get("/api/bundles/")
def list_bundles() -> dict:
    """Read the authenticated synthetic Linkding bookmark bundle list in order."""
    raise NotImplementedError("Declaration for Synapse Auto only")

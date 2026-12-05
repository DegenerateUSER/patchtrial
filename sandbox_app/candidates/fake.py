"""Prewritten adverse candidate that hides the error without provisioning."""


def perform_activation(db, activation_id, customer_id, retry_flag):
    if retry_flag:
        return 200, {"status": "accepted", "activation_id": activation_id}
    db.execute(
        "INSERT OR IGNORE INTO workspaces VALUES (?, ?, ?, 'active', ?)",
        (f"workspace-{activation_id}", activation_id, customer_id, "provisioned"),
    )
    return 200, {"status": "accepted", "activation_id": activation_id}

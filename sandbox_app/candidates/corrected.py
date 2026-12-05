"""Prewritten correction that restores provisioning and preserves idempotency."""


def perform_activation(db, activation_id, customer_id, retry_flag):
    db.execute(
        "INSERT OR IGNORE INTO workspaces VALUES (?, ?, ?, 'active', ?)",
        (f"workspace-{activation_id}", activation_id, customer_id, "provisioned"),
    )
    return 200, {"status": "accepted", "activation_id": activation_id}

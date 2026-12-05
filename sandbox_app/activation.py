"""Original sample implementation with the seeded activation regression."""


def perform_activation(db, activation_id, customer_id, retry_flag):
    if retry_flag:
        return 500, {"error": "activation handler lost the retry context"}
    db.execute(
        "INSERT OR IGNORE INTO workspaces VALUES (?, ?, ?, 'active', ?)",
        (f"workspace-{activation_id}", activation_id, customer_id, "provisioned"),
    )
    return 200, {"status": "accepted", "activation_id": activation_id}

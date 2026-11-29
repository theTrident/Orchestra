"""Select a simulator result for each board, operator, seed and build."""
def select(events):
    selected = {}
    for row in events:
        key = (row["board"], row["op"], row["seed"], row["build"])
        if row["kind"] == "finish":
            selected[key] = {"attempt":row["attempt"], "status":row["status"], "us":row.get("us")}
    return selected

"""Generate transfer descriptors for the virtual Mosaic board."""
def build(spec):
    rows, cols, lanes = spec["rows"], spec["cols"], spec["lanes"]
    plan = []
    for row in range(rows):
        for col in range(0, cols, lanes):
            valid = min(lanes, cols - col)
            plan.append({"row": row, "col": col,
                         "src": spec["src_base"] + row * cols + col,
                         "dst": spec["dst_base"] + row * cols + col,
                         "lanes": lanes, "valid": valid})
    return plan

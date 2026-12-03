"""Run additional end-to-end order variations using the offline acceptance oracle."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_virtual import VirtualWorkflows


def exercise(seed):
    try:
        VirtualWorkflows().exercise(seed)
    except Exception as exc:
        raise RuntimeError(f"Order failed at seed {seed}") from exc


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--first", type=int, default=256, help="First order seed")
    parser.add_argument("--count", type=int, default=1024, help="Number of different orders")
    parser.add_argument("--jobs", type=int, default=4, help="Concurrent isolated workspaces")
    args = parser.parse_args()
    if args.first < 0 or min(args.count, args.jobs) < 1:
        parser.error("Choose a nonnegative first seed and positive count and jobs.")
    seeds = range(args.first, args.first + args.count)
    with ProcessPoolExecutor(max_workers=args.jobs) as executor:
        for completed, _ in enumerate(executor.map(exercise, seeds, chunksize=4), 1):
            if completed % 256 == 0:
                print(f"Verified {completed} orders", flush=True)
    print(f"PASS {args.count} workflows, seeds {seeds.start} through {seeds.stop - 1}")

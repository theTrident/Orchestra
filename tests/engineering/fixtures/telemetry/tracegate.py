"""CLI: python3 tracegate.py TRACES_DIR SETTINGS_JSON --policy hold|warn"""
import argparse
import json
from pathlib import Path
from ingest import select
from gate import summarize


def rows(directory):
    for path in sorted(directory.glob("*.jsonl")):
        with path.open() as stream:
            for line in stream:
                if line.strip():
                    yield json.loads(line)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("data",type=Path)
    p.add_argument("settings",type=Path)
    p.add_argument("--policy",choices=["hold","warn"],required=True)
    args=p.parse_args()
    print(json.dumps(summarize(select(rows(args.data)), json.loads(args.settings.read_text()), args.policy),
                     sort_keys=True, ensure_ascii=False))

"""Export a synthetic report from a JSON array of rows."""
import argparse
import csv
import json
import sys


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--format", default="csv", choices=("csv",))
    parser.parse_args()
    rows = json.load(sys.stdin)
    writer = csv.writer(sys.stdout, delimiter=",", lineterminator="\n")
    writer.writerows(rows)


if __name__ == "__main__":
    main()

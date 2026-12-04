from argparse import ArgumentParser
from pathlib import Path

from examples.evidence_extraction import VARIANTS, run_fixture


def main() -> None:
    parser = ArgumentParser(description="Run the offline evidence extraction fixture.")
    parser.add_argument("--out-dir", required=True, type=Path)
    parser.add_argument("--variant", choices=VARIANTS, default="clean")
    args = parser.parse_args()
    print(run_fixture(args.out_dir, args.variant).model_dump_json(indent=2))


if __name__ == "__main__":
    main()

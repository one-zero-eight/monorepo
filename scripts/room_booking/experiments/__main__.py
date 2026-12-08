"""Run EWS experiments against the real Outlook: `uv run -m scripts.room_booking.experiments <name>... | all`."""

import argparse

from scripts.room_booking.experiments.experiments import EXPERIMENTS
from scripts.room_booking.experiments.lab import lab


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("names", nargs="+", choices=[*EXPERIMENTS, "all"])
    args = parser.parse_args()
    for name in EXPERIMENTS if "all" in args.names else args.names:
        with lab(name) as experiment:
            EXPERIMENTS[name](experiment)


if __name__ == "__main__":
    main()

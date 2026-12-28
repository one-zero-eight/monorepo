"""Remind recent Music Room users with Latin-only names to enter their full names in Russian."""

import asyncio

from scripts.telegram_delivery import delivery_parser, positive_number

if __name__ == "__main__":
    parser = delivery_parser(__doc__)
    parser.add_argument("--months", type=positive_number, default=6, help="Look-back window in months")
    args = parser.parse_args()
    from scripts.music_room.notifications import run

    asyncio.run(run(execute=args.execute, delay=args.delay, months=args.months))

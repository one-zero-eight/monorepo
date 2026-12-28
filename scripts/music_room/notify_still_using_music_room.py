"""Poll non-banned users without active or upcoming bookings. Delivered polls mark users inactive until they opt in or book again."""

import asyncio

from scripts.telegram_delivery import delivery_parser

if __name__ == "__main__":
    args = delivery_parser(__doc__).parse_args()
    from scripts.music_room.notifications import run

    asyncio.run(run(execute=args.execute, delay=args.delay))

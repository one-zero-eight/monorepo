"""Send a text message to one Telegram chat through the Printers bot."""

import argparse
import asyncio

from scripts.telegram_delivery import create_bot, deliver


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chat-id", required=True)
    parser.add_argument("--message-text", required=True)
    parser.add_argument("--execute", action="store_true", help="Send the message (default: preview)")
    args = parser.parse_args()
    if not args.execute:
        print(f"Would send to {args.chat_id}: {args.message_text}")
        return
    from src.printers_bot.config import settings

    async with create_bot(settings.bot_token, settings.proxy_url) as bot:
        if not await deliver(lambda: bot.send_message(args.chat_id, args.message_text), args.chat_id):
            raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())

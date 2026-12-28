"""Forward one Telegram post through the Printers bot, recording each successful recipient."""

import asyncio
from functools import partial
from pathlib import Path

from aiogram import Bot

from scripts.telegram_delivery import create_bot, deliver, delivery_parser


def read_ids(path: Path) -> list[int]:
    return [int(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


async def forward(bot: Bot, source: str, message_id: int, targets: list[int], checkpoint: Path, delay: float) -> int:
    failed = 0
    with checkpoint.open("a", encoding="utf-8") as sent:
        for chat_id in targets:
            send = partial(bot.forward_message, chat_id=chat_id, from_chat_id=source, message_id=message_id)
            if await deliver(send, chat_id):
                print(chat_id, file=sent, flush=True)
            else:
                failed += 1
            await asyncio.sleep(delay)
    return failed


async def main() -> None:
    parser = delivery_parser(__doc__)
    parser.set_defaults(delay=0.5)
    parser.add_argument("--chat-id", default="@one_zero_eight", help="Source channel or chat")
    parser.add_argument("--message-id", type=int, required=True)
    parser.add_argument("--mailing-list-path", type=Path, default=Path("mailing_list.txt"))
    parser.add_argument("--already-sent-path", type=Path, required=True, help="Use a separate file for each campaign")
    args = parser.parse_args()
    checkpoint = args.already_sent_path
    done = set(read_ids(checkpoint)) if checkpoint.exists() else set()
    targets = [uid for uid in dict.fromkeys(read_ids(args.mailing_list_path)) if uid not in done]
    print(f"Pending recipients: {len(targets)}")
    if not args.execute or not targets:
        return
    from src.printers_bot.config import settings

    async with create_bot(settings.bot_token, settings.proxy_url) as bot:
        failed = await forward(bot, args.chat_id, args.message_id, targets, checkpoint, args.delay)
    if failed:
        raise SystemExit(f"Failed deliveries: {failed}. Rerun with the same checkpoint to retry.")


if __name__ == "__main__":
    asyncio.run(main())

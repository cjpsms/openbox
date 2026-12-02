"""Run one of the real openbox Telegram bots against the simulator's fake Telegram server.

Started by sim.py with the bot's own venv. The bot code is untouched: only the Telegram server
address (python-telegram-bot's base_url) and the openbox-api address change.

    run_bot.py customer|courier --sim http://127.0.0.1:4034 --api http://127.0.0.1:4035
"""

import argparse
import os
import sys
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("which", choices=("customer", "courier"))
ap.add_argument("--sim", required=True)
ap.add_argument("--api", required=True)
args = ap.parse_args()

OPENBOX = Path(__file__).resolve().parent.parent
bot_dir = OPENBOX / ("telegram-bot" if args.which == "customer" else "courier-bot")
if args.which == "customer":
    os.environ["TELEGRAM_BOT_TOKEN"] = "1111111111:SIM-customer-bot"
else:
    os.environ["COURIER_BOT_TOKEN"] = "2222222222:SIM-courier-bot"
os.environ["OPENBOX_API_BASE"] = args.api
sys.path.insert(0, str(bot_dir))
os.chdir(bot_dir)

import telegram.ext as te  # noqa: E402

_builder = te.Application.builder


def _sim_builder():
    return _builder().base_url(f"{args.sim}/bot").base_file_url(f"{args.sim}/file/bot")


te.Application.builder = staticmethod(_sim_builder)

import bot  # noqa: E402

bot.main()

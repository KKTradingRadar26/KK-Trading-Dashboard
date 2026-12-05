import os
import binance_scanner_telegram as scanner

token = os.environ["TELEGRAM_BOT_TOKEN"]
chat_id = os.environ["TELEGRAM_CHAT_ID"]

scanner.scan(token, chat_id)

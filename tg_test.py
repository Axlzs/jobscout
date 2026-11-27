import os, requests
from dotenv import load_dotenv

load_dotenv()
token = os.environ["TELEGRAM_TOKEN"]
chat = os.environ["TELEGRAM_CHAT_ID"]
print("bot id (from token):", token.split(":")[0])
print("chat id being used: ", chat)

r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                  json={"chat_id": chat, "text": "test from jobscout"}, timeout=20)
print(r.status_code, r.json())

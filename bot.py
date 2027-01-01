import os
import requests
import psycopg
from bs4 import BeautifulSoup

TOKEN = os.environ["BOT_TOKEN"]
CHANNEL = os.environ["CHANNEL_ID"]
DATABASE = os.environ["DATABASE_URL"]

SOURCES = [
    "lydollar",
    "dollar_ly",
    "suqalmushir"
]

def send_message(text):
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"

    response = requests.post(
        url,
        json={
            "chat_id": CHANNEL,
            "text": text,
            "disable_web_page_preview": True
        },
        timeout=30
    )
    response.raise_for_status()

with psycopg.connect(DATABASE) as db:
    db.execute("""
        CREATE TABLE IF NOT EXISTS published (
            post_id TEXT PRIMARY KEY
        )
    """)
    db.commit()

    for source in SOURCES:
        try:
            url = f"https://t.me/s/{source}"
            response = requests.get(url, timeout=30)
            response.raise_for_status()

            soup = BeautifulSoup(
                response.text, "html.parser"
            )

            posts = soup.select(
                ".tgme_widget_message[data-post]"
            )

            for post in posts[-5:]:
                post_id = post["data-post"]

                content = post.select_one(
                    ".tgme_widget_message_text"
                )

                if not content:
                    continue

                exists = db.execute(
                    "SELECT 1 FROM published WHERE post_id = %s",
                    (post_id,)
                ).fetchone()

                if exists:
                    continue

                text = content.get_text(" ", strip=True)

                message = (
                    "📊 رصد السوق الليبي\n\n"
                    + text[:500]
                    + "\n\nالمصدر:\n"
                    + f"https://t.me/{post_id}"
                )

                send_message(message)

                db.execute(
                    "INSERT INTO published VALUES (%s)",
                    (post_id,)
                )
                db.commit()

        except Exception as error:
            db.rollback()
            print(f"{source}: {type(error).__name__}")

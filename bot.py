import os
import re
from datetime import datetime, timezone, timedelta
from decimal import Decimal

import requests
import psycopg
from bs4 import BeautifulSoup

TZ = timezone(timedelta(hours=2))

SOURCES = [
    'lydollar',
    'dollar_ly',
    'suqalmushir',
    'dollar2_day'
]

ASSETS = {
    'USD': ('💵 سعر الدولار', r'الدولار(?: الأمريكي)?|دولار|USD'),
    'GBP': ('💷 سعر الإسترليني', r'(?:الجنيه\s+)?[اإ]سترليني|[اإ]لاسترليني|الإسترليني|الاسترليني|باوند|GBP'),
    'G21': ('🟡 الذهب عيار 21', r'(?:كسر\s+)?(?:الذهب|ذهب)\s*(?:عيار)?\s*21|عيار\s*21'),
    'G18': ('🟡 الذهب عيار 18', r'(?:كسر\s+)?(?:الذهب|ذهب)\s*(?:عيار)?\s*18|عيار\s*18'),
    'SILVER': ('⚪ سعر الفضة', r'الفضة|فضة'),
}

DIGITS = str.maketrans(
    '٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٫',
    '01234567890123456789.'
)

NUMBER = r'\d+(?:[.,]\d+)?'

EXCLUDED = (
    r'اونلاين|أونلاين|online|صك|شيك|'
    r'حوال[ةه]|تحويل|رسمي|أونصة|اونصة|كيلو'
)


def extract(text):
    found = {}

    for line in text.translate(DIGITS).splitlines():

        line = re.sub(
            r'[\u064b-\u065f\u0640]', '', line
        )

        if re.search(EXCLUDED, line, re.I):
            continue

        for key, (_, alias) in ASSETS.items():

            match = re.search(alias, line, re.I)

            if not match:
                continue

            tail = line[match.end():]

            if key in ('G21', 'G18', 'SILVER'):
                if not re.search(
                    r'غرام|جرام|غرم|/\s*غ\b', line
                ):
                    continue

            sale = re.search(
                r'(?:البيع|بيع)\s*[:=\-]?\s*('
                + NUMBER + ')',
                tail
            )

            if sale:
                raw = sale.group(1)

            elif re.search(
                r'شراء|الشراء|بيع|البيع', tail
            ):
                continue

            else:
                nums = re.findall(NUMBER, tail)

                if len(nums) != 1:
                    continue

                raw = nums[0]

            price = Decimal(raw.replace(',', '.'))

            if price > 0:
                found[key] = price

    return found


def fetch(source, now):

    r = requests.get(
        f'https://t.me/s/{source}',
        timeout=25
    )

    r.raise_for_status()

    soup = BeautifulSoup(
        r.text, 'html.parser'
    )

    for post in soup.select(
        '.tgme_widget_message[data-post]'
    ):

        body = post.select_one(
            '.tgme_widget_message_text'
        )

        stamp = post.select_one(
            'time[datetime]'
        )

        if not body or not stamp:
            continue

        try:
            at = datetime.fromisoformat(
                stamp['datetime'].replace(
                    'Z', '+00:00'
                )
            ).astimezone(TZ)

        except ValueError:
            continue

        if at.date() != now.date() or at > now:
            continue

        for br in body.find_all('br'):
            br.replace_with('\n')

        for key, price in extract(
            body.get_text()
        ).items():

            yield (
                key,
                price,
                at,
                source,
                post['data-post']
            )


def main():

    now = datetime.now(TZ)
    latest = {}

    for source in SOURCES:

        try:
            records = list(fetch(source, now))

            print(
                f'{source}: {len(records)} recognized prices',
                flush=True
            )

            for row in records:

                if (
                    row[0] not in latest
                    or row[2] > latest[row[0]][2]
                ):
                    latest[row[0]] = row

        except Exception as exc:

            print(
                f'{source}: {type(exc).__name__}',
                flush=True
            )

    with psycopg.connect(
        os.environ['DATABASE_URL']
    ) as db:

        db.execute("""
            CREATE TABLE IF NOT EXISTS market_state_v3 (
                asset TEXT PRIMARY KEY,
                price NUMERIC NOT NULL,
                stamp TIMESTAMPTZ NOT NULL,
                post_id TEXT NOT NULL
            )
        """)

        db.commit()

        db.execute(
            'SELECT pg_advisory_xact_lock(48271)'
        )

        updates = []
        accepted = []

        for key in ASSETS:

            if key not in latest:
                continue

            row = latest[key]

            _, price, at, source, post_id = row

            old = db.execute("""
                SELECT price, stamp, post_id
                FROM market_state_v3
                WHERE asset = %s
            """, (key,)).fetchone()

            if old and (
                at <= old[1] or post_id == old[2]
            ):
                continue

            accepted.append(row)

            if not old or price != old[0]:
                updates.append(row)

        if updates:

            lines = [
                '📊 رصد السوق الليبي',
                f'📅 {now:%d/%m/%Y}',
                ''
            ]

            for key, price, at, source, post_id in updates:

                unit = (
                    'د.ل / غرام'
                    if key in ('G21', 'G18', 'SILVER')
                    else 'د.ل'
                )

                lines.extend([
                    f'{ASSETS[key][0]}: {price:f} {unit}',
                    f'المصدر: @{source}',
                    ''
                ])

            lines.append(
                'ملاحظة: تبقى هذه الأسعار قابلة للتغيير وفق حركة السوق والعرض والطلب.'
            )

            message = '\n'.join(lines)

            if os.getenv('DRY_RUN') == '1':
                print(message)
                return

            r = requests.post(
                f"https://api.telegram.org/bot{os.environ['BOT_TOKEN']}/sendMessage",
                json={
                    'chat_id': os.environ['CHANNEL_ID'],
                    'text': message
                },
                timeout=30
            )

            if not r.ok or not r.json().get('ok'):
                raise RuntimeError(
                    'Telegram send failed'
                )

        for key, price, at, source, post_id in accepted:

            db.execute("""
                INSERT INTO market_state_v3
                VALUES (%s, %s, %s, %s)

                ON CONFLICT (asset)
                DO UPDATE SET
                    price = EXCLUDED.price,
                    stamp = EXCLUDED.stamp,
                    post_id = EXCLUDED.post_id
            """, (
                key,
                price,
                at,
                post_id
            ))

        print(
            f'Published updates: {len(updates)}',
            flush=True
        )


if __name__ == '__main__':
    main()

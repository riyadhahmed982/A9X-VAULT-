"""একবার চালালেই বটের webhook, মেনু বাটন ও কমান্ড সেট হয়ে যায়:
   python3 setup_webhook.py
(শেল না থাকলে ব্রাউজারে খুলুন: https://আপনার-ডোমেইন/setup?key=ADMIN_PASSWORD)"""
import json
import tg

print(json.dumps(tg.setup(), indent=2, ensure_ascii=False))

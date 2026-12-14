"""প্রতিদিন একবার চালান (হোস্টিংয়ের Scheduled Task / Cron Job থেকে):
   python3 /পুরো/পাথ/devbot/cron_reminder.py
যারা আজ Daily bonus নেয়নি তাদের রিমাইন্ডার যায়।"""
from app import run_reminders

print("sent", run_reminders(limit_seconds=240))

# cPanel "Setup Python App" এই ফাইলটাই খোঁজে।
# (PythonAnywhere হলে README-র নিয়ম দেখুন: WSGI ফাইলে `from app import app as application`)
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from app import app as application  # noqa: E402

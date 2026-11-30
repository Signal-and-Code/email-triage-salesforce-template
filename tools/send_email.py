"""Plays the part of your mail system: POSTs a sample email to the agent's webhook.

  python tools/send_email.py <webhook-url> samples/complete.json

Set SHARED_SECRET in your environment to send it as X-Shared-Secret.
"""

import os
import sys
import urllib.request

url, path = sys.argv[1], sys.argv[2]
headers = {"Content-Type": "application/json"}
if os.environ.get("SHARED_SECRET"):
    headers["X-Shared-Secret"] = os.environ["SHARED_SECRET"]
with urllib.request.urlopen(urllib.request.Request(url, data=open(path, "rb").read(), headers=headers, method="POST"), timeout=30) as res:
    print(res.status, res.read().decode()[:500])

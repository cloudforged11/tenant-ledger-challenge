import hashlib
import secrets
import sys

from app import db

if len(sys.argv) != 4 or sys.argv[3] not in ("read", "write"):
    sys.exit("usage: python create_key.py FIRM ACTOR read|write")
db.init()
key = secrets.token_urlsafe(32)
with db.transaction(write=True) as conn:
    conn.execute("INSERT INTO api_keys VALUES (?,?,?,?)",
                 (hashlib.sha256(key.encode()).hexdigest(), *sys.argv[1:]))
print(key)

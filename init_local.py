"""Create local-only settings once. Never print or overwrite credentials."""
import os
import secrets
from pathlib import Path

from cryptography.fernet import Fernet

with os.fdopen(os.open(".env", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as f:
    f.write("CMS_LOCAL=1\n")
    f.write(f"CMS_SECRET={secrets.token_urlsafe(60)}\n")
    f.write(f"CMS_OTP_KEY={Fernet.generate_key().decode()}\n")
    f.write(f"POSTGRES_PASSWORD={secrets.token_urlsafe(32)}\n")

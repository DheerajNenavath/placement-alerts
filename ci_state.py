#!/usr/bin/env python3
"""Keep the checker's run state (login cookies, seen posts, status) between GitHub runs.

  ci_state.py restore   decrypt runstate.enc (from the Actions cache) into RUNSTATE_DIR;
                        if the STATE_JSON secret changed (you logged in again), use it instead
  ci_state.py save      encrypt RUNSTATE_DIR into runstate.enc for the cache

Everything is encrypted with the STATE_KEY secret, so the cache is useless without it.
Never prints cookie values, names or post contents.
"""
import base64, hashlib, json, os, sys, tarfile, io
from pathlib import Path
from cryptography.fernet import Fernet, InvalidToken

DIR = Path(os.environ["RUNSTATE_DIR"])
ENC = Path("runstate.enc")
fernet = Fernet(os.environ["STATE_KEY"].encode())
secret_state = os.environ.get("STATE_JSON", "").strip()
secret_hash = hashlib.sha256(secret_state.encode()).hexdigest()


def restore():
    DIR.mkdir(parents=True, exist_ok=True)
    if ENC.exists():
        try:
            data = fernet.decrypt(ENC.read_bytes())
            with tarfile.open(fileobj=io.BytesIO(data)) as t:
                t.extractall(DIR, filter="data")
            print("restored run state from cache")
        except (InvalidToken, tarfile.TarError):
            print("cache unreadable, starting fresh")
    marker = DIR / "secret.sha256"
    old = marker.read_text().strip() if marker.exists() else ""
    if not secret_state:
        print("STATE_JSON secret missing")
        return
    if old != secret_hash or not (DIR / "state.json").exists():
        json.loads(secret_state)  # validate
        (DIR / "state.json").write_text(secret_state)
        marker.write_text(secret_hash)
        status = DIR / "status.json"
        st = json.loads(status.read_text()) if status.exists() else {}
        st.update({"expired_alert_sent": False, "expired_at": None,
                   "login_at": st.get("login_at") if old == secret_hash else None})
        status.write_text(json.dumps(st))
        print("using new login from STATE_JSON secret")


def save():
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t:
        for name in ("state.json", "seen.json", "status.json", "secret.sha256"):
            if (DIR / name).exists():
                t.add(DIR / name, arcname=name)
    ENC.write_bytes(fernet.encrypt(buf.getvalue()))
    print("run state encrypted for cache")


{"restore": restore, "save": save}[sys.argv[1]]()

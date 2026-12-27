"""The 视频号助手 login of the PC WeChat on this machine (WeChat for Linux on Xvfb :101), for the posting profile.

The web login lapses after 24 hours however often it is used (2026-12-08 11:40 → 12-09 11:40), but WeChat itself
stays logged in and opens 视频号助手 already logged in (视频号 → 我 → 发表视频), no QR (2026-12-10).
Its built-in browser keeps the cookies Chromium-style: v11, AES-CBC with the key of an empty password (no keyring on this machine), a 32-byte host hash before the value.

usage: weixin_pc_cookies.py <out.json>   (the channels.weixin.qq.com cookies, for weixin_browser.py import-cookies)
"""
import glob
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

KEY = hashlib.pbkdf2_hmac("sha1", b"", b"saltysalt", 1, 16)
EPOCH = 11644473600  # Chromium counts from 1601


def _plain(blob: bytes) -> str:
    if blob[:3] not in (b"v10", b"v11"):
        return blob.decode()
    d = Cipher(algorithms.AES(KEY), modes.CBC(b" " * 16)).decryptor()
    p = d.update(blob[3:]) + d.finalize()
    p = p[:-p[-1]]
    return p[32:].decode()


def cookies() -> list[dict]:
    found = []
    for db in glob.glob(os.path.expanduser("~/.xwechat/radium/web/profiles/*/Cookies")):
        with tempfile.TemporaryDirectory() as tmp:
            copy = os.path.join(tmp, "c.db")
            shutil.copy(db, copy)
            con = sqlite3.connect(copy)
            for host, name, value, enc, path, exp, secure, http in con.execute(
                    "select host_key,name,value,encrypted_value,path,expires_utc,is_secure,is_httponly from cookies "
                    "where host_key like '%channels.weixin.qq.com'"):
                found.append({"name": name, "value": value or _plain(enc), "domain": host, "path": path,
                              "expires": exp / 1e6 - EPOCH if exp else -1, "secure": bool(secure), "httpOnly": bool(http)})
            con.close()
    return found


if __name__ == "__main__":
    got = cookies()
    if not any(c["name"] == "sessionid" for c in got):
        print("no 视频号助手 session in the PC WeChat", file=sys.stderr)
        sys.exit(1)
    with open(sys.argv[1], "w") as f:
        json.dump(got, f)
    os.chmod(sys.argv[1], 0o600)
    print(len(got), "cookies")

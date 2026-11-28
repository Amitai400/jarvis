# -*- coding: utf-8 -*-
"""Jarvis self-update. Standard library only. Never stops Jarvis from starting.
Reads UPDATE_URL (a version.txt link) from config.env. Empty or placeholder = does nothing."""
import hashlib
import io
import os
import shutil
import sys
import tempfile
import urllib.request
import zipfile

BASE = os.path.dirname(os.path.abspath(__file__))
UPDATABLE = ["jarvis.py", "update.py", "requirements.txt", "list_mics.bat", "README.txt",
             "VERSION", "config.defaults.env", "jarvis_prompt.txt"]


def read_kv(text):
    d = {}
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            d[k.strip()] = v.strip().strip('"').strip("'")
    return d


def read_file(name):
    try:
        with open(os.path.join(BASE, name), encoding="utf-8-sig") as f:
            return f.read()
    except OSError:
        return ""


def vtuple(v):
    out = []
    for p in v.strip().split("."):
        try:
            out.append(int(p))
        except ValueError:
            out.append(0)
    return tuple(out)


def fetch(url, limit=20_000_000):
    req = urllib.request.Request(url, headers={"User-Agent": "JarvisUpdater/1"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return r.read(limit)


def merge_config(new_defaults):
    cfg = read_file("config.env")
    have = read_kv(cfg)
    add = []
    for line in new_defaults.splitlines():
        s = line.strip()
        if s and not s.startswith("#") and "=" in s and s.split("=", 1)[0].strip() not in have:
            add.append(s)
    if add:
        with open(os.path.join(BASE, "config.env"), "a", encoding="utf-8") as f:
            f.write("\n# added by update\n" + "\n".join(add) + "\n")
        print("Added new settings to config.env:", ", ".join(a.split("=")[0] for a in add))


def main():
    url = read_kv(read_file("config.env")).get("UPDATE_URL", "").strip()
    if not url or "PLACEHOLDER" in url.upper() or not url.lower().startswith("http"):
        return
    local = read_file("VERSION").strip() or "0"
    info = read_kv(fetch(url, 20000).decode("utf-8", "replace"))
    remote = info.get("version", "")
    if not remote or vtuple(remote) <= vtuple(local):
        return
    print("Update found: %s -> %s. Downloading..." % (local, remote))
    zurl = info.get("zip", "app.zip")
    if not zurl.lower().startswith("http"):
        zurl = url.rsplit("/", 1)[0] + "/" + zurl
    data = fetch(zurl)
    want = info.get("sha256", "").lower()
    if not want or hashlib.sha256(data).hexdigest() != want:
        print("Update file failed the safety check. Skipping update.")
        return
    tmp = tempfile.mkdtemp(prefix="jarvis_upd_")
    backup = os.path.join(BASE, ".backup")
    done = []
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            z.extractall(tmp)
        root = tmp
        for dp, dn, fn in os.walk(tmp):
            if "jarvis.py" in fn:
                root = dp
                break
        if not os.path.exists(os.path.join(root, "jarvis.py")):
            print("Update package looks wrong. Skipping.")
            return
        old_req = read_file("requirements.txt")
        shutil.rmtree(backup, ignore_errors=True)
        os.makedirs(backup)
        for name in UPDATABLE:
            src = os.path.join(root, name)
            if not os.path.exists(src):
                continue
            dst = os.path.join(BASE, name)
            if os.path.exists(dst):
                shutil.copy2(dst, os.path.join(backup, name))
            done.append(name)
            shutil.copy2(src, dst)
        newdef = ""
        p = os.path.join(root, "config.defaults.env")
        if os.path.exists(p):
            with open(p, encoding="utf-8-sig") as f:
                newdef = f.read()
        merge_config(newdef)
        if read_file("requirements.txt") != old_req:
            try:
                os.remove(os.path.join(BASE, ".venv", "installed.flag"))
            except OSError:
                pass
        print("Updated to version %s." % remote)
    except Exception as e:
        print("Update failed (%s). Restoring old version." % str(e)[:80])
        for name in done:
            b = os.path.join(backup, name)
            try:
                if os.path.exists(b):
                    shutil.copy2(b, os.path.join(BASE, name))
            except OSError:
                pass
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # no internet etc. must never block Jarvis
        print("Update check skipped (%s)." % type(e).__name__)

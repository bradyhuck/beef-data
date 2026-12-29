"""Shared helpers for the beef data jobs (standard library only)."""
import json, os, time, urllib.error, urllib.request

UA = {"User-Agent": "EmpowerAgBeefCenter/1.0 (public USDA data; contact empoweragtrading.com)"}


class Fail(Exception):
    def __init__(self, msg, code=1):
        super().__init__(msg)
        self.code = code


def log(*a):
    print(*a, flush=True)


def fetch(url, tries=4, allow_404=False):
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=180) as r:
                return r.read(), dict(r.headers)
        except urllib.error.HTTPError as e:
            if e.code == 404 and allow_404:
                return None, {}
            last = e
        except Exception as e:
            last = e
        time.sleep(5 * (i + 1))
    raise Fail(f"download failed: {url}: {last}", 2)


def dump(obj, path):
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(obj, fh, separators=(",", ":"), ensure_ascii=True)
        fh.write("\n")
    os.replace(tmp, path)


def read_json(path):
    try:
        with open(path) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None

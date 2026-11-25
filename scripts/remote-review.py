"""Access the Review daemon on this workspace's loopback through Herdr exec."""
import fcntl
import http.client
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

BASE = Path(__file__).resolve().parent
STATE = Path.home() / ".pulls.review/daemon.pid"
CACHE = BASE / "responses"
CHUNK = 128 * 1024


def call(method, path, body):
    state = json.loads(STATE.read_text())
    port = int(state["port"])
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=50)
    try:
        headers = {"Cookie": "pulls_session=" + state["session"],
                   "Origin": f"http://127.0.0.1:{port}", "Content-Type": "application/json"}
        conn.request(method, path, body, headers)
        resp = conn.getresponse()
        data = resp.read()
        if resp.status >= 400:
            raise RuntimeError(f"Review HTTP {resp.status}: {data[:512].decode(errors='replace')}")
        return data
    finally:
        conn.close()


def ready():
    try:
        call("GET", "/api/status", None)
        return True
    except (OSError, ValueError, KeyError, RuntimeError, http.client.HTTPException):
        return False


def request(root, method, path, body):
    if not ready():
        with (BASE / "startup.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if not ready():
                cli = BASE / "node_modules/.bin/jin.review"
                subprocess.run([str(cli), "-d", "--no-open", "--worktree"], cwd=root,
                               env={**os.environ, "PATH": str(BASE / "bin") + ":" + os.environ["PATH"]},
                               check=True, timeout=45, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return call(method, path, body)


def chunk(name, offset):
    if not re.fullmatch(r"reply-[a-zA-Z0-9_-]+", name):
        raise ValueError("Invalid response identifier")
    file = CACHE / name
    with file.open("rb") as stream:
        stream.seek(offset)
        data = stream.read(CHUNK + 1)
    final = len(data) <= CHUNK
    # The next chunk starts at a UTF-8 character boundary.
    part = data[:CHUNK].decode("utf-8", errors="strict" if final else "ignore")
    if final:
        file.unlink()
    return {"part": part, "next": None if final else name, "offset": offset + len(part.encode())}


def main(args):
    if args[0] == "chunk":
        return chunk(args[1], int(args[2]))
    root, method, path, *parts = args
    data = request(root, method, path, "".join(parts).encode() if parts else None)
    if len(data) <= CHUNK:
        return {"part": data.decode(), "next": None}
    CACHE.mkdir(mode=0o700, exist_ok=True)
    for old in CACHE.glob("reply-*"):
        try:
            if old.stat().st_mtime < time.time() - 3600:
                old.unlink()
        except FileNotFoundError:
            pass
    with tempfile.NamedTemporaryFile(dir=CACHE, prefix="reply-", delete=False) as stream:
        stream.write(data)
    return chunk(Path(stream.name).name, 0)


if __name__ == "__main__":
    try:
        print(json.dumps(main(sys.argv[1:]), ensure_ascii=False))
    except Exception as error:
        sys.exit(str(error))

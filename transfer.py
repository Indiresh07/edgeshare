"""Copy local files offered by a desktop drag source to the paired tablet."""
import mimetypes
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time
from urllib.parse import unquote_to_bytes, urlsplit
from uuid import uuid4


DESTINATION = "/sdcard/Download/EdgeShare"


def local_paths(uris):
    """Accept the whole selection only if every URI identifies a local file."""
    paths = []
    for uri in uris:
        parts = urlsplit(uri)
        if (parts.scheme != "file" or parts.netloc.lower() not in ("", "localhost")
                or parts.query or parts.fragment):
            raise ValueError("Drop local files from your file manager.")
        path = Path(os.fsdecode(unquote_to_bytes(parts.path)))
        if not path.is_absolute() or not path.is_file():
            raise ValueError(f"Expected a local file: {path}")
        paths.append(path)
    if not paths:
        raise ValueError("The drop contains no files.")
    return paths


def _adb(serial, *args):
    result = subprocess.run(["adb", "-s", serial, *args], stdin=subprocess.DEVNULL,
                            capture_output=True, text=True, errors="replace")
    if result.returncode:
        detail = result.stderr.strip() or result.stdout.strip() or f"adb exited {result.returncode}"
        raise OSError(detail)
    return result.stdout


# The sender waits for each acknowledgment before offering more bytes to ADB.
# This bounds queued file traffic even on a slow wireless connection.
_RECEIVE = """
set -e
: > "$1"
while IFS= read -r size; do
    head -c "$size" >> "$1"
    echo ok
done
actual=$(wc -c < "$1")
[ "$actual" -eq "$2" ]
"""


def _next_block_size(tablet_input_state, last_ack):
    """Give current input first use of the link and keep continuous uploads alive."""
    while True:
        state = tablet_input_state()
        if state is None:  # Laptop has control.
            return 64 * 1024
        now = time.monotonic()
        last_input, (sampled, rtt) = state
        idle_in = last_input + 0.18 - now
        if idle_in <= 0:
            return 8 * 1024
        # Fresh input ACKs let the transfer use more of a responsive link.
        responsive = now - sampled < 0.5 and rtt <= 0.020
        interval = 0.04 if responsive else 0.25
        trickle_in = last_ack + interval - now
        if trickle_in <= 0:
            return 4 * 1024 if responsive else 2 * 1024
        # Only the file worker waits. Recheck promptly if control returns to Linux.
        time.sleep(min(idle_in, trickle_in, 0.02))


def _upload(serial, path, temp, tablet_input_state):
    with path.open("rb") as source:
        total = os.fstat(source.fileno()).st_size
        command = shlex.join(["sh", "-c", _RECEIVE, "edgeshare", temp, str(total)])
        with subprocess.Popen(["adb", "-s", serial, "shell", "-T", "-e", "none", command],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
            sent = 0
            last_ack = time.monotonic()
            next_report = last_ack + 3
            try:
                while sent < total:
                    limit = _next_block_size(tablet_input_state, last_ack)
                    block = source.read(min(limit, total - sent))
                    if not block:
                        raise OSError("source file became shorter during transfer")
                    proc.stdin.write(f"{len(block)}\n".encode("ascii"))
                    proc.stdin.write(block)
                    proc.stdin.flush()
                    if proc.stdout.readline() != b"ok\n":
                        raise OSError("tablet stopped acknowledging the upload")
                    sent += len(block)
                    last_ack = time.monotonic()
                    if last_ack >= next_report:
                        print(f"edgeshare: {path.name!r} {sent * 100 // total}% "
                              f"({sent / 1048576:.1f} of {total / 1048576:.1f} MiB)", flush=True)
                        next_report = last_ack + 3
                proc.stdin.close()
                if proc.wait():
                    raise OSError("tablet could not verify the uploaded file size")
            except BaseException:
                proc.kill()
                raise


# Shared storage may not support hard links. Serialize publication by EdgeShare
# clients on the tablet, then rename the completed upload in the same directory.
_PUBLISH = """
set -e
# Android shells can close nonstandard descriptors when launching flock.
# This script receives its arguments via argv, so stdin can hold the lock.
exec 0<>/data/local/tmp/edgeshare-transfer.lock
flock -x 0
temp=$1
base=$2
suffix=$3
dest=$base$suffix
i=0
while [ -e "$dest" ] || [ -L "$dest" ]; do
    i=$((i + 1))
    dest="$base ($i)$suffix"
done
mv -n "$temp" "$dest"
[ ! -e "$temp" ] || exit 1
printf '%s' "$dest"
"""


def send_file(serial, path, tablet_input_state=lambda: None):
    """Send one file in the background worker and return its final Android path."""
    path = Path(path).absolute()
    if not path.is_file():
        raise ValueError(f"Expected a local file: {path}")
    # Android's shared storage accepts FAT-compatible names.
    name = re.sub(r'[\x00-\x1f\x7f<>:"/\\|?*\ud800-\udfff]', "_", path.name).rstrip(" .") or "_"
    stem, suffix = os.path.splitext(name)
    temp = f"{DESTINATION}/.edgeshare-{uuid4().hex}.part"
    _adb(serial, "shell", shlex.join(["mkdir", "-p", DESTINATION]))
    try:
        _upload(serial, path, temp, tablet_input_state)
        publish = ["sh", "-c", _PUBLISH, "edgeshare", temp, f"{DESTINATION}/{stem}", suffix]
        destination = _adb(serial, "shell", shlex.join(publish))
    except (OSError, KeyboardInterrupt):
        try:
            _adb(serial, "shell", shlex.join(["rm", "-f", temp]))
        except OSError:
            pass  # A disconnected device can keep a hidden partial upload.
        raise

    mime = mimetypes.guess_type(name)[0] or ""
    if mime.startswith(("image/", "video/")):
        # Scan the published filename, including any collision suffix.
        uri = Path(destination).as_uri()
        try:
            _adb(serial, "shell", shlex.join(["am", "broadcast", "--user", "current", "-a",
                 "android.intent.action.MEDIA_SCANNER_SCAN_FILE", "-d", uri]))
        except OSError as error:
            print(f"edgeshare: file saved, but media scan request failed: {error}", file=sys.stderr)
    return destination

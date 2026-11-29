"""azos-phone-remote: pair a phone with the phone remote hub.

  azos-phone-remote pair    print a one-time pairing link and QR code
"""

import json
import os
import socket
import subprocess
import sys

SOCKET = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"),
                      "azos-phone-remote", "hub.sock")
QRENCODE = "@qrencode@"


def talk(msg, reply):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(2)
        s.connect(SOCKET)
        s.sendall((json.dumps(msg) + "\n").encode())
        if reply:
            return json.loads(s.makefile("r", encoding="utf-8").readline())


def pair():
    try:
        answer = talk({"type": "pair"}, True)
    except (OSError, ValueError):
        sys.exit("The hub is not running: systemctl --user start azos-phone-remote")
    urls = answer["urls"]
    print(f"Open on the phone within {answer['minutes']} minutes "
          f"(code {answer['code']}):\n")
    for url in urls:
        print("  " + url)
    print("\nThe certificate is self-signed: accept the browser's warning once.\n",
          flush=True)
    if urls:
        subprocess.run([QRENCODE, "-t", "ansiutf8", urls[0]])


def main():
    args = sys.argv[1:]
    if args == ["pair"]:
        pair()
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Merge measurements into a JSON file: record.py FILE key=value ...

A value is JSON when it parses (numbers, true, false, null), else text. Three prefixes compute the value:
size:PATH (bytes of a file or of every file under a folder, null when missing), words:A B C (a list) and
portfree:N (true when nothing accepts a connection on 127.0.0.1:N).
"""
import json
import os
import socket
import sys


def size(path):
    if os.path.isfile(path):
        return os.path.getsize(path)
    if not os.path.isdir(path):
        return None
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            p = os.path.join(root, name)
            if not os.path.islink(p):
                total += os.path.getsize(p)
    return total


def port_free(port):
    with socket.socket() as s:
        s.settimeout(2)
        return s.connect_ex(("127.0.0.1", int(port))) != 0


def value(text):
    if text.startswith("size:"):
        return size(text[5:])
    if text.startswith("words:"):
        return text[6:].split()
    if text.startswith("portfree:"):
        return port_free(text[9:])
    try:
        return json.loads(text)
    except ValueError:
        return text


def main(argv):
    path, pairs = argv[1], argv[2:]
    data = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    for pair in pairs:
        key, _, text = pair.partition("=")
        data[key] = value(text.strip())
        print(f"{key} = {json.dumps(data[key])}")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, sort_keys=True)
        f.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

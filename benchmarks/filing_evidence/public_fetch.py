#!/usr/bin/env python3
"""Fetch the preselected CUAD public exhibits and verify their recorded hashes.

CUAD by The Atticus Project is licensed CC BY 4.0: https://www.atticusprojectai.org/cuad/
Source revision: a3c393f5d103fd0c516374e4fdff676c8176dcb1.
Usage: python public_fetch.py MANIFEST DESTINATION
"""
import concurrent.futures
import hashlib
import json
import sys
from pathlib import Path
from urllib.request import urlopen


def fetch(row, destination):
    path = destination / row['file']
    if not path.exists():
        with urlopen(row['source_url'], timeout=120) as response:
            data = response.read()
        if hashlib.sha256(data).hexdigest() != row['sha256']:
            raise ValueError(f"SHA-256 mismatch for {row['file']}")
        path.write_bytes(data)
    elif hashlib.sha256(path.read_bytes()).hexdigest() != row['sha256']:
        raise ValueError(f"SHA-256 mismatch for existing {path}")


def main():
    rows = json.loads(Path(sys.argv[1]).read_text())
    destination = Path(sys.argv[2])
    destination.mkdir(parents=True, exist_ok=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda row: fetch(row, destination), rows))


if __name__ == '__main__':
    main()

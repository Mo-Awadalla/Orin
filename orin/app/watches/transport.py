import http.client
import json
import subprocess
import sys


REQUEST_SECONDS = 25
MAX_RESPONSE_BYTES = 32_768


def post(scheme: str, host: str, port: int | None, path: str, api_key: str, payload: bytes) -> bytes:
    # A socket timeout alone cannot bound DNS or a response that drips bytes.
    options = json.dumps([scheme, host, port, path, api_key]).encode("utf-8")
    result = subprocess.run(
        [sys.executable, "-I", __file__], input=options + b"\n" + payload,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=REQUEST_SECONDS, check=True,
    )
    return result.stdout


def _request(scheme: str, host: str, port: int | None, path: str, api_key: str, payload: bytes) -> bytes:
    connection_type = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
    connection = connection_type(host, port, timeout=REQUEST_SECONDS)
    try:
        connection.request("POST", path, payload, {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        })
        with connection.getresponse() as response:
            if response.status != 200 or (response.length is not None and response.length > MAX_RESPONSE_BYTES):
                raise ValueError
            body = response.read(MAX_RESPONSE_BYTES + 1)
            if len(body) > MAX_RESPONSE_BYTES or response.length not in (None, 0):
                raise ValueError
            return body
    finally:
        connection.close()


if __name__ == "__main__":
    try:
        options = json.loads(sys.stdin.buffer.readline())
        sys.stdout.buffer.write(_request(*options, sys.stdin.buffer.read()))
    except (OSError, ValueError, http.client.HTTPException):
        sys.exit(1)

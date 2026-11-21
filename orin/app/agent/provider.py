import http.client
import ipaddress
import json
import os
import signal
import subprocess
import sys
from dataclasses import dataclass, field
from urllib.parse import urlsplit


REQUEST_SECONDS = 25
MAX_RESPONSE_BYTES = 32_768


class ProviderError(Exception):
    pass


@dataclass(frozen=True)
class Provider:
    model: str
    api_key: str = field(repr=False)
    scheme: str
    host: str
    port: int | None
    path: str

    @classmethod
    def from_environment(cls):
        names = ("ORIN_AGENT_MODEL", "ORIN_AGENT_API_KEY", "ORIN_AGENT_BASE_URL")
        model, key, base = values = [os.environ.get(name, "").strip() for name in names]
        if missing := [name for name, value in zip(names, values) if not value]:
            raise ValueError(f"Set {', '.join(missing)} before starting the agent worker.")
        if len(model) > 200 or any(ord(char) < 32 or "\ud800" <= char <= "\udfff" for char in model):
            raise ValueError("Invalid ORIN_AGENT_MODEL.")
        if len(key) > 4096 or not all(33 <= ord(char) <= 126 for char in key):
            raise ValueError("Invalid ORIN_AGENT_API_KEY.")

        error = "ORIN_AGENT_BASE_URL must be an HTTPS base URL or an explicit loopback HTTP base URL."
        if len(base) > 2048 or any(ord(char) < 33 or ord(char) > 126 or char in "\\?#" for char in base):
            raise ValueError(error)
        try:
            url = urlsplit(base)
            host, port = url.hostname, url.port
        except ValueError:
            raise ValueError(error) from None
        if not host or port == 0 or url.username is not None or url.password is not None:
            raise ValueError(error)
        if url.scheme != "https" and not (url.scheme == "http" and _is_loopback(host)):
            raise ValueError(error)
        return cls(model, key, url.scheme, host, port, f"{url.path.rstrip('/')}/chat/completions")

    def complete(self, payload: bytes) -> bytes:
        # The child deadline bounds DNS, TLS, and drip responses, not only socket inactivity.
        options = json.dumps([self.scheme, self.host, self.port, self.path, self.api_key]).encode("utf-8")
        try:
            return subprocess.run(
                [sys.executable, "-I", __file__], input=options + b"\n" + payload,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=REQUEST_SECONDS, check=True,
            ).stdout
        except (OSError, subprocess.SubprocessError):
            raise ProviderError("Provider request failed") from None


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _post(scheme: str, host: str, port: int | None, path: str, api_key: str, payload: bytes) -> bytes:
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
                raise ValueError("Unexpected provider response")
            body = response.read(MAX_RESPONSE_BYTES + 1)
            if len(body) > MAX_RESPONSE_BYTES or response.length not in (None, 0):
                raise ValueError("Invalid response length")
            return body
    finally:
        connection.close()


if __name__ == "__main__":
    if hasattr(signal, "alarm"):
        signal.alarm(REQUEST_SECONDS)
    try:
        options = json.loads(sys.stdin.buffer.readline())
        sys.stdout.buffer.write(_post(*options, sys.stdin.buffer.read()))
    except (OSError, ValueError, http.client.HTTPException):
        sys.exit(1)

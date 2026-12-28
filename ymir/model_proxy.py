"""Ephemeral CONNECT tunnel for a single text-only driver invocation."""
import select
import socket
import socketserver
import threading
from contextlib import contextmanager


class Tunnel(socketserver.BaseRequestHandler):
    def handle(self):
        client = self.request
        client.settimeout(10)
        try:
            header = bytearray()
            while len(header) < 8192 and not header.endswith(b"\r\n\r\n"):
                chunk = client.recv(1024)
                if not chunk:
                    return
                header.extend(chunk)
            if (not header.endswith(b"\r\n\r\n") or len(header) > 8192 or
                    header.split(b"\r\n", 1)[0] not in (
                        b"CONNECT api.anthropic.com:443 HTTP/1.1",
                        b"CONNECT api.anthropic.com:443 HTTP/1.0")):
                client.sendall(b"HTTP/1.1 403 Forbidden\r\n\r\n")
                return
            with socket.create_connection(("api.anthropic.com", 443), timeout=10) as upstream:
                client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                while not self.server.done.is_set():
                    for src in select.select([client, upstream], [], [], 0.25)[0]:
                        data = src.recv(65536)
                        if not data:
                            return
                        (client if src is upstream else upstream).sendall(data)
        except OSError:
            return


@contextmanager
def tunnel():
    with socketserver.ThreadingTCPServer(("127.0.0.1", 0), Tunnel) as server:
        server.done = threading.Event()
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield server.server_address[1]
        finally:
            server.done.set()
            server.shutdown()
            thread.join()

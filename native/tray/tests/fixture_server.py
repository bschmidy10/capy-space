"""Publish only the ephemeral port bound by this synthetic service process."""
from http.server import HTTPServer
from pathlib import Path


class PublishedHTTPServer(HTTPServer):
    def server_activate(self):
        super().server_activate()
        port = Path("socket-port.tmp")
        port.write_text(str(self.server_port), encoding="ascii")
        port.replace("socket-port")

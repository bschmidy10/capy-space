"""HTTP access to the Capy hub from desktop helpers."""
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


_direct = build_opener(ProxyHandler({}), _NoRedirect())


def open_request(request, *, timeout):
    url = urlsplit(request.full_url)
    if url.scheme != "http" or url.hostname != "127.0.0.1" or url.username is not None or url.password is not None:
        raise ValueError("Capy hub IPC requires a numeric loopback address.")
    return _direct.open(request, timeout=timeout)

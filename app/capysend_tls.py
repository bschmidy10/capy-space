"""LocalSend certificate identity and mutual TLS using OpenSSL 3.

The stdlib TLS client presents this identity. The server uses the public OpenSSL
ABI (the cryptography binding on macOS) because ssl.CERT_REQUIRED alone
rejects independently self-signed peers.
The handshake proves possession. The application authorizes the observed leaf
fingerprint in the hub and binds each upload token to that same certificate.
"""
import ctypes.util
import hashlib
import io
import os
from pathlib import Path
import secrets
import select
import ssl
import sys
import tempfile
import time
from functools import lru_cache

from cffi import FFI


@lru_cache(maxsize=1)
def _library():
    if sys.platform == "darwin":
        # Apple's libcrypto.dylib is a compatibility stub that can abort the process.
        # Both the signed app and the source installer already ship cryptography.
        from cryptography.hazmat.bindings.openssl.binding import Binding
        binding = Binding()
        return binding.ffi, binding.lib, binding.lib

    ffi = FFI()
    ffi.cdef("""
        typedef ... BIO; typedef ... EVP_PKEY; typedef ... EVP_MD;
        typedef ... X509; typedef ... X509_NAME; typedef ... ASN1_TIME;
        typedef ... ASN1_INTEGER; typedef ... SSL_CTX; typedef ... SSL;
        typedef ... SSL_METHOD; typedef ... BIO_METHOD;
        typedef ... X509_STORE_CTX;
        EVP_PKEY *EVP_PKEY_Q_keygen(void *, const char *, const char *, ...);
        void EVP_PKEY_free(EVP_PKEY *); const EVP_MD *EVP_sha256(void);
        X509 *X509_new(void); void X509_free(X509 *);
        int X509_set_version(X509 *, long); ASN1_INTEGER *X509_get_serialNumber(X509 *);
        int ASN1_INTEGER_set(ASN1_INTEGER *, long);
        ASN1_TIME *X509_getm_notBefore(X509 *); ASN1_TIME *X509_getm_notAfter(X509 *);
        ASN1_TIME *X509_gmtime_adj(ASN1_TIME *, long);
        X509_NAME *X509_get_subject_name(const X509 *);
        int X509_NAME_add_entry_by_txt(X509_NAME *, const char *, int,
                                       const unsigned char *, int, int, int);
        int X509_set_issuer_name(X509 *, const X509_NAME *);
        int X509_set_pubkey(X509 *, EVP_PKEY *);
        int X509_sign(X509 *, EVP_PKEY *, const EVP_MD *);
        const BIO_METHOD *BIO_s_mem(void); BIO *BIO_new(const BIO_METHOD *);
        int BIO_free(BIO *); size_t BIO_ctrl_pending(BIO *); int BIO_read(BIO *, void *, int);
        int PEM_write_bio_PrivateKey(BIO *, EVP_PKEY *, void *, void *, int, void *, void *);
        int PEM_write_bio_X509(BIO *, X509 *);
        const SSL_METHOD *TLS_server_method(void); SSL_CTX *SSL_CTX_new(const SSL_METHOD *);
        void SSL_CTX_free(SSL_CTX *); long SSL_CTX_ctrl(SSL_CTX *, int, long, void *);
        int SSL_CTX_use_certificate_chain_file(SSL_CTX *, const char *);
        int SSL_CTX_use_PrivateKey_file(SSL_CTX *, const char *, int);
        int SSL_CTX_check_private_key(const SSL_CTX *);
        void SSL_CTX_set_verify(SSL_CTX *, int, int (*)(int, X509_STORE_CTX *));
        SSL *SSL_new(SSL_CTX *); void SSL_free(SSL *); int SSL_set_fd(SSL *, int);
        int SSL_accept(SSL *); int SSL_get_error(const SSL *, int);
        X509 *SSL_get0_peer_certificate(const SSL *);
        int X509_digest(const X509 *, const EVP_MD *, unsigned char *, unsigned int *);
        int SSL_peek(SSL *, void *, int);
        int SSL_read(SSL *, void *, int); int SSL_write(SSL *, const void *, int);
        int SSL_shutdown(SSL *); void ERR_clear_error(void);
    """)
    def dll(name):
        if os.name == "nt":
            files = list((Path(sys.base_prefix) / "DLLs").glob("lib" + name + "-3*.dll"))
            if len(files) != 1:
                raise ValueError("Capy Send needs the OpenSSL 3 libraries bundled with Python.")
            return ffi.dlopen(str(files[0]))
        return ffi.dlopen(ctypes.util.find_library(name) or "lib" + name + ".so.3")

    return ffi, dll("crypto"), dll("ssl")


def _require(value):
    if not value:
        raise ValueError("Capy Send could not initialize its TLS identity.")
    return value


def _new_identity():
    if sys.platform == "darwin":
        from datetime import datetime, timedelta, timezone
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa

        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "Capy Send")])
        now = datetime.now(timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=1))
                .not_valid_after(now + timedelta(days=3650)).sign(key, hashes.SHA256()))
        return cert.public_bytes(serialization.Encoding.PEM) + key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())

    f, c, _ = _library()
    key = f.gc(_require(c.EVP_PKEY_Q_keygen(f.NULL, f.NULL, b"RSA", f.cast("size_t", 2048))), c.EVP_PKEY_free)
    cert = f.gc(_require(c.X509_new()), c.X509_free)
    _require(c.X509_set_version(cert, 2))
    _require(c.ASN1_INTEGER_set(c.X509_get_serialNumber(cert), secrets.randbelow(2**30) + 1))
    _require(c.X509_gmtime_adj(c.X509_getm_notBefore(cert), -86400))
    _require(c.X509_gmtime_adj(c.X509_getm_notAfter(cert), 10 * 365 * 86400))
    name = c.X509_get_subject_name(cert)
    _require(c.X509_NAME_add_entry_by_txt(name, b"CN", 0x1001, b"Capy Send", -1, -1, 0))
    _require(c.X509_set_issuer_name(cert, name))
    _require(c.X509_set_pubkey(cert, key))
    _require(c.X509_sign(cert, key, c.EVP_sha256()))
    bio = f.gc(_require(c.BIO_new(c.BIO_s_mem())), c.BIO_free)
    _require(c.PEM_write_bio_X509(bio, cert))
    _require(c.PEM_write_bio_PrivateKey(bio, key, f.NULL, f.NULL, 0, f.NULL, f.NULL))
    size = c.BIO_ctrl_pending(bio)
    buf = f.new("char[]", size)
    _require(c.BIO_read(bio, buf, size) == size)
    return bytes(f.buffer(buf, size))


def identity(directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / "identity.pem"
    if not path.exists():
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as pending:
            tmp = Path(pending.name)
            try:
                pending.write(_new_identity())
                pending.close()
                os.link(tmp, path)
            except FileExistsError:
                pass
            finally:
                pending.close()
                tmp.unlink(missing_ok=True)
    pem = path.read_text("ascii").split("-----END CERTIFICATE-----", 1)[0] + "-----END CERTIFICATE-----"
    fingerprint = hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest()
    client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    client.minimum_version = ssl.TLSVersion.TLSv1_2
    client.check_hostname = False
    client.verify_mode = ssl.CERT_NONE  # The client compares DER SHA-256 before each request.
    client.load_cert_chain(path)
    return path, fingerprint, client


class ServerTLS:
    def __init__(self, path):
        f, _, lib = _library()
        self.context = f.gc(_require(lib.SSL_CTX_new(lib.TLS_server_method())), lib.SSL_CTX_free)
        # SSL_CTRL_SET_MIN_PROTO_VERSION, TLS1_2_VERSION, SSL_FILETYPE_PEM.
        if sys.platform == "darwin":
            _require(lib.SSL_CTX_set_min_proto_version(self.context, 0x0303))
        else:
            _require(lib.SSL_CTX_ctrl(self.context, 123, 0x0303, f.NULL))
        _require(lib.SSL_CTX_use_certificate_chain_file(self.context, os.fsencode(path)))
        _require(lib.SSL_CTX_use_PrivateKey_file(self.context, os.fsencode(path), 1))
        _require(lib.SSL_CTX_check_private_key(self.context))
        self.verify = f.callback("int(int, X509_STORE_CTX *)", lambda ok, store: 1)
        lib.SSL_CTX_set_verify(self.context, 3, self.verify)  # PEER | FAIL_IF_NO_PEER_CERT

    def accept(self, sock, interrupted):
        return TLSStream(self, sock, interrupted)


class TLSStream(io.RawIOBase):
    """Blocking file-like facade around a nonblocking native TLS socket."""
    def __init__(self, server, sock, interrupted):
        self.interrupted = interrupted
        self.ffi, self.crypto, self.lib = _library()
        self.raw = sock
        self.server = server
        self.ssl = self.ffi.gc(_require(self.lib.SSL_new(server.context)), self.lib.SSL_free)
        sock.setblocking(False)
        _require(self.lib.SSL_set_fd(self.ssl, sock.fileno()))
        if sys.platform == "darwin":
            self.lib.SSL_set_accept_state(self.ssl)
            self._call(self.lib.SSL_do_handshake, timeout=5)
            cert = self.ffi.gc(_require(self.lib.SSL_get_peer_certificate(self.ssl)), self.crypto.X509_free)
            sha256 = _require(self.crypto.EVP_get_digestbyname(b"sha256"))
        else:
            self._call(self.lib.SSL_accept, timeout=5)
            cert = _require(self.lib.SSL_get0_peer_certificate(self.ssl))
            sha256 = self.crypto.EVP_sha256()
        digest = self.ffi.new("unsigned char[32]")
        length = self.ffi.new("unsigned int *")
        _require(self.crypto.X509_digest(cert, sha256, digest, length))
        _require(length[0] == 32)
        self.pin = bytes(self.ffi.buffer(digest)).hex()

    def _call(self, operation, *args, timeout=15, eof=False):
        deadline = time.monotonic() + timeout
        while True:
            if self.interrupted.is_set():
                raise ConnectionAbortedError("Transfer interrupted.")
            self.crypto.ERR_clear_error()
            count = operation(self.ssl, *args)
            if count > 0:
                return count
            error = self.lib.SSL_get_error(self.ssl, count)
            if eof and error == 6:  # SSL_ERROR_ZERO_RETURN
                return 0
            if error not in (2, 3):  # WANT_READ, WANT_WRITE
                raise ConnectionError("TLS connection closed.")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("TLS peer timed out.")
            select.select([self.raw] if error == 2 else [], [self.raw] if error == 3 else [], [], min(remaining, 0.25))

    def readable(self):
        return True

    def readinto(self, buf):
        return self._call(self.lib.SSL_read, self.ffi.from_buffer(buf), len(buf), eof=True)

    def peer_disconnected(self):
        # prepare-upload has consumed the complete request. While it waits for
        # the hub, detect a withdrawn offer without consuming another message.
        if self.interrupted.is_set():
            return True
        if not select.select([self.raw], [], [], 0)[0]:
            return False
        self.crypto.ERR_clear_error()
        count = self.lib.SSL_peek(self.ssl, self.ffi.new("char[1]"), 1)
        return count <= 0 and self.lib.SSL_get_error(self.ssl, count) not in (2, 3)

    def sendall(self, data):
        view = memoryview(data)
        while view:
            sent = self._call(self.lib.SSL_write, self.ffi.from_buffer(view), len(view))
            view = view[sent:]

    def makefile(self, mode, buffering=-1):
        return io.BufferedReader(self)

    def finish_tls(self):
        self.lib.SSL_shutdown(self.ssl)


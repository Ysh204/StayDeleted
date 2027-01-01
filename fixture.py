"""A local, synthetic OpenAI-compatible service. No tunnel to external hosts."""
import datetime as dt
import ipaddress
import json
import secrets
import ssl
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

MODEL = "gpt-4o"
PROMPT = "Reply to this connectivity check with one line of text. No tools."
HOST = "model.invalid"


def make_chain(folder, name):
    ca_key, site_key = [ec.generate_private_key(ec.SECP256R1()) for _ in range(2)]
    now = dt.datetime.now(dt.timezone.utc)
    ca_dn = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Temporary test " + name)])

    def cert(subject, key, is_ca):
        b = (x509.CertificateBuilder().issuer_name(ca_dn).subject_name(subject)
             .serial_number(x509.random_serial_number()).public_key(key.public_key())
             .not_valid_before(now - dt.timedelta(minutes=5))
             .not_valid_after(now + dt.timedelta(days=1))
             .add_extension(x509.BasicConstraints(ca=is_ca, path_length=None), critical=True)
             .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False,
                              key_encipherment=False, data_encipherment=False, key_agreement=False,
                              key_cert_sign=is_ca, crl_sign=is_ca, encipher_only=False,
                              decipher_only=False), critical=True)
             .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
             .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), False))
        if not is_ca:
            b = b.add_extension(x509.SubjectAlternativeName([
                x509.DNSName(HOST), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))
            ]), False).add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False)
        return b.sign(ca_key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM)

    root = folder / (name + "-ca.pem")
    root.write_bytes(cert(ca_dn, ca_key, True))
    chain = folder / (name + "-site.pem")
    chain.write_bytes(cert(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, HOST)]), site_key, False))
    key = folder / (name + "-site.key")
    key.write_bytes(site_key.private_bytes(serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(chain, key)
    key.unlink()
    return root, server


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    tunneled = False

    def log_message(self, *args):
        pass

    def do_CONNECT(self):
        self.close_connection = True
        if self.path.lower() != HOST + ":443" or self.tunneled or self.server.direct:
            self.send_error(403)
            return
        self.server.note("connect")
        self.send_response_only(200, "Connection Established")
        self.end_headers()
        self.wfile.flush()
        self.connection.settimeout(10)
        try:
            sock = self.server.tls.wrap_socket(self.connection, server_side=True)
        except ssl.SSLError as error:
            self.server.note("tls:" + str(error.reason))
            return
        self.server.note("tls_ok")
        with sock:
            self.tunneled = True
            original = self.request, self.rfile, self.wfile
            self.connection = self.request = sock
            self.rfile = sock.makefile("rb")
            self.wfile = sock.makefile("wb")
            try:
                self.handle_one_request()
            finally:
                self.wfile.close()
                self.rfile.close()
                self.request, self.rfile, self.wfile = original
                self.connection = self.request
                self.close_connection = True

    def reply(self, body, mime="application/json"):
        data = (body if isinstance(body, str) else json.dumps(body)).encode()
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)
        self.wfile.flush()
        self.close_connection = True

    def do_GET(self):
        if self.path.split("?")[0].endswith("/models") and self.server.direct != self.tunneled:
            self.reply({"object":"list","data":[{"id":MODEL,"object":"model","owned_by":"fixture"}]})
        else:
            self.send_error(404)

    def do_POST(self):
        if self.server.direct == self.tunneled or self.path not in ("/v1/chat/completions","/chat/completions"):
            self.server.note("other_post")
            return self.send_error(404)
        length = int(self.headers.get("Content-Length","0"))
        if not 0 < length <= 4_000_000:
            return self.send_error(400)
        body = json.loads(self.rfile.read(length))
        if PROMPT not in json.dumps(body.get("messages")):
            self.server.note("auxiliary")
            return self.send_error(400)
        self.server.note("chat")
        base = dict(id="chatcmpl-local",created=int(time.time()),model=MODEL)
        answer = dict(role="assistant", content=self.server.receipt)
        usage = dict(prompt_tokens=20, completion_tokens=12, total_tokens=32)
        if body.get("stream"):
            def event(delta, reason=None):
                packet = dict(base, object="chat.completion.chunk", choices=[
                    dict(index=0, delta=delta, finish_reason=reason)])
                if reason:
                    packet["usage"] = usage
                return "data: " + json.dumps(packet) + "\n\n"
            self.reply(event({"role":"assistant"}) + event({"content":answer["content"]})
                       + event({}, "stop") + "data: [DONE]\n\n", "text/event-stream")
        else:
            self.reply(dict(base, object="chat.completion", usage=usage, choices=[
                dict(index=0,message=answer,finish_reason="stop")]))
        self.server.note("replied")


class Server(ThreadingHTTPServer):
    def note(self, event):
        self.events.append(event)

    def handle_error(self, request, client_address):
        self.note("disconnected")

    def get_request(self):
        s, addr = super().get_request()
        s.settimeout(12)
        return s, addr


@contextmanager
def serve(direct, tls):
    with Server(("127.0.0.1", 0), Handler) as server:
        server.events = []
        server.direct = direct
        server.receipt = "LAB" + secrets.token_hex(10)
        server.tls = tls
        server.address = "http://127.0.0.1:" + str(server.server_port)
        server.base = server.address if direct else "https://" + HOST
        thread = threading.Thread(target=server.serve_forever, args=(0.1,), daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()

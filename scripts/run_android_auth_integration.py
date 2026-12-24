#!/usr/bin/env python3
"""Run the Android <-> Django authentication integration suite over HTTPS.

Starts a temporary Django WSGI server with a throwaway SQLite database seeded with
student, staff (APPROVE_REQUEST), and admin accounts, then runs the JVM
AuthIntegrationTest against it. The certificate is generated only for the test run.
"""
from __future__ import annotations

import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from socketserver import ThreadingMixIn
from wsgiref.simple_server import ServerHandler, WSGIRequestHandler, WSGIServer

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
ANDROID = ROOT / "android"
PYTHON = ROOT / ".venv" / "bin" / "python"
PASSWORD = "valid-password-123"


class QuietHandler(WSGIRequestHandler):
    """HTTP/1.1 handler supporting keep-alive connections (wsgiref handles one request)."""

    protocol_version = "HTTP/1.1"

    def handle(self):
        while True:
            self.close_connection = True
            self.raw_requestline = self.rfile.readline(65537)
            if not self.raw_requestline:
                return
            if len(self.raw_requestline) > 65536:
                self.requestline = ""
                self.request_version = ""
                self.command = ""
                self.send_error(414)
                return
            if not self.parse_request():
                return
            handler = ServerHandler(
                self.rfile, self.wfile, self.get_stderr(), self.get_environ(),
                multithread=False,
            )
            handler.request_handler = self
            handler.run(self.server.get_app())
            self.wfile.flush()
            if self.close_connection:
                return

    def log_message(self, format, *args):  # noqa: A003
        pass


class ThreadingWSGIServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True
    allow_reuse_address = True


def backend_env(db_path: Path) -> dict[str, str]:
    env = os.environ.copy()
    env.update({
        "DJANGO_SETTINGS_MODULE": "config.settings.dev",
        "DJANGO_SECRET_KEY": "android-integration-test-secret-key",
        "MFA_ENCRYPTION_KEY": "android-integration-test-mfa-key-32-bytes-min",
        "DJANGO_SQLITE_PATH": str(db_path),
        "DJANGO_ALLOWED_HOSTS": "127.0.0.1,localhost",
    })
    return env


def generate_certificate(workdir: Path) -> tuple[Path, Path]:
    cert = workdir / "cert.pem"
    key = workdir / "key.pem"
    subprocess.run([
        "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
        "-keyout", str(key), "-out", str(cert), "-days", "1",
        "-subj", "/CN=127.0.0.1",
        "-addext", "subjectAltName=IP:127.0.0.1",
    ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return cert, key


def seed_database(env: dict[str, str]) -> None:
    subprocess.run([str(PYTHON), "manage.py", "migrate", "--noinput"],
                   cwd=BACKEND, env=env, check=True)
    seed = (
        "from apps.accounts.models import Account, StaffPermission\n"
        "from apps.accounts.constants import ROLE_ADMIN, ROLE_STAFF, ROLE_STUDENT\n"
        f"password = {PASSWORD!r}\n"
        "student = Account.objects.create_user(username='student', full_name='Student One', "
        "email='student@example.edu', role=ROLE_STUDENT, password=password)\n"
        "staff = Account.objects.create_user(username='staff', full_name='Staff One', "
        "role=ROLE_STAFF, password=password)\n"
        "admin = Account.objects.create_user(username='admin', full_name='Admin One', "
        "role=ROLE_ADMIN, password=password)\n"
        "StaffPermission.objects.create(account=staff, permission_code='APPROVE_REQUEST', "
        "granted_by=admin)\n"
        "print('seeded', Account.objects.count())\n"
    )
    subprocess.run([str(PYTHON), "manage.py", "shell", "-c", seed],
                   cwd=BACKEND, env=env, check=True)


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def main() -> int:
    workdir = Path(tempfile.mkdtemp(prefix="borrowing-auth-it-"))
    server = None
    try:
        env = backend_env(workdir / "it.sqlite3")
        cert, key = generate_certificate(workdir)
        seed_database(env)

        os.environ.update(env)
        sys.path.insert(0, str(BACKEND))
        os.chdir(BACKEND)
        import django
        django.setup()
        from django.core.wsgi import get_wsgi_application

        application = get_wsgi_application()
        port = free_port()
        server = ThreadingWSGIServer(("127.0.0.1", port), QuietHandler)
        server.set_app(application)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(certfile=str(cert), keyfile=str(key))
        server.socket = context.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        gradle_env = os.environ.copy()
        gradle_env["BORROWING_IT_BASE_URL"] = f"https://127.0.0.1:{port}/"
        gradle_env["BORROWING_IT_CA_CERT"] = str(cert)
        command = [
            str(ANDROID / "gradlew"), ":app:testDebugUnitTest",
            "--tests", "com.department.borrowing.integration.AuthIntegrationTest",
            "--offline", "--no-daemon", "--console=plain",
        ]
        completed = subprocess.run(command, cwd=ANDROID, env=gradle_env)
        return completed.returncode
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()
        shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    if Path(sys.prefix).resolve() != (ROOT / ".venv").resolve() and PYTHON.exists():
        os.execv(str(PYTHON), [str(PYTHON), *sys.argv])
    raise SystemExit(main())

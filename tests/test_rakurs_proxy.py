"""Static guardrails for production RAKURS HTTPS and public static delivery."""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "deploy" / "rakurs"


class RakursProxyTest(unittest.TestCase):
    def test_http_acme_and_redirect(self):
        s = (ROOT / "nginx-http.conf.template").read_text()
        self.assertIn("rakurs.zakryttya.org.ua www.rakurs.zakryttya.org.ua", s)
        self.assertIn("acme-challenge", s)
        self.assertIn("https://rakurs.zakryttya.org.ua$request_uri", s)
        self.assertNotIn("proxy_pass", s)

    def test_https_local_upstream_and_san(self):
        for name in ("nginx-standalone.conf", "nginx-standalone-static.conf"):
            with self.subTest(name=name):
                s = (ROOT / "standalone" / name).read_text()
                self.assertIn("proxy_pass http://127.0.0.1:8765;", s)
                self.assertIn("server_name www.rakurs.zakryttya.org.ua;", s)
                self.assertIn("ssl_certificate_key", s)
                self.assertIn("proxy_set_header X-Forwarded-For $remote_addr;", s)
                self.assertIn("proxy_set_header X-Forwarded-Proto https;", s)
                self.assertIn('add_header Strict-Transport-Security "max-age=31536000" always;', s)
                self.assertNotIn("$proxy_add_x_forwarded_for", s)
                self.assertNotIn(":8123", s)

    def test_public_static_directory_is_separate(self):
        s = (ROOT / "standalone/nginx-standalone-static.conf").read_text()
        self.assertIn("alias /var/www/rakurs-static/;", s)
        self.assertNotIn("alias /opt/rakurs", s)
        self.assertIn("autoindex off;", s)
        self.assertIn("limit_except GET", s)
        self.assertIn("client_max_body_size", s)

    def test_maintenance_is_independent(self):
        s = (ROOT / "standalone/nginx-maintenance.conf").read_text()
        self.assertIn("return 503", s)
        self.assertIn("RAKURS_MAINTENANCE_UPGRADING", s)
        self.assertIn('Cache-Control "no-store"', s)
        self.assertNotIn("proxy_pass", s)

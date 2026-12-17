import unittest
from urllib.parse import unquote, urlsplit

try:
    from urllib3.util import parse_url  # the parser requests uses for proxy URLs
except ImportError:  # urllib3 is not part of the minimal Linux test setup
    parse_url = None

from core.config.enums import ProxyType
from core.utils.proxy import ProxyConfig, ProxyManager


class ProxyCredentialsTests(unittest.TestCase):
    def proxy_url(self, **settings):
        manager = ProxyManager()
        manager.configure(ProxyConfig(enable=True, host='proxy.example', port='8080', **settings))
        return manager.proxies['https']

    def assert_parts(self, url, scheme, user, password):
        parts = urlsplit(url)
        self.assertEqual(parts.scheme, scheme)
        self.assertEqual((parts.hostname, parts.port), ('proxy.example', 8080))
        # requests unquotes proxy credentials (requests.utils.get_auth_from_url)
        self.assertEqual((unquote(parts.username), unquote(parts.password)), (user, password))
        if parse_url is not None:
            parsed = parse_url(url)
            self.assertEqual((parsed.scheme, parsed.host, parsed.port), (scheme, 'proxy.example', 8080))
            self.assertEqual(tuple(map(unquote, parsed.auth.split(':', 1))), (user, password))

    def test_plain_credentials_are_unchanged(self):
        url = self.proxy_url(use_credentials=True, user='alice', password='secret')
        self.assertEqual(url, 'http://alice:secret@proxy.example:8080')

    def test_reserved_characters_in_password_keep_host_and_port(self):
        password = 'p@ss:w/rd#1?%'
        url = self.proxy_url(use_credentials=True, user='alice', password=password)
        self.assert_parts(url, 'http', 'alice', password)

    def test_reserved_characters_in_socks5_user(self):
        url = self.proxy_url(type=ProxyType.SOCKS5, use_credentials=True, user='DOMAIN\\al@ice', password='x')
        self.assert_parts(url, 'socks5h', 'DOMAIN\\al@ice', 'x')

    def test_no_credentials(self):
        self.assertEqual(self.proxy_url(), 'http://proxy.example:8080')


if __name__ == '__main__':
    unittest.main()

import unittest
from unittest import mock

try:
    from core.utils import github_client
except ImportError as error:  # requests/dacite are not part of the minimal Linux test setup
    raise unittest.SkipTest(f'GitHub client dependencies missing: {error}')


class FakeStream:
    def __init__(self, status, body):
        self.status_code = status
        self.headers = {'content-length': str(len(body))}
        self.body = body
        self.closed = False

    def iter_content(self, block_size):
        for start in range(0, len(self.body), block_size):
            yield self.body[start:start + block_size]

    def close(self):
        self.closed = True


class GitHubDownloadStatusTests(unittest.TestCase):
    def download(self, response):
        client = github_client.GitHubClient()
        with mock.patch.object(github_client.requests, 'get', return_value=response):
            return client.download_data('https://example.invalid/asset.zip', block_size=4)

    def test_successful_download_returns_the_body(self):
        self.assertEqual(self.download(FakeStream(200, b'asset bytes')), b'asset bytes')

    def test_http_error_page_is_not_returned_as_downloaded_data(self):
        # A missing asset or manifest answers with an error page; it must not be saved as the file
        response = FakeStream(404, b'Not Found')
        with self.assertRaises(ValueError):
            self.download(response)
        self.assertTrue(response.closed)

    def test_server_error_is_reported(self):
        with self.assertRaises(ValueError):
            self.download(FakeStream(503, b'<html>unavailable</html>'))


if __name__ == '__main__':
    unittest.main()

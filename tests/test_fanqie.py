import unittest
import socket
from unittest.mock import patch

from collector import fanqie
from collector import service


class FanqieAdapterTest(unittest.TestCase):
    def test_aes128_cbc_matches_nist_vector(self):
        plain = fanqie._aes_cbc_decrypt(
            bytes.fromhex("7649abac8119b246cee98e9b12e9197d"),
            bytes.fromhex("2b7e151628aed2a6abf7158809cf4f3c"),
            bytes.fromhex("000102030405060708090a0b0c0d0e0f"),
        )
        self.assertEqual(plain, bytes.fromhex("6bc1bee22e409f96e93d7e117393172a"))

    def test_book_url_requires_explicit_page_id(self):
        self.assertTrue(fanqie.is_book_url("https://fanqienovel.com/page/123456"))
        self.assertEqual(fanqie.book_id_from_url("https://fanqienovel.com/page/123456"), "123456")
        for value in (
            "http://fanqienovel.com/page/123456",
            "https://fanqienovel.com/search?q=123456",
            "https://fanqienovel.com/page/123456?from=search",
            "https://fanqienovel.com/page/not-a-number",
            "https://user:pass@fanqienovel.com/page/123456",
        ):
            with self.subTest(value=value), self.assertRaises(fanqie.Error):
                fanqie.book_id_from_url(value)

    def test_batch_uses_post_and_bounded_public_api(self):
        client = fanqie.Client()
        calls = []

        def fake_request(host, path, params=None, body=None, web=False, limit=fanqie.MAX_RESPONSE):
            calls.append((host, path, params, body, web, limit))
            return {"data": {"item_data_list": []}}

        client._request = fake_request
        client.batch("123", ["1", "2"])
        self.assertEqual(calls[0][0], fanqie.APP_HOSTS[0])
        self.assertEqual(calls[0][1], fanqie.EP_BATCH_FULL)
        self.assertEqual(calls[0][2]["item_ids"], "1,2")
        self.assertEqual(calls[0][3], {})
        self.assertEqual(calls[0][5], fanqie.MAX_RESPONSE)

    def test_api_destination_must_resolve_to_public_address(self):
        with patch("collector.fanqie.socket.getaddrinfo", return_value=[
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))
        ]), self.assertRaises(fanqie.Error):
            fanqie._require_public_host(fanqie.APP_HOSTS[0])

    def test_adapter_is_off_by_default(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertFalse(fanqie.enabled())

    def test_collector_dispatches_allowlisted_fanqie_url_only_when_enabled(self):
        address = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
        with patch.dict("os.environ", {"COLLECTOR_ALLOWED_HOSTS": "fanqienovel.com", "COLLECTOR_ENABLE_FANQIE": "1"}), \
             patch("collector.service.socket.getaddrinfo", return_value=address), \
             patch.object(fanqie.Client, "download", return_value=b"book") as download:
            self.assertEqual(service.download("https://fanqienovel.com/page/123"), b"book")
            download.assert_called_once_with("https://fanqienovel.com/page/123")
        with patch.dict("os.environ", {"COLLECTOR_ALLOWED_HOSTS": "fanqienovel.com", "COLLECTOR_ENABLE_FANQIE": "0"}), \
             patch("collector.service.socket.getaddrinfo", return_value=address), \
             self.assertRaises(service.Error):
            service.download("https://fanqienovel.com/page/123")


if __name__ == "__main__":
    unittest.main()

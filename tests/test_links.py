import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))

import links


class Links(unittest.TestCase):
    def test_find_adds_the_scheme_and_drops_punctuation(self):
        self.assertEqual(
            links.find("Mira www.example.com, y (https://example.org/a)."),
            ["https://www.example.com", "https://example.org/a"],
        )

    def test_key_joins_variants_of_the_same_page(self):
        same = [
            "https://youtu.be/abc?si=1",
            "https://www.youtube.com/watch?v=abc&feature=share",
            "https://m.youtube.com/shorts/abc",
        ]
        self.assertEqual({links.key(u) for u in same}, {"youtube.com/watch?v=abc"})
        self.assertEqual(
            links.key("http://www.example.com/a/?utm_source=x&b=2"),
            links.key("https://example.com/a?b=2"),
        )

    def test_key_keeps_what_changes_the_page(self):
        self.assertNotEqual(
            links.key("https://example.com/?id=1"),
            links.key("https://example.com/?id=2"),
        )
        self.assertEqual(links.key("https://[broken"), "https://[broken")

    def test_group_lists_each_link_once(self):
        def share(key, ts):
            return {"key": key, "url": key, "ts": ts, "text": "", "sender": "Ana"}

        shares = [share("a", "3"), share("b", "2"), share("b", "1")]
        self.assertEqual([e["key"] for e in links.group(shares, "new")], ["a", "b"])
        self.assertEqual([e["key"] for e in links.group(shares, "old")], ["b", "a"])
        top = links.group(shares, "shared")[0]
        self.assertEqual((top["key"], len(top["shares"])), ("b", 2))


class Preview(unittest.TestCase):
    def test_only_public_addresses(self):
        for ip in ("127.0.0.1", "192.168.1.1", "10.0.0.1", "169.254.169.254", "::1"):
            info = [(2, 1, 6, "", (ip, 80))]
            with (
                mock.patch("socket.getaddrinfo", return_value=info),
                mock.patch("socket.create_connection") as connect,
            ):
                with self.assertRaises(ValueError, msg=ip):
                    links.fetch("http://example.com/", 10)
                connect.assert_not_called()

    def test_only_web_urls_on_their_own_port(self):
        for url in (
            "file:///etc/passwd",
            "ftp://example.com/",
            "http://example.com:22",
        ):
            with self.assertRaises(ValueError, msg=url):
                links.fetch(url, 10)

    def test_reads_what_the_page_says(self):
        page = (
            b"<head><title>T</title><meta property='og:site_name' content='Ejemplo'>"
            b"<meta property='article:published_time' content='2024-03-05T10:00:00Z'>"
            b"</head><p>Menu</p><p>" + b"texto " * 30 + b"</p>"
        )
        answer = ("https://example.com/", "text/html", page, "utf-8")
        with mock.patch.object(links, "fetch", return_value=answer):
            data = links.preview("https://example.com/")
        self.assertEqual(data["title"], "T")
        self.assertEqual(data["details"], ["Ejemplo", "5/3/2024"])
        self.assertEqual(data["description"], ("texto " * 30).strip())

    def test_nothing_to_show(self):
        answer = ("https://example.com/", "application/zip", b"PK", "utf-8")
        with mock.patch.object(links, "fetch", return_value=answer):
            with self.assertRaises(ValueError):
                links.preview("https://example.com/")


if __name__ == "__main__":
    unittest.main()

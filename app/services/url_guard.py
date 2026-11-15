"""Links typed into the ntfy topic are fetched by this machine; whoever guesses the topic can
type one. So a link is only fetched when its host is on the public internet: loopback, the home
network, link-local, carrier-grade NAT (100.64.0.0/10, which is also the tailnet) and other
reserved ranges are refused, for every address the name resolves to.

check() is for links handed to another program (yt-dlp); get() is requests.get with the same
check on every redirect. A name that changes its address between the check and the fetch is not
caught (yt-dlp resolves the name again itself).
"""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urljoin, urlsplit

import requests

MAX_REDIRECTS = 5


class BlockedUrl(RuntimeError):
    """The link is not an http(s) link to a public host."""


def _public(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])  # fe80::1%eth0
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped  # ::ffff:127.0.0.1
    return ip.is_global and not ip.is_multicast


def check(url: str) -> str:
    """``url`` itself when it is an http(s) link whose host resolves only to public addresses;
    raises BlockedUrl otherwise."""
    parts = urlsplit(str(url or "").strip())
    host = parts.hostname
    if parts.scheme not in ("http", "https") or not host:
        raise BlockedUrl(f"不是可以打开的网址：{str(url)[:80]}")
    try:
        found = socket.getaddrinfo(host, parts.port or (443 if parts.scheme == "https" else 80), type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as exc:
        raise BlockedUrl(f"网址的域名解析不了：{host}") from exc
    addresses = {info[4][0] for info in found}
    if not addresses or not all(_public(address) for address in addresses):
        raise BlockedUrl(f"这个网址指向本机或内网（{host}），不能打开")
    return url


def get(url: str, **kwargs) -> requests.Response:
    """requests.get for a link from outside: the host is checked first, and again at every redirect."""
    for _ in range(MAX_REDIRECTS + 1):
        response = requests.get(check(url), allow_redirects=False, **kwargs)
        target = response.headers.get("Location")
        if not response.is_redirect or not target:
            return response
        url = urljoin(url, target)
    raise BlockedUrl(f"网址跳转次数太多：{url[:80]}")

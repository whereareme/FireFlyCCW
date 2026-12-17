"""URL validation and safety checks for the built-in lightweight browser."""

from __future__ import annotations

import ipaddress
import re
import socket
import urllib.request
from urllib.parse import unquote, urlsplit

MAX_URL_LENGTH = 4096
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_LOCAL_HOSTNAMES = frozenset({"localhost", "localhost.localdomain"})
_CLOUD_METADATA_IPS = frozenset({"169.254.169.254", "100.100.100.200", "fd00:ec2::254"})
# TUN proxy Fake-IP ranges (Clash / Mihomo / sing-box) returned by local DNS for public domains.
_FAKE_IP_NETWORKS = (
    ipaddress.ip_network("198.18.0.0/15"),
    ipaddress.ip_network("fc00::/18"),
)


class BrowserSecurityError(ValueError):
    """Raised when a URL is rejected by browser navigation safety checks."""


def _unwrap_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address):
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        return ip_obj.ipv4_mapped
    return ip_obj


def _is_fake_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    unwrapped = _unwrap_ip(ip_obj)
    return any(unwrapped in net for net in _FAKE_IP_NETWORKS)


def _has_active_proxy() -> bool:
    proxies = urllib.request.getproxies()
    return bool(proxies.get("http") or proxies.get("https") or proxies.get("all"))


def _is_blocked_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address, *, allow_localhost: bool) -> bool:
    ip_obj = _unwrap_ip(ip_obj)
    if str(ip_obj) in _CLOUD_METADATA_IPS:
        return True
    if ip_obj.is_loopback:
        return not allow_localhost
    return bool(
        ip_obj.is_private
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def normalize_user_input_to_url(raw: str) -> str:
    """Turn address-bar input into an http(s) URL or a search URL."""
    text = str(raw or "").strip()
    if not text:
        return ""
    if _CONTROL_RE.search(text):
        raise BrowserSecurityError("网址包含无效控制字符。")
    lower = text.lower()
    if lower.startswith(("http://", "https://")):
        return text
    if "://" in text or lower.startswith(("javascript:", "file:", "data:", "vbscript:", "chrome:", "about:")):
        raise BrowserSecurityError("仅支持访问 http/https 网页地址。")
    if " " not in text and ("." in text or lower.startswith("localhost")):
        scheme = "http://" if lower.startswith(("localhost", "127.0.0.1")) else "https://"
        return f"{scheme}{text}"
    from urllib.parse import quote_plus

    return f"https://www.bing.com/search?q={quote_plus(text)}"


def validate_browser_url(
    url: str,
    *,
    allow_localhost: bool = False,
    resolve_dns: bool = False,
) -> str:
    """Validate an http(s) URL for safe browser navigation."""
    cleaned = str(url or "").strip()
    if not cleaned:
        raise BrowserSecurityError("请输入有效的网页地址。")
    if len(cleaned) > MAX_URL_LENGTH:
        raise BrowserSecurityError("网址过长，已拒绝访问。")
    if _CONTROL_RE.search(cleaned) or _CONTROL_RE.search(unquote(cleaned)):
        raise BrowserSecurityError("网址包含非法控制字符。")

    parsed = urlsplit(cleaned)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise BrowserSecurityError("内置浏览器仅支持 http 和 https 网页链接。")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise BrowserSecurityError("网址缺少有效域名。")
    if parsed.username or parsed.password:
        raise BrowserSecurityError("不允许在网址中携带认证凭据。")

    if host in _LOCAL_HOSTNAMES or host.endswith(".localhost"):
        if not allow_localhost:
            raise BrowserSecurityError("当前模式不允许访问本机地址（localhost）。")
        return cleaned

    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        ip_obj = None

    if ip_obj is not None:
        if _is_blocked_ip(ip_obj, allow_localhost=allow_localhost):
            raise BrowserSecurityError(f"已拦截受限网络地址：{host}")
        return cleaned

    if resolve_dns and not _has_active_proxy():
        try:
            infos = socket.getaddrinfo(host, parsed.port or (443 if scheme == "https" else 80), type=socket.SOCK_STREAM)
        except OSError:
            return cleaned
        for info in infos:
            addr = info[4][0]
            try:
                resolved_ip = ipaddress.ip_address(addr)
            except ValueError:
                continue
            if _is_fake_ip(resolved_ip):
                continue
            if _is_blocked_ip(resolved_ip, allow_localhost=allow_localhost):
                raise BrowserSecurityError(f"目标域名解析到受限内网地址，已拦截：{host}")
    return cleaned

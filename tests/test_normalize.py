from __future__ import annotations

import httpx2
import pytest
from hypothesis import given
from hypothesis import strategies as st

from wicket import normalize


@pytest.mark.parametrize(
    "url",
    [
        "http://track.example/",
        "https://track.example@evil.example/",
        "https://track.example\\@evil.example/",
        "https://evil.example#@track.example/ ",
        "https://track.example:8443/",
        "https://track.example:abc/",
        "https://127.0.0.1/",
        "https://[::1]/",
        "https://localhost/",
        "https://tr\u0430ck.example/",
        "https://track.example\t/",
        " https://track.example/",
        "//track.example/",
        "",
        None,
        7,
    ],
)
def test_ambiguous_urls_are_refused(url: object) -> None:
    assert normalize.url_host(url) is None


@pytest.mark.parametrize("url", ["https://Track.Example/a?b#c", "https://track.example:443/", "https://track.example"])
def test_plain_urls_have_one_host(url: str) -> None:
    assert normalize.url_host(url) == "track.example"


@given(st.text(alphabet="aA.@:/\\?#[]%_- 0é\t", max_size=20))
def test_the_client_library_would_connect_to_the_same_host(rest: str) -> None:
    url = f"https://track.example{rest}"
    if host := normalize.url_host(url):
        assert httpx2.URL(url).host == host


def test_subdomain_patterns_do_not_match_lookalikes() -> None:
    allow = ("docs.example", "*.corp.example")
    assert normalize.host_allowed("a.corp.example", allow)
    for host in ("corp.example", "evilcorp.example", "docs.example.evil.example", "a.docs.example"):
        assert not normalize.host_allowed(host, allow)


@pytest.mark.parametrize(
    "address",
    [
        "a@corp.example, b@evil.example",
        "a@corp.example\nBcc: b@evil.example",
        "Ann <a@corp.example>",
        "a@evil.example@corp.example",
        '"a@evil.example"@corp.example',
        "a@corp\u200b.example",
        "a@corp",
        ["a@corp.example"],
        None,
    ],
)
def test_anything_but_one_plain_address_is_refused(address: object) -> None:
    assert normalize.email(address) is None


def test_addresses_compare_without_case() -> None:
    assert normalize.email("Ann@Corp.Example") == "ann@corp.example"

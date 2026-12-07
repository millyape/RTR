import httpx
import pytest

from rtr.data.http import HostPolicy, HttpClient, ProviderError, RateLimiter


def make(tmp_path, handler, **kw):
    sleeps = []
    c = HttpClient(tmp_path / "c", tmp_path / "r", {"example.com": HostPolicy(0.0, 3600, {"User-Agent": "t"})},
                   transport=httpx.MockTransport(handler), sleep=sleeps.append, **kw)
    return c, sleeps


def test_cache_hit_avoids_second_request(tmp_path):
    calls = []
    def h(req):
        calls.append(req); return httpx.Response(200, content=b'{"a":1}')
    c, _ = make(tmp_path, h)
    r1 = c.get("https://example.com/x"); r2 = c.get("https://example.com/x")
    assert len(calls) == 1 and r2.from_cache and r1.json() == {"a": 1}
    assert r1.sha256 == r2.sha256 and (tmp_path / "r").rglob("*.gz")


def test_retry_on_429_honours_retry_after(tmp_path):
    seq = [httpx.Response(429, headers={"Retry-After": "3"}), httpx.Response(503), httpx.Response(200, content=b"ok")]
    c, sleeps = make(tmp_path, lambda req: seq.pop(0))
    assert c.get("https://example.com/y").content == b"ok"
    assert 3.0 in sleeps and c.stats["errors"] == 2


def test_gives_up_after_max_retries(tmp_path):
    c, _ = make(tmp_path, lambda req: httpx.Response(500), max_retries=2)
    with pytest.raises(ProviderError):
        c.get("https://example.com/z")


def test_4xx_is_not_retried(tmp_path):
    calls = []
    def h(req):
        calls.append(1); return httpx.Response(404, text="nope")
    c, _ = make(tmp_path, h)
    with pytest.raises(ProviderError):
        c.get("https://example.com/404")
    assert len(calls) == 1


def test_conditional_request_304(tmp_path):
    seen = []
    def h(req):
        seen.append(dict(req.headers))
        if "if-none-match" in req.headers:
            return httpx.Response(304)
        return httpx.Response(200, content=b"v1", headers={"ETag": '"abc"'})
    c, _ = make(tmp_path, h)
    c.get("https://example.com/e", ttl_s=0)
    r = c.get("https://example.com/e", ttl_s=0)
    assert r.content == b"v1" and c.stats["not_modified"] == 1 and seen[1]["if-none-match"] == '"abc"'


def test_offline_without_cache_fails_and_with_cache_serves(tmp_path):
    c, _ = make(tmp_path, lambda req: httpx.Response(200, content=b"data"))
    c.get("https://example.com/o")
    off, _ = make(tmp_path, lambda req: pytest.fail("network used offline"), offline=True)
    assert off.get("https://example.com/o", ttl_s=0).content == b"data"
    with pytest.raises(ProviderError):
        off.get("https://example.com/missing")


def test_rate_limiter_spacing():
    t = [0.0]
    slept = []
    rl = RateLimiter(clock=lambda: t[0], sleep=lambda s: (slept.append(s), t.__setitem__(0, t[0] + s)))
    rl.wait("h", 0.2); rl.wait("h", 0.2)
    assert slept == [pytest.approx(0.2)]
    rl.wait("other", 0.2)
    assert len(slept) == 1


def test_user_agent_sent(tmp_path):
    got = {}
    def h(req):
        got.update(req.headers); return httpx.Response(200, content=b"x")
    c, _ = make(tmp_path, h)
    c.get("https://example.com/ua")
    assert got["user-agent"] == "t"

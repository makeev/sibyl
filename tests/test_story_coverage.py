"""Live Reporter coverage with mock HTTP only."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient
from protolink import request_context

from sibyl.api.app import create_app
from sibyl.config import Settings
from sibyl.news.story_coverage import StoryCoverage

ID = "abcdef0123456789"


def article(domain="first.test", path="release"):
    return {
        "publisher": domain,
        "source_domain": domain,
        "time_published": "2026-01-03T05:30:00Z",
        "url": f"https://{domain}/{path}",
        "title": "<b>Example</b> headline",
    }


def test_group_count_is_distinct_from_sampled_links():
    def reply(request):
        assert request.headers["authorization"] == "Bearer dummy"
        assert request.url.host == "api.alphai.io"
        assert "dummy" not in str(request.url)
        if request.url.path == "/api/news/":
            assert request.url.params["symbol"] == "BTC-USD"
            assert request.url.params["collapse"] == "story"
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"story_id": "0" * 16, "sources_count": 1},
                        {"story_id": ID, "sources_count": 12, "original": article()},
                    ]
                },
            )
        assert request.url.path == f"/api/stories/{ID}/materials/"
        return httpx.Response(
            200,
            json={
                "story_id": ID,
                "results": [article(), article(path="followup"), article("second.test")],
            },
        )

    reader = StoryCoverage("dummy", httpx.MockTransport(reply))
    stories = reader.read(asset="BTC")["stories"]
    assert len(stories) == 1
    assert stories[0]["publisher_domains"] == 12
    assert stories[0]["title"] == "Example headline"
    result = reader.read(story_id=stories[0]["story_id"])
    assert [a["publisher"] for a in result["articles"]] == ["first.test", "second.test"]
    assert "dummy" not in json.dumps(result)


@pytest.mark.parametrize(
    "args", [{}, {"asset": "BTC", "story_id": ID}, {"asset": "OTHER"}, {"story_id": "../"}]
)
def test_bad_arguments_cost_no_requests(args):
    transport = httpx.MockTransport(lambda _: pytest.fail("unexpected request"))
    assert StoryCoverage("dummy", transport).read(**args)["status"] == "invalid_request"


@pytest.mark.parametrize(
    ("code", "expected"), [(200, "empty"), (429, "rate_limited"), (302, "unavailable"), (404, "unavailable")]
)
def test_bad_response_does_not_expose_a_secret(code, expected):
    def reply(request):
        return httpx.Response(
            code, json={"results": [], "error": "dummy"}, headers={"location": "https://evil.test"}
        )

    result = StoryCoverage("dummy", httpx.MockTransport(reply)).read(asset="ETH")
    assert result["status"] == expected
    assert "dummy" not in json.dumps(result)


def test_wrong_publisher_is_not_cited():
    row = {**article(), "url": "https://unrelated.test/other"}
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json={"story_id": ID, "results": [row]}))
    assert StoryCoverage("dummy", transport).read(story_id=ID)["status"] == "unavailable"


def test_tool_respects_demo_and_live_news(tmp_path):
    settings = Settings(data_dir=tmp_path, alphai_api_key="dummy", _env_file=None)
    with TestClient(create_app(settings)) as client:
        services = client.app.state.services
        seen = []

        def reply(request):
            seen.append(request)
            return httpx.Response(200, json={"results": []})

        services.research.story_coverage.transport = httpx.MockTransport(reply)
        tool = services.agents.agents["reporter"].tools["story_coverage"]
        assert tool.func(asset="ETH")["status"] == "unavailable"
        assert (
            client.post("/api/v1/settings/news", json={"mode": "live", "sources": ["coindesk"]}).status_code
            == 200
        )
        with request_context({"page": {"news_mode": "demo"}}):
            assert tool.func(asset="ETH")["status"] == "unavailable"
        assert not seen
        assert tool.func(asset="ETH")["status"] == "empty"
        assert len(seen) == 1 and seen[0].url.params["symbol"] == "ETH-USD"

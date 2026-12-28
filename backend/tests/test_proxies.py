"""受控外部代理接口测试：天气、搜索联想与音乐元数据。"""
import httpx
import pytest
from fastapi.testclient import TestClient

from app.api import routes
from app.main import app

client = TestClient(app)


@pytest.fixture(autouse=True)
def clear_caches():
    """每次测试前清空内存缓存与熔断状态，保证用例隔离。"""
    routes._weather_cache.clear()
    routes._suggest_cache.clear()
    routes._suggest_broken_since.clear()
    routes._meta_cache.clear()


def test_weather_city_cache_isolation(monkeypatch):
    """验证不同城市的请求缓存相互隔离，不会发生城市数据串扰。"""
    calls: list[str] = []

    async def fake_get(self, url, *args, **kwargs):
        params = kwargs.get("params") or {}
        city = params.get("city", "")
        calls.append(city)
        if city == "北京":
            data = {"province": "北京", "district": "海淀", "weather": "晴", "temperature": 25}
        elif city == "上海":
            data = {"province": "上海", "district": "黄浦", "weather": "多云", "temperature": 22}
        else:
            data = {"province": city, "district": "", "weather": "阴", "temperature": 20}
        return httpx.Response(200, json=data, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)

    res_bj = client.get("/api/weather?city=北京")
    assert res_bj.status_code == 200
    assert res_bj.json()["city"] == "北京海淀"
    assert res_bj.json()["text"] == "晴"

    res_sh = client.get("/api/weather?city=上海")
    assert res_sh.status_code == 200
    assert res_sh.json()["city"] == "上海黄浦"
    assert res_sh.json()["text"] == "多云"

    # 再次请求北京，应命中缓存，不产生新的上游调用
    res_bj2 = client.get("/api/weather?city=北京")
    assert res_bj2.status_code == 200
    assert res_bj2.json()["city"] == "北京海淀"
    assert calls == ["北京", "上海"]


def test_weather_upstream_failure_returns_502(monkeypatch):
    """验证天气上游网络异常或返回非预期数据时统一报 502。"""
    async def fake_get_error(self, url, *args, **kwargs):
        raise httpx.ConnectError("Connection refused")

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get_error)
    assert client.get("/api/weather?city=北京").status_code == 502

    async def fake_get_malformed(self, url, *args, **kwargs):
        return httpx.Response(200, json={"err": "no weather key"}, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get_malformed)
    assert client.get("/api/weather?city=北京").status_code == 502


def test_suggest_engines_and_caching(monkeypatch):
    """验证各搜索引擎联想解析与 60 秒缓存行为。"""
    call_counts = {"baidu": 0, "google": 0, "ddg": 0}

    async def fake_get(self, url, *args, **kwargs):
        url_str = str(url)
        if "baidu.com" in url_str:
            call_counts["baidu"] += 1
            data = {"g": [{"q": "python教程"}, {"q": "python入门"}]}
        elif "suggestqueries.google.com" in url_str:
            call_counts["google"] += 1
            data = ["python", ["python3", "python install"]]
        elif "duckduckgo.com" in url_str:
            call_counts["ddg"] += 1
            data = ["python", ["python duck", "python go"]]
        else:
            data = {}
        return httpx.Response(200, json=data, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)

    # 百度引擎解析与缓存验证
    res_bd1 = client.get("/api/suggest?q=python&engine=baidu")
    assert res_bd1.status_code == 200
    assert res_bd1.json()["suggestions"] == ["python教程", "python入门"]
    res_bd2 = client.get("/api/suggest?q=python&engine=baidu")
    assert res_bd2.status_code == 200
    assert call_counts["baidu"] == 1  # 命中缓存，不重复请求上游

    # Google 引擎
    res_gg = client.get("/api/suggest?q=python&engine=google")
    assert res_gg.status_code == 200
    assert res_gg.json()["suggestions"] == ["python3", "python install"]

    # Bing 引擎：官方联想接口已下线，应回退到百度联想
    res_bi = client.get("/api/suggest?q=python&engine=bing")
    assert res_bi.status_code == 200
    assert res_bi.json()["suggestions"] == ["python教程", "python入门"]

    # DuckDuckGo 引擎
    res_ddg = client.get("/api/suggest?q=python&engine=ddg")
    assert res_ddg.status_code == 200
    assert res_ddg.json()["suggestions"] == ["python duck", "python go"]


def test_suggest_baidu_fallback_when_upstream_blocked(monkeypatch):
    """非百度引擎上游被墙/接口下线时，回退百度联想源，保证下拉联想始终可用。"""
    calls: list[str] = []

    async def fake_get(self, url, *args, **kwargs):
        calls.append(str(url))
        if "duckduckgo.com" in str(url):
            raise httpx.ConnectError("Connection reset")  # 模拟被墙
        data = {"g": [{"q": "回退建议1"}, {"q": "回退建议2"}]}
        return httpx.Response(200, json=data, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)

    res = client.get("/api/suggest?q=hello&engine=ddg")
    assert res.status_code == 200
    assert res.json()["suggestions"] == ["回退建议1", "回退建议2"]
    assert any("baidu.com" in u for u in calls)

    # 百度自身失败则保持空列表（不再二次回退）
    async def fake_all_fail(self, url, *args, **kwargs):
        raise httpx.ConnectError("Connection reset")

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_all_fail)
    assert client.get("/api/suggest?q=hello&engine=baidu").json()["suggestions"] == []


def test_suggest_validation_and_error_handling(monkeypatch):
    """验证联想接口参数校验及上游异常时的兜底行为。"""
    # 非法引擎返回 400
    assert client.get("/api/suggest?q=test&engine=sogou").status_code == 400

    # 空关键词直接返回空列表，不打上游
    res_empty = client.get("/api/suggest?q=   &engine=baidu")
    assert res_empty.status_code == 200
    assert res_empty.json()["suggestions"] == []

    # 上游失败静默降级为空建议列表
    async def fake_get_fail(self, url, *args, **kwargs):
        raise httpx.HTTPError("Upstream timeout")

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get_fail)
    res_err = client.get("/api/suggest?q=hello&engine=baidu")
    assert res_err.status_code == 200
    assert res_err.json()["suggestions"] == []


def test_suggest_engine_cooldown_after_failure(monkeypatch):
    """引擎上游失败后进入熔断：10 分钟内后续联想不再等超时，直接回退百度。"""
    calls = {"ddg": 0, "baidu": 0}

    async def fake_get(self, url, *args, **kwargs):
        url_str = str(url)
        if "duckduckgo.com" in url_str:
            calls["ddg"] += 1
            raise httpx.ConnectError("Connection reset")
        calls["baidu"] += 1
        data = {"g": [{"q": "熔断回退词"}]}
        return httpx.Response(200, json=data, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)

    res1 = client.get("/api/suggest?q=first&engine=ddg")
    assert res1.json()["suggestions"] == ["熔断回退词"]
    assert calls["ddg"] == 1

    # 换关键词再请求（避开联想缓存）：熔断期内不再打 ddg 上游，直接回退
    res2 = client.get("/api/suggest?q=second&engine=ddg")
    assert res2.json()["suggestions"] == ["熔断回退词"]
    assert calls["ddg"] == 1  # 未重试已失败的上游
    assert calls["baidu"] == 2


def test_meta_ssrf_rejections():
    """验证元数据接口严格白名单匹配，拒绝各种形式的 SSRF 绕过用例。"""
    bad_urls = [
        "https://b23.tv@evil.com/video/BV1xx411c7mD",
        "http://192.168.1.1/#b23.tv",
        "http://127.0.0.1:8000/api/meta?url=b23.tv",
        "https://notyoutube.com/watch?v=123456",
        "https://evil-bilibili.com/video/BV1xx411c7mD",
        "ftp://youtube.com/watch?v=123456",
        "javascript:alert(1)",
        "file:///etc/passwd",
    ]
    for url in bad_urls:
        res = client.get("/api/meta", params={"url": url})
        assert res.status_code == 400, f"Expected 400 for {url}, got {res.status_code}"


def test_meta_youtube(monkeypatch):
    """验证 YouTube 链接 ID 提取及标题解析。"""
    async def fake_get(self, url, *args, **kwargs):
        assert "oembed" in str(url) or "noembed" in str(url)
        return httpx.Response(200, json={"title": "Never Gonna Give You Up"},
                              request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)

    res = client.get("/api/meta", params={"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"})
    assert res.status_code == 200
    body = res.json()
    assert body["type"] == "youtube"
    assert body["id"] == "dQw4w9WgXcQ"
    assert body["title"] == "Never Gonna Give You Up"

    # 无法解析视频 ID 时报 400
    res_bad = client.get("/api/meta", params={"url": "https://www.youtube.com/channel/12345"})
    assert res_bad.status_code == 400


def test_meta_bilibili_bv_and_av_normalization(monkeypatch):
    """验证 B 站链接解析及 av 号统一归一化为 BV 号。"""
    async def fake_get(self, url, *args, **kwargs):
        params = kwargs.get("params") or {}
        if "bvid" in params:
            data = {"data": {"title": "BV测试视频", "bvid": params["bvid"]}}
        elif "aid" in params:
            data = {"data": {"title": "av归一化测试视频", "bvid": "BV1xx411c7mD"}}
        else:
            data = {"data": {}}
        return httpx.Response(200, json=data, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)

    # 直接 BV 号
    res_bv = client.get("/api/meta", params={"url": "https://www.bilibili.com/video/BV1ab411c7XY"})
    assert res_bv.status_code == 200
    assert res_bv.json() == {"type": "bilibili", "id": "BV1ab411c7XY", "title": "BV测试视频"}

    # av 号归一为 BV 号
    res_av = client.get("/api/meta", params={"url": "https://www.bilibili.com/video/av170001"})
    assert res_av.status_code == 200
    assert res_av.json() == {"type": "bilibili", "id": "BV1xx411c7mD", "title": "av归一化测试视频"}


def test_meta_b23_tv_redirect(monkeypatch):
    """验证 b23.tv 短链跟随重定向后提取并解析视频元数据。"""
    async def fake_get(self, url, *args, **kwargs):
        url_str = str(url)
        if "b23.tv" in url_str:
            # 模拟跟随重定向后的响应对象，最终地址为实际播放页
            return httpx.Response(200, request=httpx.Request("GET", "https://www.bilibili.com/video/BV1uv411w738"))
        # 接下来调 B 站 web-interface/view
        return httpx.Response(200, json={"data": {"title": "短链重定向视频", "bvid": "BV1uv411w738"}},
                              request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)

    res = client.get("/api/meta", params={"url": "https://b23.tv/short123"})
    assert res.status_code == 200
    assert res.json() == {"type": "bilibili", "id": "BV1uv411w738", "title": "短链重定向视频"}

    # 重定向解析异常抛 502
    async def fake_get_redirect_fail(self, url, *args, **kwargs):
        raise httpx.RequestError("Redirect failed")

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get_redirect_fail)
    assert client.get("/api/meta", params={"url": "https://b23.tv/broken"}).status_code == 502

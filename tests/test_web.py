from fastapi.testclient import TestClient


def test_web_entry_point_serves_same_origin_assets(client: TestClient) -> None:
    page = client.get("/")
    assert page.status_code == 200
    assert page.headers["content-type"].startswith("text/html")
    assert "default-src 'self'" in page.headers["content-security-policy"]
    assert "Brew Bench" in page.text

    css = "/assets/brew-bench.css"
    javascript = "/assets/brew-bench.js"
    assert f'href="{css}"' in page.text
    assert f'src="{javascript}"' in page.text
    assert client.get(css).headers["content-type"].startswith("text/css")
    assert "javascript" in client.get(javascript).headers["content-type"]
    assert client.get("/assets/index.html").status_code == 404

from fastapi.testclient import TestClient

from gateway.server import create_app


class FakeGateway:
    def __init__(self, status):
        self.status = status
        self.closed = False

    async def start(self):
        pass

    async def aclose(self):
        self.closed = True

    def health(self):
        return {"status": self.status}


def test_health_ok():
    gateway = FakeGateway("ok")
    with TestClient(create_app(lambda: gateway)) as client:
        assert client.get("/health").status_code == 200
    assert gateway.closed


def test_health_degraded_is_503():
    with TestClient(create_app(lambda: FakeGateway("degraded"))) as client:
        assert client.get("/health").status_code == 503

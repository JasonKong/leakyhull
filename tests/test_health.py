from fastapi.testclient import TestClient


def test_healthz_reports_release_and_signal_counters(client: TestClient) -> None:
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "release": "test",
        "signals": {"enabled": False, "queued": 0, "sent": 0, "dropped": 0, "failed_batches": 0},
    }

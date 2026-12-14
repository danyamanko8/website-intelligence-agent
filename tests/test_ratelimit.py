from app.pipeline import ratelimit


def test_only_the_same_domain_waits(monkeypatch):
    now = [100.0]
    waits = []

    def sleep(seconds):
        waits.append(seconds)
        now[0] += seconds

    monkeypatch.setattr(ratelimit, "MIN_INTERVAL_SECONDS", 1.0)
    monkeypatch.setattr(ratelimit.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(ratelimit.time, "sleep", sleep)

    ratelimit.throttle("https://one.example.com/")
    ratelimit.throttle("https://two.example.com/")
    assert waits == []

    ratelimit.throttle("https://one.example.com/about")
    assert waits == [1.0]

from cache_lru.cache import TTLCache


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def test_capacity_evicts_least_recently_used():
    clock = FakeClock()
    cache = TTLCache(capacity=2, ttl=100, clock=clock)
    cache.set("a", 1)
    cache.set("b", 2)
    assert cache.get("a") == 1          # a becomes most recent
    cache.set("c", 3)                   # must evict b
    assert cache.get("b") is None
    assert cache.get("a") == 1
    assert cache.get("c") == 3


def test_entry_expires_at_ttl_boundary():
    clock = FakeClock()
    cache = TTLCache(capacity=2, ttl=10, clock=clock)
    cache.set("a", 1)
    clock.now = 10
    assert cache.get("a") is None


def test_hit_and_miss_stats():
    clock = FakeClock()
    cache = TTLCache(capacity=2, ttl=10, clock=clock)
    cache.set("a", 1)
    cache.get("a")
    cache.get("missing")
    assert (cache.hits, cache.misses) == (1, 1)
    assert cache.hit_rate == 0.5


def test_set_refreshes_existing_key():
    clock = FakeClock()
    cache = TTLCache(capacity=2, ttl=10, clock=clock)
    cache.set("a", 1)
    clock.now = 5
    cache.set("a", 2)
    clock.now = 12
    assert cache.get("a") == 2

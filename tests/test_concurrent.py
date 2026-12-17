"""并发来源、取消与进度通过真实 SearchClient 验收。"""

from threading import Barrier, Event

import pytest
from conftest import RouterOpener, SleepRecorder, epmc_body, load_fixture, make_plan

from litsearch import Config, Http, NetworkError, RetryPolicy, SearchCancelled, SearchClient


def test_parallel_fetch_independent_delays_and_plan_order():
    start = Barrier(2, timeout=3)
    progress = []
    waits = SleepRecorder()

    def first_page():
        start.wait()
        return load_fixture("crossref_page1.json")

    def other_source():
        start.wait()
        return epmc_body(
            [{"id": "1", "source": "MED", "doi": "10.1/epmc", "title": "Europe PMC independent record"}]
        )

    router = RouterOpener(crossref=[first_page, first_page], europepmc=[other_source, other_source])
    transport = Http(opener=router, sleep=waits, polite=0.75)
    client = SearchClient(Config(), transport, on_progress=progress.append)
    snapshot = client.capture(make_plan(queries=["a", "b"], sources=["europepmc", "crossref"], limit=2))
    assert waits.calls == [0.75, 0.75]
    assert [q["source"] for q in snapshot.queries] == ["europepmc"] * 2 + ["crossref"] * 2
    assert snapshot.records[0].record.doi == "10.1/epmc"
    assert progress[-1].stage == "merge"
    assert progress[-1].fetched_count == sum(q["fetched_count"] for q in snapshot.queries)
    assert [(p.query_index, p.fetched_count) for p in progress if p.source == "europepmc"] == [
        (1, 0),
        (1, 1),
        (2, 1),
        (2, 2),
    ]


class ObservedWait(Event):
    def __init__(self):
        super().__init__()
        self.waiting = Event()

    def wait(self, timeout=None):
        self.waiting.set()
        assert super().wait(3), "等待未被取消"
        return True


@pytest.mark.parametrize("first", [429, epmc_body([])])
def test_network_failure_interrupts_peer_backoff_or_polite_delay(first):
    stop = ObservedWait()

    def fail():
        assert stop.waiting.wait(3)
        return 403

    router = RouterOpener(europepmc=[first], crossref=[fail])
    client = SearchClient(Config(), Http(opener=router), cancel_event=stop, retry=RetryPolicy(base=60))
    with pytest.raises(NetworkError, match="403"):
        client.capture(make_plan(queries=["a", "b"], sources=["europepmc", "crossref"]))
    assert stop.is_set() and len(router.urls) == 2


def test_cancel_from_page_progress_stops_pagination(config):
    stop = Event()
    router = RouterOpener(openalex=[load_fixture("openalex_page1.json")])

    def cancel_after_page(progress):
        if progress.fetched_count:
            stop.set()

    client = SearchClient(config, Http(opener=router), cancel_event=stop, on_progress=cancel_after_page)
    with pytest.raises(SearchCancelled):
        client.search(make_plan(limit=3))
    assert len(router.urls) == 1

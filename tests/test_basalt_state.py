"""P-ERR-001/005/009/012/013 and P-BSL-007..009/014 at the state boundary."""

import asyncio
from dataclasses import replace
import json

import pytest

from basalt_samples import MODELS, NAME, metrics, state_line
from joi_observer.collectors.vllm import HttpResponse, VllmCollector, parse_basalt_scrape
from joi_observer.config import LogConfig, ModelConfig, ModelEngine, ModelType
from joi_observer.data.models import ObjectSpec
from joi_observer.data.state import MonitorState
from joi_observer.data.vllm import VllmAccumulator, VllmCollectionResult, make_vllm_spec
from joi_observer.error_log import ErrorLog
from joi_observer.monitor import Monitor
from test_vllm_state import FAILURE, values


CHAT = ModelConfig("chat", ModelType.CHAT, NAME, "http://chat.invalid", engine=ModelEngine.BASALT)


def parse(raw):
    return parse_basalt_scrape(CHAT, models=MODELS, metrics=raw)


def test_only_basalt_chat_can_declare_basalt_or_submit_unready():
    spec = make_vllm_spec(CHAT)
    assert spec.engine is ModelEngine.BASALT
    for kind, engine in ((ModelType.EMBEDDING, ModelEngine.BASALT),
                         (ModelType.RERANKER, ModelEngine.BASALT), (ModelType.CHAT, "basalt")):
        with pytest.raises(ValueError):
            make_vllm_spec(replace(CHAT, type=kind, engine=engine))
        with pytest.raises(ValueError):
            VllmAccumulator(replace(spec, model_type=kind, engine=engine))

    with pytest.raises(TypeError):
        VllmCollectionResult(spec.key, None, True)
    for other in (replace(spec, engine=ModelEngine.VLLM), ObjectSpec(spec.key, spec.metrics)):
        state = MonitorState((other,))
        with pytest.raises(ValueError):
            state.accept(VllmCollectionResult(spec.key, unready=True), sampled_at=1)
        assert state.snapshot().revision == 0


def test_invalid_combinations_are_rejected_before_any_commit():
    spec = make_vllm_spec(CHAT)
    state = MonitorState((spec,), clock=lambda: 3)
    sample = parse(metrics(generation=10, used=1, capacity=2))
    state.accept(sample, sampled_at=1)
    before = state.snapshot()
    observation = sample.observation
    engine, = observation.engines
    invalid = [replace(sample, unready=value) for value in (True, 0, 1, None, "false")]
    invalid.extend([replace(sample, failure=FAILURE),
                    VllmCollectionResult(spec.key, failure=FAILURE, unready=True),
                    VllmCollectionResult(spec.key)])
    for name in ("running", "waiting", "ttft", "queue", "prompt_tokens", "generation_tokens"):
        partial = replace(engine, **{name: None})
        invalid.append(replace(sample, observation=replace(observation, engines=(partial,))))
    for bad in invalid:
        with pytest.raises(ValueError):
            state.accept(bad, sampled_at=2)
        assert state.snapshot() == before
    state.accept(parse(metrics(generation=30)), sampled_at=3)
    view = values(state.snapshot().objects[0].metrics)
    assert view["decode_rate"] == 10 and view["kv_cache_percent"] is None


@pytest.mark.parametrize("failed", ["generation", "prompt"])
@pytest.mark.parametrize("reset", [(4, 1), (2, 3), (5, 2)])
def test_basalt_count_and_histogram_groups_reset_independently(failed, reset):
    spec = make_vllm_spec(CHAT)
    state = MonitorState((spec,), clock=lambda: 4)

    def sample(t, tokens, latency):
        counters = {"prompt": t * 10, "generation": t * 10, failed: tokens}
        raw = metrics(**counters, ttft=latency, queue=latency)
        if t:
            raw += (f'process_start_time_seconds {t}\n'
                    f'basalt_generation_tokens_total_created{{model_name="{NAME}"}} {t}\n').encode()
        state.accept(parse(raw), sampled_at=t)
        item, = state.snapshot().objects
        assert not item.stale and item.history[-1].metrics is not None
        return values(item.metrics)

    sample(0, 20, (0, 0))
    first = sample(1, 30, (4, 2))
    assert first["decode_rate"] == first["prefill_rate"] == 10
    assert first["queue_seconds"] == first["ttft_seconds"] == 2
    rolled = sample(2, 1, reset)
    assert rolled["decode_rate"] == (None if failed == "generation" else 10)
    assert rolled["prefill_rate"] == (None if failed == "prompt" else 10)
    assert rolled["ttft_seconds"] == rolled["queue_seconds"] == 2
    next_round = sample(3, 11, (reset[0] + 5, reset[1] + 1))
    assert next_round["ttft_seconds"] == next_round["queue_seconds"] == 3
    assert next_round["decode_rate"] == next_round["prefill_rate"] == 10


@pytest.mark.parametrize("failure", [state_line("asleep"), state_line("loading"), state_line("unloaded"),
                                     metrics(running=3, capacity=0), metrics(ttft=(1, 0))])
@pytest.mark.parametrize("recovery", [5, 65])
def test_gap_freezes_values_and_never_becomes_a_comparison_baseline(failure, recovery):
    spec = make_vllm_spec(CHAT)
    now = 0
    state = MonitorState((spec,), clock=lambda: now)

    def submit(t, raw):
        nonlocal now
        now = t
        state.accept(parse(raw), sampled_at=t)
        return state.snapshot().objects[0]

    initial = submit(0, failure)
    assert initial.stale and all(m.value is None for m in initial.metrics)
    submit(1, metrics())
    good = submit(2, metrics(running=1, generation=50, prompt=100, ttft=(4, 2),
                             queue=(6, 2), used=250, capacity=1000))
    assert values(good.metrics)["decode_rate"] == 50
    for t in (3, recovery - 1):
        stale = submit(t, failure)
        assert stale.stale and stale.history[-1].metrics is None
        assert not state._entries[spec.key].baseline_valid
        old = values(good.metrics)
        if t > 61:
            old.update(ttft_seconds=None, queue_seconds=None)
        assert values(stale.metrics) == old

    for step in range(3):
        current = submit(recovery + step, metrics(
            running=4, prompt=100000 + 100 * step, generation=20000 + 10 * step,
            ttft=(4000 + 2 * step, 500 + step), queue=(3000 + 3 * step, 500 + step)))
        assert not current.stale and current.history[-1].metrics is not None
        entry = state._entries[spec.key]
        assert entry.baseline_valid == bool(step)
        assert entry.previous_success_at == (recovery + step - 1 if step else 2)
        view = values(current.metrics)
        assert (view["running"], view["total"], view["kv_cache_percent"]) == (4, 4, None)
        assert view["prefill_rate"] == (100 if step else None)
        assert view["decode_rate"] == (10 if step else None)
        assert view["ttft_seconds"] == (2 if step or recovery == 5 else None)
        assert view["queue_seconds"] == (3 if step or recovery == 5 else None)


class Source:
    response = None

    async def get(self, url, *, timeout, max_bytes, headers=None):
        if url.endswith("/v1/models"):
            return HttpResponse(200, MODELS)
        assert url.endswith("/metrics") and headers == {"Accept": "text/plain"}
        if isinstance(self.response, int):
            return HttpResponse(self.response, b"untrusted-response")
        return HttpResponse(200, self.response)

    async def close(self):
        pass


@pytest.mark.parametrize("schedule,counts", [
    ([(0, 503), (10, state_line("loading")), (20, state_line("asleep")), (30, 503), (60, 503)],
     [1, 1, 1, 1, 2]),
    ([(0, 503), (10, state_line("asleep")), (20, state_line("loading")), (30, 401), (59, 503), (60, 503)],
     [1, 1, 1, 2, 2, 3]),
    ([(0, 503), (10, metrics()), (20, 503)], [1, 1, 2]),
    ([(0, 503), (10, state_line("unloaded")), (20, metrics()), (30, 503)], [1, 1, 1, 2]),
    ([(0, state_line("loading")), (30, metrics(state="asleep", ttft=(1, 0), used=7, capacity=1)),
      (61, state_line("unloaded")), (62, metrics())], [0, 0, 0, 0]),
])
def test_real_log_throttle_and_update_notify_on_each_commit(tmp_path, schedule, counts):
    async def run():
        port = Source()
        collector = VllmCollector(CHAT, port)
        log = ErrorLog(LogConfig(directory=tmp_path))
        assert log.prepare()
        now = 0
        updates = []
        state = MonitorState((collector.spec,), clock=lambda: now)
        monitor = Monitor((collector,), state, log, clock=lambda: now,
                          on_update=lambda: updates.append(state.snapshot().revision))
        try:
            expected_codes = []
            for i, ((now, response), count) in enumerate(zip(schedule, counts, strict=True), 1):
                port.response = response
                async with asyncio.timeout(2):
                    while state.snapshot().revision < i:
                        await monitor.poll()
                item, = state.snapshot().objects
                assert item.sampled_at == now and item.stale == (response != metrics())
                assert (item.history[-1].metrics is None) == item.stale
                assert updates == list(range(1, i + 1))
                assert await log.flush()
                path = tmp_path / "error.log"
                records = [json.loads(line) for line in path.read_bytes().splitlines()] if path.exists() else []
                if count > len(expected_codes):
                    expected_codes.append("access.denied" if response == 401 else "source.unavailable")
                assert [row["code"] for row in records] == expected_codes
                assert all((row["collector"], row["object_id"]) == ("vllm", CHAT.id) for row in records)
        finally:
            await monitor.stop()
            await log.close()

    asyncio.run(run())

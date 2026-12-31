"""Basalt two-step host collection, identity checks and atomic observation contracts."""

import asyncio
from dataclasses import replace
import hashlib
import json

import pytest

from basalt_samples import METRICS, MODELS, NAME, metrics, state_line
from joi_observer import config
from joi_observer.collectors import vllm
from joi_observer.data.models import ObjectKey
from joi_observer.data.vllm import ChatEngineSample, CounterSample, LatencySample
from joi_observer.error_log import ErrorKind


URL = "https://model.invalid"
LABEL = f'model_name="{NAME}"'
TTFT = "basalt_time_to_first_token_seconds"
QUEUE = "basalt_request_queue_time_seconds"
CORE = ("basalt_requests_running", "basalt_requests_waiting", "basalt_prompt_tokens_total",
        "basalt_generation_tokens_total", TTFT + "_count", QUEUE + "_count", TTFT + "_sum", QUEUE + "_sum")


def model():
    return config.ModelConfig("chat", config.ModelType.CHAT, NAME, URL,
                              engine=config.ModelEngine.BASALT)


def parse(body, *, catalog=MODELS):
    return vllm.parse_basalt_scrape(model(), models=catalog, metrics=body)


def sample(result):
    assert result.key == ObjectKey("vllm", "chat")
    assert result.failure is None and result.unready is False
    assert result.observation.model_name == NAME
    assert result.observation.model_type is config.ModelType.CHAT
    assert result.observation.process_started_at is None
    engine, = result.observation.engines
    assert isinstance(engine, ChatEngineSample) and engine.engine_id == "basalt"
    return engine


def failed(result, kind=ErrorKind.PARSE, code="response.invalid"):
    assert result.key == ObjectKey("vllm", "chat")
    assert result.observation is None and result.unready is False
    assert (result.failure.kind, result.failure.code) == (kind, code)
    assert "PRIVATE" not in repr(result)


def test_archived_original_bytes():
    assert hashlib.sha256(MODELS).hexdigest() == "f23311a7723f7773ec6bb2eabb53d04a12038517c4bdbabe0cfd0d0398dfa250"
    assert hashlib.sha256(METRICS).hexdigest() == "b24cc0f753b3828fc74d10656f672f5a5d6bd7e438a6015636793e9edfea3b1e"


@pytest.mark.parametrize("explicit", [False, True])
def test_archived_deepseek_observation(explicit):
    """P-BSL-002, P-BSL-010. Both display name forms use the exact server identity."""
    cfg = replace(model(), name="DeepSeek-Flash", served_model_name=NAME) if explicit else model()
    engine = sample(vllm.parse_basalt_scrape(cfg, models=MODELS, metrics=METRICS))
    assert (engine.running, engine.waiting) == (0, 0)
    assert engine.generation_tokens == CounterSample(66413)
    assert engine.prompt_tokens == CounterSample(6070927)
    assert engine.ttft == LatencySample(41.449626445770264, 10)
    assert engine.queue == LatencySample(0.10419154167175293, 10)
    assert engine.kv_cache_fraction is None


def test_basalt_parser_and_collector_reject_wrong_engine_or_type_before_io():
    for cfg in (replace(model(), type=config.ModelType.EMBEDDING),
                replace(model(), type=config.ModelType.RERANKER),
                replace(model(), engine="basalt")):
        with pytest.raises(ValueError):
            vllm.VllmCollector(cfg, object())
        with pytest.raises(ValueError):
            vllm.parse_basalt_scrape(cfg, models=b"", metrics=b"")
    with pytest.raises(ValueError):
        vllm.parse_basalt_scrape(replace(model(), engine=config.ModelEngine.VLLM),
                                models=MODELS, metrics=METRICS)


@pytest.mark.parametrize("state", ["idle", "reading", "generating"])
@pytest.mark.parametrize("buckets", [False, True])
def test_ready_state_subsets_unknown_inactive_state_and_exact_counts(state, buckets):
    """P-BSL-003. Buckets can be absent or differ from the histogram count."""
    body = state_line(state, "1.0") + state_line("warming_up", "0e0")
    body += metrics(state=None, running="2.0", waiting="3e0", prompt="6.07e6",
                    generation="1.152921504606846982e18", ttft=(4, "2.0"), queue=(5, "1e0"))
    if buckets:
        body += f'{TTFT}_bucket{{le="+Inf",{LABEL}}} 7\n{QUEUE}_bucket{{{LABEL},le="0.1"}} 0\n'.encode()
    engine = sample(parse(body))
    assert (engine.running, engine.waiting) == (2, 3)
    assert engine.generation_tokens == CounterSample(2**60 + 6)
    assert engine.prompt_tokens == CounterSample(6070000)
    assert (engine.ttft, engine.queue) == (LatencySample(4, 2), LatencySample(5, 1))


def test_ignored_models_hardware_and_continuity_markers_never_change_observation():
    """P-BSL-004, P-BSL-009. Ignore independent series only after lexical preflight."""
    catalog = json.dumps({"data": [{"id": "other"}, {"id": NAME}]}).encode()
    extra = (b'basalt_model_state{model_name="other"} -1\n'
             b'basalt_requests_running{model_name=""} NaN\n'
             b'basalt_kv_cache_capacity_tokens{model_name="other",engine="0"} 1.5\n'
             b'basalt_draft_tokens_total +Inf\nbasalt_ram_used_bytes -Inf\n'
             b'process_start_time_seconds 123\nbasalt_generation_tokens_total_created 234\n'
             b'basalt_time_to_first_token_seconds_created 345\n')
    assert sample(parse(metrics() + extra, catalog=catalog)) == sample(parse(metrics()))


@pytest.mark.parametrize("used, capacity, expected", [
    (None, None, None), (0, None, None), (107819, None, None), (0, 0, None),
    (0, 1000, 0), (250, 1000, 0.25), (1, 3, 1 / 3), (1000, 1000, 1), ("1e399", "2e399", 0.5),
])
def test_kv_ratio_is_optional_only_for_absent_or_zero_capacity(used, capacity, expected):
    """P-BSL-010 through P-BSL-013. Context, peaks and GPU bytes cannot provide capacity."""
    assert sample(parse(metrics(used=used, capacity=capacity))).kv_cache_fraction == expected


@pytest.mark.parametrize("used, capacity", [
    (None, 1000), (None, 0), (1001, 1000), (1, 0),
    *((bad, None) for bad in (-1, 1.5, "Inf", "NaN")),
    *((bad, 1000) for bad in (-1, 1.5, "Inf", "NaN")),
    *((0, bad) for bad in (-1, 1.5, "Inf", "NaN")),
])
def test_invalid_kv_rejects_even_otherwise_good_observation(used, capacity):
    """P-BSL-014."""
    failed(parse(metrics(running=3, used=used, capacity=capacity)))


@pytest.mark.parametrize("state", ["loading", "asleep", "unloaded"])
@pytest.mark.parametrize("extra", [b"", metrics(state=None, running="-1", prompt="NaN", ttft=(1.5, 0),
                                               used=1001, capacity=1000)], ids=["no-core", "bad-values"])
def test_unready_states_bypass_only_business_validation(state, extra):
    """P-ERR-001."""
    result = parse(state_line(state) + extra)
    assert result.key == ObjectKey("vllm", "chat")
    assert result.unready is True and result.failure is None and result.observation is None


@pytest.mark.parametrize("state", ["asleep", "idle"])
@pytest.mark.parametrize("series", [
    "basalt_model_state", *CORE, TTFT + "_bucket", QUEUE + "_bucket",
    "basalt_kv_cache_used_tokens", "basalt_kv_cache_capacity_tokens",
])
def test_missing_model_name_extra_labels_and_duplicate_target_series(state, series):
    """P-BSL-014, P-ERR-002, P-ERR-008. Deduplication is independent of label order."""
    data = metrics(state=state, used=0, capacity=100)
    if series == "basalt_model_state":
        other = f',state="{state}"'
    elif series.endswith("_bucket"):
        other = ',le="1"'
        data += f'{series}{{{LABEL}{other}}} 1\n'.encode()
    else:
        other = ""
    reversed_labels = other.lstrip(",") + "," + LABEL if other else LABEL
    for labels in (other.lstrip(","), LABEL + other + ',extra="x"', reversed_labels):
        extra = f'{series}{{{labels}}} 0\n'.encode()
        failed(parse(data + extra))
        if series == "basalt_kv_cache_used_tokens":
            failed(parse(metrics(state=state, used=0) + extra))


@pytest.mark.parametrize("line", [
    f'basalt_model_state{{{LABEL}}} 0',
    f'basalt_model_state{{{LABEL},state=""}} 0',
    f'basalt_model_state{{{LABEL},state="hidden\\ncontrol"}} 0',
    f'{TTFT}_bucket{{{LABEL}}} 0',
    f'{QUEUE}_bucket{{{LABEL},engine="0"}} 0',
    f'basalt_kv_cache_used_tokens{{{LABEL},extra="1"}} 0',
    'basalt_kv_cache_used_tokens 0',
    'independent{dup="1",dup="2"} 1', 'broken{bad="illegal\\q"} 1', 'broken{}',
    'other 1e401', 'other 1e-401', 'other 1e400', "other " + "2" * 129,
    'basalt_requests_running{model_name="other"} 1e401',
    f'basalt_requests_running{{{LABEL}}} 1e401', f'{TTFT}_bucket{{{LABEL},le="0"}} garbage',
])
def test_preflight_catches_invalid_exposition_before_silent_return(line):
    """P-ERR-002, P-ERR-008."""
    failed(parse(state_line("asleep") + (line + "\n").encode()))
    failed(parse(metrics() + (line + "\n").encode()))


@pytest.mark.parametrize("series", ["independent", "basalt_requests_waiting"])
def test_label_budget_for_non_target_metrics_and_other_models(series):
    """P-ERR-002, P-ERR-008."""
    def extra(n):
        labels = ['model_name="other"', *(f'k{i}="1"' for i in range(n - 1))]
        return f'{series}{{{",".join(labels)}}} 0\n'.encode()

    sample(parse(metrics() + extra(64)))
    failed(parse(metrics() + extra(65)))
    failed(parse(state_line("asleep") + extra(65)))


def test_full_metrics_byte_line_and_sample_bounds_before_unready():
    """P-ERR-002, P-ERR-008."""
    inactive = state_line("loading")
    line = b"#" + b"x" * (64 * 1024 - 1)
    assert parse(inactive + line).unready is True
    failed(parse(inactive + line + b"x"))
    at_limit = inactive + b"x 0\n" * 49999
    assert parse(at_limit).unready is True
    failed(parse(at_limit + b"x 0\n"))
    prefix = inactive + (line[:-1] + b"\n") * 31
    at_limit = prefix.ljust(2 * 1024 * 1024, b"#")
    assert len(at_limit) == 2 * 1024 * 1024
    assert parse(at_limit).unready is True
    failed(parse(at_limit + b"\n"))
    failed(parse(inactive + b"#\xff"))


@pytest.mark.parametrize("body", [
    b"", state_line("idle").replace(NAME.encode(), NAME.upper().encode()),
    f'basalt_request_slots{{{LABEL}}} 4\n'.encode(),
    metrics().replace(NAME.encode(), b"other"),
])
def test_no_monitored_series_for_target_means_not_found(body):
    """P-ERR-008."""
    failed(parse(body), ErrorKind.NOT_FOUND, "object.not_found")


@pytest.mark.parametrize("states", [
    b"", state_line("idle", 0), state_line("draining"), state_line("asleep") + state_line("idle"),
    *(state_line("idle", bad) for bad in (2, -1, 0.5, "NaN", "Inf")),
])
def test_invalid_state_machine_is_atomic_failure(states):
    """P-ERR-009."""
    failed(parse(states + metrics(state=None)))


@pytest.mark.parametrize("series", CORE)
def test_all_required_series_missing_or_invalid_are_atomic_failures(series):
    """P-ERR-009. Positive sum with count zero and fractional counts are also invalid."""
    count = 1 if series.endswith("_sum") else 0
    body = metrics(state="generating", ttft=(0, count), queue=(0, count))
    original = f'{series}{{{LABEL}}} 0\n'.encode()
    assert original in body
    failed(parse(body.replace(original, b"")))
    for bad in ("-1", "NaN", "Inf", "1e399" if series.endswith("_sum") else "1.5"):
        failed(parse(body.replace(original, f'{series}{{{LABEL}}} {bad}\n'.encode())))
    if series.endswith("_sum"):
        for nonzero in ("1.5", "1e-400"):
            failed(parse(metrics().replace(original, f'{series}{{{LABEL}}} {nonzero}\n'.encode())))


class Steps:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.calls = []

    async def get(self, url, *, timeout, max_bytes, headers=None):
        assert max_bytes == 2 * 1024 * 1024
        self.calls.append((url, timeout, headers))
        response = next(self.responses)
        if isinstance(response, Exception):
            raise response
        if isinstance(response, tuple):
            delay, response = response
            await asyncio.sleep(delay)
        return response

    async def close(self):
        pass


def collect(*responses, timeout=3):
    port = Steps(*responses)
    result = asyncio.run(vllm.VllmCollector(model(), port, timeout=timeout).collect())
    expected = [(URL + "/v1/models", None), (URL + "/metrics", {"Accept": "text/plain"})]
    assert [(url, headers) for url, _, headers in port.calls] == expected[:len(responses)]
    assert 0 < port.calls[-1][1] <= port.calls[0][1] <= timeout
    return result


CATALOG = vllm.HttpResponse(200, MODELS)
PROM = vllm.HttpResponse(200, METRICS)


def test_http_response_does_not_reproduce_server_echoed_credentials():
    """P-CFG-015."""
    response = vllm.HttpResponse(401, b"Rejected Authorization: Bearer PRIVATE")
    assert "PRIVATE" not in str(response) and "PRIVATE" not in repr(response)


def test_two_step_request_without_authorization_or_version_and_one_shared_budget():
    """P-BSL-001, P-ERR-006."""
    sample(collect(CATALOG, PROM))
    failed(collect((0.15, CATALOG), timeout=0.05), ErrorKind.TIMEOUT, "collection.timeout")
    failed(collect((0.12, CATALOG), (0.15, PROM), timeout=0.2), ErrorKind.TIMEOUT, "collection.timeout")


@pytest.mark.parametrize("step", [1, 2])
@pytest.mark.parametrize("problem, kind, code", [
    (TimeoutError("PRIVATE"), ErrorKind.TIMEOUT, "collection.timeout"),
    (ConnectionRefusedError("PRIVATE"), ErrorKind.UNAVAILABLE, "source.unavailable"),
    (ConnectionResetError("PRIVATE"), ErrorKind.UNAVAILABLE, "source.unavailable"),
    (vllm.HttpBodyTooLargeError(), ErrorKind.PARSE, "response.invalid"),
    (401, ErrorKind.PERMISSION, "access.denied"), (403, ErrorKind.PERMISSION, "access.denied"),
    (404, ErrorKind.NOT_FOUND, "object.not_found"),
    *((status, ErrorKind.UNAVAILABLE, "source.unavailable") for status in (204, 301, 302, 307, 500, 503)),
])
def test_transport_errors_are_sanitized_and_stop_immediately(step, problem, kind, code):
    """P-CFG-015, P-ERR-006."""
    response = vllm.HttpResponse(problem, b"PRIVATE") if isinstance(problem, int) else problem
    failed(collect(response) if step == 1 else collect(CATALOG, response), kind, code)


@pytest.mark.parametrize("body", [
    b"\xff", b'{"broken":', b'{"data":[],"data":[]}', b'{"data":[{"id":"a","id":"b"}]}',
    b'[]', b'{}', b'{"data":null}', b'{"data":{}}', b'{"data":[1]}', b'{"data":[{}]}',
    b'{"data":[{"id":null}]}', b'{"data":[{"id":42}]}',
    json.dumps({"data": [{"id": NAME}, {"id": False}]}).encode(),
])
def test_invalid_catalog_never_fetches_metrics(body):
    """P-ERR-007."""
    failed(collect(vllm.HttpResponse(200, body)))
    failed(parse(METRICS, catalog=body))


def test_oversized_catalog_and_missing_identity_never_fetch_metrics():
    """P-ERR-007. A matching models[] entry cannot substitute for data[].id."""
    oversized = MODELS.ljust(2 * 1024 * 1024 + 1)
    failed(collect(vllm.HttpResponse(200, oversized)))
    for catalog in (b'{"data":[]}', MODELS.replace(NAME.encode(), NAME.upper().encode(), 1)):
        failed(collect(vllm.HttpResponse(200, catalog)), ErrorKind.NOT_FOUND, "object.not_found")
        failed(parse(METRICS, catalog=catalog), ErrorKind.NOT_FOUND, "object.not_found")

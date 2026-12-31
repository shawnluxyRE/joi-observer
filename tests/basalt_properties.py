"""Explicit offline suite: python -m pytest tests/basalt_properties.py (requires Hypothesis 6)."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from hypothesis import example, given, settings, strategies as st
import pytest

from basalt_samples import MODELS, NAME, metrics, state_line
from joi_observer.collectors.vllm import parse_basalt_scrape
from joi_observer.config import AppConfig, ConfigError, ModelConfig, ModelEngine, ModelType, load_config
from joi_observer.data.state import MonitorState
from joi_observer.data.vllm import make_vllm_spec
from joi_observer.ipc.protocol import build_metadata, decode_envelope, encode_envelope, SnapshotEnvelope
from joi_observer.tui.layout import Region, ViewSelection
from joi_observer.tui.vllm import vllm_cells
from test_basalt_views import display


CHAT = ModelConfig("chat", ModelType.CHAT, NAME, "http://offline.invalid", engine=ModelEngine.BASALT)
READY = ("idle", "reading", "generating")
UNREADY = ("loading", "asleep", "unloaded")
COUNT = st.integers(min_value=0, max_value=10**20)


def parse(raw):
    return parse_basalt_scrape(CHAT, models=MODELS, metrics=raw)


@given(st.one_of(st.none(), COUNT, st.just(0), st.just(-1)),
       st.one_of(st.none(), COUNT, st.just(0), st.just(-1)))
def test_optional_capacity_never_turns_invalid_kv_into_a_healthy_gap(used, capacity):
    """P-BSL-010..014. The presence of a capacity changes the validity domain."""
    result = parse(metrics(used=used, capacity=capacity))
    valid = (used is None or used >= 0) if capacity is None else used is not None and 0 <= used <= capacity
    assert not result.unready
    if not valid:
        assert result.observation is None and result.failure.code == "response.invalid"
    else:
        assert result.failure is None
        sample, = result.observation.engines
        assert sample.kv_cache_fraction == (used / capacity if capacity else None)


@given(st.dictionaries(st.sampled_from(READY + UNREADY + ("future",)), st.integers(0, 2), min_size=1),
       st.booleans())
def test_active_state_is_order_independent_and_precedes_payload_validation(states, bad_core):
    """P-BSL-003, P-ERR-001/009. Only one known state can be active."""
    core = metrics(state=None, running="1.25" if bad_core else "1.0")
    flags = [state_line(name, f"{value}e0") for name, value in states.items()]
    result = parse(b"".join(flags) + core)
    assert result == parse(core + b"".join(reversed(flags)))
    active = [name for name, value in states.items() if value]
    single = len(active) == 1 and sum(states.values()) == 1
    sleeping = single and active[0] in UNREADY
    healthy = single and active[0] in READY and not bad_core
    assert result.unready is sleeping
    assert (result.observation is not None) == healthy
    assert (result.failure is None) == (healthy or sleeping)


@given(st.lists(st.tuples(st.sampled_from(("ready", "ready", "sleep", "fault")),
                          COUNT, COUNT, st.integers(1, 10)), min_size=2, max_size=12))
def test_rates_compare_only_adjacent_ready_samples_in_each_counter_group(events):
    """P-BSL-007, P-ERR-010..015. The display freezes, but baselines do not survive a gap."""
    now = 0
    state = MonitorState((make_vllm_spec(CHAT),), clock=lambda: now)
    previous = None
    visible = (None, None)
    for status, generation, prompt, elapsed in events:
        now += elapsed
        if status == "ready":
            raw = metrics(prompt=f"{prompt}.0", generation=f"{generation}e0")
            current = (generation, prompt)
            visible = tuple((v - previous[i]) / elapsed if previous and v >= previous[i] else None
                            for i, v in enumerate(current))
            previous = current
        else:
            raw = state_line("loading") if status == "sleep" else metrics(used=2, capacity=1)
            previous = None
        state.accept(parse(raw), sampled_at=now)
        item, = state.snapshot().objects
        values = {field.name: field.value for field in item.metrics}
        assert item.stale == (status != "ready")
        assert (item.history[-1].metrics is None) == item.stale
        assert (values["decode_rate"], values["prefill_rate"]) == visible


@given(count=st.integers(0, 1000), elapsed=st.one_of(st.just(0), st.integers(0, 1000)))
@example(count=0, elapsed=0)
@example(count=1, elapsed=0)
@example(count=16, elapsed=1)
def test_queue_caption_depends_on_observations_even_when_duration_is_zero(count, elapsed):
    """R5-R4-002, P-BSL-005. Exercise an empty interval, zero mean and decimal rounding."""
    metadata = build_metadata(AppConfig(models=(CHAT,), mount_points=()), hostname="test", system="Linux")
    state = MonitorState((make_vllm_spec(CHAT),), clock=lambda: 1)
    state.accept(parse(metrics(queue=(7, 5))), sampled_at=0)
    duration = elapsed if count else 0
    state.accept(parse(metrics(queue=(7 + duration, 5 + count))), sampled_at=1)
    frame = SnapshotEnvelope("test", "cfg", 1, 1, metadata, state.snapshot())
    received = decode_envelope(encode_envelope(frame))
    item, = received.snapshot.objects
    mean = next(m.value for m in item.metrics if m.name == "queue_seconds")
    assert not item.stale and mean == (duration / count if count else None)
    cells = vllm_cells(received.snapshot, received.metadata, Region("service", 0, 0, 120, 16),
                       ViewSelection(CHAT.id), now=1)
    caption, = (c for c in cells if c.text.startswith("Avg queue "))
    expected = "Avg queue —" if not count else f"Avg queue {display(mean)}s"
    assert (caption.text, caption.role, caption.bold) == (expected, "muted", False)


@settings(deadline=None)
@given(st.text(st.characters(min_codepoint=33, max_codepoint=126), min_size=1, max_size=64),
       st.sampled_from(["", "\n", "\r", "\r\n", "\n\r\n", "\t", " ", "\x00", "密"]),
       st.booleans())
def test_only_file_secrets_strip_trailing_line_endings(key, suffix, from_file):
    """P-CFG-007..015. Accept all visible ASCII, preserve exact bytes and keep credentials private."""
    with TemporaryDirectory() as root:
        path = Path(root) / "config.yaml"
        file = path.with_name("sentinel-secret.key")
        raw = "SENTINEL_" + key + suffix
        model = dict(id="chat", type="chat", engine="basalt", name="test", base_url="http://test.invalid")
        field = "api_key_file" if from_file else "api_key"
        model[field] = str(file) if from_file else raw
        if from_file:
            file.write_bytes(raw.encode())
        path.write_text(json.dumps({"models": [model]}), encoding="utf-8")
        expected = raw.rstrip("\r\n") if from_file else raw
        if expected != "SENTINEL_" + key:
            with pytest.raises(ConfigError) as error:
                load_config(path)
            assert error.value.field == "models[0]." + field
            public = str(error.value)
        else:
            config = load_config(path)
            assert config.models[0].api_key == expected
            public = repr(config) + repr(build_metadata(config, hostname="host", system="Ubuntu"))
        assert "SENTINEL_" not in public and file.name not in public

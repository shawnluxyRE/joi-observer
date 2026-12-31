"""The same IPC frames feed TUI cells and the real /api/live NDJSON browser fixture.

P-CFG-016/017, P-BSL-002/005/006/010..016, P-ERR-003/004/010..012/014/015.
"""

import asyncio
from dataclasses import dataclass, replace
from decimal import Decimal, ROUND_HALF_UP
import json

import pytest

from basalt_pipeline import Sources, assert_public, write_config
from basalt_samples import NAME, metrics, state_line
from joi_observer.config import load_config
from joi_observer.ipc.client import SnapshotClient
from joi_observer.ipc.protocol import FRAME_HEADER_BYTES, SnapshotEnvelope, build_metadata, encode_envelope
from joi_observer.tui.layout import HostInfo, TerminalSize, ViewSelection, compose_frame
from joi_observer.web.app import create_app
from test_hardware_view import UUIDS, gpu, inventory
from test_snapshot_pipeline import PipelineConnector, PipelineStream, WALL_NOW, values
from test_vllm_view import braille_points, row, scan_x, slot_text
from test_web_api import HttpRequest, lifespan


@dataclass(frozen=True)
class Round:
    time: int
    response: int | bytes
    status: str
    expected: tuple
    curves: int = 0
    dots: int = 0


FIELDS = ("running", "waiting", "total", "decode_rate", "prefill_rate",
          "ttft_seconds", "queue_seconds", "kv_cache_percent")


def rounds(*, first_failure=False):
    """Expected values follow FIELDS order. Chart counts describe separate visible segments."""
    yield Round(0, 503 if first_failure else state_line("unloaded"), "STALE", (None,) * 8)
    yield Round(1, metrics(), "READY", (0, 0, 0, None, None, None, None, None))
    yield Round(2, metrics(state="reading", running=2, generation=120, prompt=600,
                           ttft=(4, 2), queue=(4, 2)), "READY", (2, 0, 2, 120, 600, 2, 2, None), dots=1)
    yield Round(3, metrics(state="generating", running=2, waiting=3, generation=200, prompt=1000,
                           ttft=(9, 3), queue=(9, 3)), "QUEUED", (2, 3, 5, 80, 400, 3, 3, None), 1)
    yield Round(4, metrics(generation=200, prompt=1000, ttft=(9, 3), queue=(9, 3)),
                "READY", (0, 0, 0, 0, 0, 3, 3, None), 1)

    cases = [(250, 1000, 25), (0, None, None), (300, 1000, 30), (107819, None, None),
             (None, None, None), (400, 1000, 40), (0, 0, None), (0, 1000, 0),
             (1, 3, 1 / 3 * 100), (1000, 1000, 100), (250, 1000, 25)]
    for t, (used, capacity, kv) in enumerate(cases, 5):
        raw = metrics(running=1, generation=t * 50, prompt=1000, ttft=(9, 3), queue=(9, 3),
                      used=used, capacity=capacity)
        yield Round(t, raw, "READY", (1, 0, 1, 50, 0, 3, 3, kv), 1)
    yield Round(16, metrics(running=3, used=1, capacity=0), "STALE", (1, 0, 1, 50, 0, 3, 3, 25), 1)

    active = (2, 1, 3, 80, 400, 3, 3, 30)
    for step in range(3):
        raw = metrics(running=4 if step == 0 else 2, waiting=int(step > 0), prompt=100000 + step * 400,
                      generation=20000 + step * 80, used=300, capacity=1000,
                      ttft=(1000 + 3 * step, 200 + step), queue=(1000 + 3 * step, 200 + step))
        yield Round(17 + step, raw, "QUEUED" if step else "READY",
                    active if step else (4, 0, 4, None, None, 3, 3, 30), 1 + int(step == 2), int(step == 1))
    for t, fault in ((20, state_line("loading")), (21, state_line("asleep")), (22, 503),
                     (23, metrics(ttft=(1, 0)))):
        yield Round(t, fault, "STALE", active, 2)
    yield Round(81, state_line("asleep"), "STALE", (2, 1, 3, 80, 400, None, None, 30))
    for step in range(3):
        raw = metrics(running=4, prompt=200000 + step * 100, generation=40000 + step * 30,
                      ttft=(2000 + step, 400 + step), queue=(2000 + 2 * step, 400 + step))
        expected = (4, 0, 4, 30, 100, 1, 2, None) if step else (4, 0, 4, None, None, None, None, None)
        yield Round(82 + step, raw, "READY", expected, int(step == 2), int(step == 1))

    # R5-R4-002, P-BSL-005/006: let old intervals expire before comparing missing, zero and weighted latency.
    yield Round(145, metrics(), "READY", (0, 0, 0, None, None, None, None, None))
    yield Round(146, metrics(generation=50, prompt=100, ttft=(2, 1), queue=(0, 1)),
                "READY", (0, 0, 0, 50, 100, 2, 0.0, None), dots=1)
    yield Round(147, metrics(generation=100, prompt=200, ttft=(4, 2), queue=(1, 3)),
                "READY", (0, 0, 0, 50, 100, 2, 1 / 3, None), curves=1)


def display(num):
    if num is None:
        return "—"
    rounded = Decimal(str(num)).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
    return format(rounded, "f").rstrip("0").rstrip(".")


def check_terminal(envelope, case, fallback):
    data = envelope.snapshot
    frame = compose_frame(data, envelope.metadata, TerminalSize(140, 48),
                          HostInfo("Offline", "Ubuntu"), WALL_NOW, gpu_slots=UUIDS[:4],
                          view=ViewSelection("chat"), monotonic_now=envelope.published_at)
    assert not frame.too_small
    cells = frame.cells
    assert_public("".join(cell.text for cell in cells))
    region = next(r for r in frame.regions if r.name == "service")
    assert slot_text(cells, region.row + 2, 4, 19).strip() == (NAME[:15] if fallback else "DeepSeek-Flash")
    assert slot_text(cells, region.row + 2, 20, 26).strip() == case.status
    header = row(cells, 2, region)
    assert header.startswith(NAME) and header.strip().endswith(case.status)
    for i in range(4):
        assert any(c.text == f"[{i}]" and c.role == ("primary" if i < 2 and not fallback else "muted")
                   for c in cells)

    running, waiting, total, decode, prefill, ttft, queue, kv = case.expected
    for line, expected in ((6, [running, waiting]), (10, [decode, prefill, ttft, kv])):
        numbers = [c for c in cells if c.row == region.row + line and c.column >= 30
                   and c.text.strip() not in ("RUNNING", "WAITING", "│")]
        assert [(c.text, c.bold) for c in numbers] == [(display(v), v is not None) for v in expected]
        if line == 6 and case.status == "QUEUED":
            assert numbers[-1].role == "amber"
    queue_caption = "Avg queue —" if queue is None else f"Avg queue {display(queue)}s"
    for caption in (f"Total {display(total)} seq", queue_caption):
        assert any(c.text == caption and c.role == "muted" and not c.bold for c in cells)
    points = braille_points(cells, region)
    columns = {x for x, _ in points}
    assert (scan_x(envelope.published_at, region) in columns) == (case.status != "STALE" and decode is not None)
    if 16 <= case.time <= 23:
        assert scan_x(1016, region) not in columns and scan_x(1017, region) not in columns
    if case.time == 81:
        assert not points


async def view_records(root, fallback):
    config = load_config(write_config(root, fallback=fallback))
    sources = Sources(root)
    runtime = sources.runtime(config)
    assert runtime.prepare_log()
    metadata = build_metadata(config, hostname="Offline", system="Ubuntu")
    assert metadata.models[0].served_model_name == NAME
    terminal, browser = PipelineStream(), PipelineStream()
    client = SnapshotClient(connector=PipelineConnector(terminal))
    app = create_app(connector=PipelineConnector(browser), clock=lambda: sources.now)
    lines = []
    hardware = (inventory(4, sampled_at=1000), *(gpu(i, sampled_at=1000) for i in range(4)))
    try:
        async with lifespan(app), HttpRequest(app) as page:
            initial_errors = [("vllm", "chat", "unavailable", "source.unavailable")] if fallback else []
            for sequence, case in enumerate(rounds(first_failure=fallback), 1):
                snapshot = await sources.sample(case.time, case.response)
                item = snapshot.objects[0]
                assert item.stale == (case.status == "STALE")
                assert tuple(values(item)[key] for key in FIELDS) == case.expected
                assert (item.history[-1].metrics is None) == item.stale
                full = replace(snapshot, objects=(*snapshot.objects, *hardware))
                frame = encode_envelope(SnapshotEnvelope("host", "cfg", sequence, sources.now, metadata, full))
                assert_public(str(frame))
                terminal.deliver(frame)
                browser.deliver(frame)
                if sequence == 1:
                    await client.connect()
                    status, response = await page.response()
                    assert status == 200
                    headers = {k.decode(): v.decode() for k, v in response.items()}
                line = await page.line()
                assert line == frame[FRAME_HEADER_BYTES:] + b"\n"
                assert json.loads(line)["protocol_version"] == 1
                lines.append(line.decode())
                async with asyncio.timeout(1):
                    while client.envelope().sequence != sequence:
                        await asyncio.sleep(0)
                check_terminal(client.envelope(), case, fallback)
                if case.time < 16:
                    assert len(sources.errors()) == len(initial_errors)
            sources.check_requests(rounds=len(lines))
            assert [(r["collector"], r["object_id"], r["kind"], r["code"]) for r in sources.errors()] == initial_errors + [
                ("vllm", "chat", "parse", "response.invalid"),
                ("vllm", "chat", "unavailable", "source.unavailable"),
                ("vllm", "chat", "parse", "response.invalid")]
    finally:
        await client.close()
        await runtime.close()
    return headers, lines


@pytest.mark.parametrize("fallback", [True, False])
def test_tui_and_web_share_authoritative_model_history(tmp_path, fallback):
    asyncio.run(view_records(tmp_path, fallback))

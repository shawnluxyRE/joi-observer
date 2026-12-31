"""P-CFG-001..004/007..009/015..018, P-BSL-001/002/017/018 and P-UI-012."""

import asyncio
from dataclasses import replace
from datetime import datetime
from pathlib import Path
import time

import httpx
import pytest
import yaml

from basalt_pipeline import Sources, assert_no_secrets, assert_public, write_config
from basalt_samples import METRICS, NAME, metrics
from joi_observer.cli import run_command
from joi_observer.config import example_config_path, load_config
from joi_observer.ipc.client import ConnectionFailure, SnapshotClient
from joi_observer.ipc.protocol import decode_envelope
from joi_observer.service import CollectorService, InstanceLease
from joi_observer.tui.session import TuiClientSession
from joi_observer.web.app import create_app
from test_client_cli_contract import environment
from test_client_session import MemoryTerminal
from test_service_contract import MemoryListener, MemoryPeer, until
from test_snapshot_pipeline import values
from test_vllm_collector import value_changed, without_samples
from test_web_api import HttpRequest, lifespan
from test_web_pipeline import MountedEndpoint, browser_revision


def test_readme_and_package_document_the_same_model_configuration():
    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
    comments = "\n".join(line for line in example_config_path().read_text(encoding="utf-8").splitlines()
                         if line.lstrip().startswith("#"))
    for word in ("engine", "vllm", "basalt", "chat", "api_key", "api_key_file"):
        assert word in readme and word in comments
    for word in ("4096", "8192", "owner", "permission"):
        assert word in comments
    for word in ("绝对路径", "读取", "joi-observer", "重启", "MODELS"):
        assert word in readme
    navigation = readme.split("## 模型导航与键位")[1]
    assert "Models" in navigation and "vLLM" not in navigation


@pytest.mark.parametrize("mode", ["example", "default", "explicit", "mixed"])
def test_cli_service_publishes_original_example_and_mixed_sources(tmp_path, mode):
    deps, *_ = environment(tmp_path)
    assert run_command(["--example-config"], dependencies=deps) == 0
    original = Path(deps.stdout.getvalue().strip())
    assert original.is_absolute()
    prior = original.read_bytes()
    path = tmp_path / "config.yaml"
    path.write_bytes(prior)
    if mode == "mixed":
        write_config(tmp_path)
    elif mode != "example":
        path.write_bytes(prior.replace(b"/var/lib/joi-observer", str(tmp_path).encode()))
    raw = path.read_bytes()
    sources = Sources(tmp_path, mixed=mode == "mixed")
    sources.now = time.monotonic()
    listener, peer = MemoryListener(), MemoryPeer()

    class OneRound(CollectorService):
        async def run(self, stop):
            listener.peers.put_nowait(peer)
            host = asyncio.create_task(super().run(stop))
            try:
                await until(lambda: peer.frames and decode_envelope(peer.frames[-1]).snapshot.revision >= 3,
                            host, timeout=3)
            finally:
                stop.set()
                await host

    def service(selected, endpoint):
        return OneRound(selected, endpoint=endpoint, runtime_factory=sources.runtime,
                        lease=InstanceLease(tmp_path / "lock"), listener=listener)

    args = ["service", "--socket", str(tmp_path / "socket")]
    if mode != "default":
        args += ["--config", str(path)]
    assert run_command(args, dependencies=replace(deps, service_factory=service)) == 0, deps.stderr.getvalue()
    assert not deps.stderr.getvalue() and path.read_bytes() == raw and original.read_bytes() == prior
    assert not sources.errors()
    sources.check_requests()
    frame = decode_envelope(peer.frames[-1])
    assert frame.protocol_version == 1
    assert_public(str(peer.frames))
    assert all(not item.stale and item.sampled_at is not None
               for item in frame.snapshot.objects if item.key.collector == "vllm")
    assert [(m.name, m.served_model_name, m.gpu_ids) for m in frame.metadata.models] == [
        ("DeepSeek-Flash", NAME, ("0", "1")) if mode == "mixed" else ("Flash-Next", "qwen3.8-flash-next", ()),
        ("Embedding", "qwen3-embedding-4b", ()), ("Reranker", "qwen3-reranker-0.6b", ()),
    ]


async def watch_service_restart(tmp_path, show=None):
    path = write_config(tmp_path)
    key = tmp_path / "private-key-file"
    previous_instance = None

    async def run_version(version):
        nonlocal previous_instance
        listener = MemoryListener()
        sources = Sources(tmp_path, version=version)
        sources.now = time.monotonic() - 5
        host = CollectorService(path, runtime_factory=sources.runtime, listener=listener,
                                lease=InstanceLease(tmp_path / "lock"))
        stop = asyncio.Event()
        running = asyncio.create_task(host.run(stop))
        terminal = MemoryTerminal(["down", "t", "up", "t"] * 2)
        client = SnapshotClient(connector=MountedEndpoint(listener), retain_body=True)
        session = TuiClientSession(client, terminal)
        web = MountedEndpoint(listener)
        app = create_app(connector=web)
        try:
            await until(lambda: hasattr(sources, "state") and sources.state.snapshot().revision == 3, running)
            path.chmod(0)
            key.chmod(0)
            ui = asyncio.create_task(session.run())
            async with lifespan(app), HttpRequest(app) as tab1, HttpRequest(app) as tab2:
                for tab in (tab1, tab2):
                    assert (await tab.response())[0] == 200
                await until(lambda: terminal.frames and not terminal.keys, ui)
                first, second = await asyncio.gather(browser_revision(tab1, 3), browser_revision(tab2, 3))
                assert first["snapshot"] == second["snapshot"]
                assert first["protocol_version"] == 1 and len(web.connections) == 1
                assert first["instance_id"] == client.envelope().instance_id != previous_instance
                previous_instance = first["instance_id"]
                assert all(len(item.history) == 1 for item in client.snapshot().objects)
                assert all(len(item["history"]) == 1 for item in first["snapshot"]["objects"])
                assert {frame.theme for frame in terminal.frames} == {"hologram", "moonlight"}
                assert_public(repr(terminal.frames))
                assert_public(str(first))
                assert_public(str(client.wire_publication()[1]))
                assert all(set(m) == {"id", "type", "name", "served_model_name", "gpu_ids",
                                      "explicit_port", "effective_port"} for m in first["metadata"]["models"])
                if show:
                    await show(version, 0, [first, second])
                sources.check_requests()
                path.chmod(0o600)
                key.chmod(0o640)
                if version == 1:
                    write_config(tmp_path, 2)
                    for offset in (1, 2):
                        if offset == 2:
                            key.unlink()
                            path.unlink()
                        sources.now += 1
                        revision = 3 * (1 + offset)
                        frames = await asyncio.gather(*(browser_revision(tab, revision) for tab in (tab1, tab2)))
                        for frame in frames:
                            assert frame["instance_id"] == previous_instance
                            assert all(not o["stale"] for o in frame["snapshot"]["objects"])
                        if show:
                            await show(version, offset, frames)
                        await until(lambda: client.snapshot().revision == revision, ui)
                        sources.check_requests(rounds=1 + offset)
                    write_config(tmp_path, 2)
                stop.set()
                await running
                await asyncio.gather(tab1.finish(), tab2.finish())
                with pytest.raises(ConnectionFailure):
                    await ui
                assert terminal.events == ["enter", "restore"]
                assert len(web.connections) == len(client.connector.connections) == 1
                assert not sources.errors()
        finally:
            stop.set()
            await running
            await session.close()

    await run_version(1)
    await run_version(2)


def test_running_service_keeps_keys_frozen_and_new_sessions_start_fresh(tmp_path):
    asyncio.run(watch_service_restart(tmp_path))
    path = tmp_path / "config.yaml"
    key = tmp_path / "private-key-file"
    deps, *_ = environment(tmp_path)

    def service(selected, endpoint):
        return CollectorService(selected, lease=InstanceLease(tmp_path / "lock"),
                                listener=MemoryListener(), runtime_factory=lambda _: pytest.fail("old config reused"))

    for invalid in (key, path):
        deps.stderr.seek(0)
        deps.stderr.truncate()
        invalid.write_text("invalid secret [\n", encoding="utf-8")
        assert run_command(["service", "--config", str(path)],
                           dependencies=replace(deps, service_factory=service)) == 2
        message = deps.stderr.getvalue()
        if invalid == key:
            assert "models[1].api_key_file" in message
        assert_no_secrets(message)
        assert "invalid secret" not in message


def test_independent_vllm_version_and_partial_kv_failure_alongside_basalt(tmp_path):
    async def run():
        sources = Sources(tmp_path)
        runtime = sources.runtime(load_config(write_config(tmp_path, coexist=True)))
        assert runtime.prepare_log()
        try:
            first = await sources.sample(0, METRICS)
            assert len(first.objects) == 4 and all(not item.stale for item in first.objects)
            sources.check_requests()
            other = sources.replies[8003]
            full = other["/metrics"]
            other["/metrics"] = without_samples(value_changed(full, "vllm:num_requests_running", 2),
                                                "vllm:kv_cache_usage_perc")
            changed = await sources.sample(1, metrics(used=107819))
            assert [item.stale for item in changed.objects] == [False, False, False, True]
            assert values(changed.objects[-1])["running"] == 2
            assert values(changed.objects[-1])["kv_cache_percent"] == values(first.objects[-1])["kv_cache_percent"]
            assert values(changed.objects[0])["kv_cache_percent"] is None
            other["/metrics"] = full
            await sources.sample(2, METRICS)
            version = other["/version"]
            other["/version"] = b'{"version":"0.32.0"}'
            mismatch = await sources.sample(3, METRICS)
            assert [i.stale for i in mismatch.objects] == [False, False, False, True]
            other["/version"] = version
            fault = await sources.sample(4, 503)
            assert [i.stale for i in fault.objects] == [True, False, False, False]
            assert all(i.sampled_at == 1004 for i in fault.objects)
            assert [(r["collector"], r["object_id"], r["code"]) for r in sources.errors()] == [
                ("vllm", "other", "response.invalid"), ("vllm", "other", "response.invalid"),
                ("vllm", "chat", "source.unavailable")]
        finally:
            await runtime.close()

    asyncio.run(run())


@pytest.mark.parametrize("step", ["/v1/models", "/metrics"])
@pytest.mark.parametrize("fault,kind,code,reason", [
    (401, "permission", "access.denied", "Permission denied."),
    (403, "permission", "access.denied", "Permission denied."),
    (404, "not_found", "object.not_found", "Configured object was not found."),
    (307, "unavailable", "source.unavailable", "Data source is unavailable."),
    (500, "unavailable", "source.unavailable", "Data source is unavailable."),
    (httpx.ReadTimeout("SENTINEL"), "timeout", "collection.timeout", "Collection timed out."),
    (httpx.ReadError("SENTINEL"), "unavailable", "source.unavailable", "Data source is unavailable."),
    (b"bad{SENTINEL", "parse", "response.invalid", "Invalid collection response."),
])
def test_model_failure_freezes_and_logs_a_single_safe_record(tmp_path, step, fault, kind, code, reason, capsys):
    """P-ERR-006..009, P-CFG-015. Both endpoints use identical classifications."""
    async def run():
        sources = Sources(tmp_path)
        runtime = sources.runtime(load_config(write_config(tmp_path)))
        assert runtime.prepare_log()
        try:
            await sources.sample(0, metrics())
            ready = await sources.sample(1, metrics(running=1, generation=50, used=250, capacity=1000))
            sources.requests.clear()
            sources.replies[8000][step] = fault
            for t in (2, 3):
                current = await sources.sample(t, fault if step == "/metrics" else METRICS)
                item = current.objects[0]
                assert item.stale and item.history[-1].metrics is None
                assert item.metrics == ready.objects[0].metrics
                assert not any(o.stale for o in current.objects[1:])
            paths = [r[1] for r in sources.requests if r[0] == 8000]
            assert paths == (["/v1/models"] if step == "/v1/models" else ["/v1/models", "/metrics"]) * 2
            assert all(r[0] != 9000 for r in sources.requests)
            log, = sources.errors()
            datetime.strptime(log.pop("time"), "%Y-%m-%d %H:%M:%S")
            assert log == dict(level="ERROR", collector="vllm", object_id="chat",
                               kind=kind, code=code, reason=reason)
        finally:
            await runtime.close()

    asyncio.run(run())
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("token,ending,mode", [
    (b"!", b"", 0o600), (b"KEY", b"\n", 0o640), (b"KEY", b"\r\n\n", 0o644),
    pytest.param(b"Z" * 4096, b"\r\n" * 2048, 0o640, id="8192-bytes"),
])
def test_file_credentials_reach_only_configured_engines(tmp_path, token, ending, mode):
    """P-CFG-008, P-CFG-009. Resolve a direct path and a relative symlink."""
    path = write_config(tmp_path)
    key = tmp_path / "private-key-file"
    key.write_bytes(token + ending)
    key.chmod(mode)
    doc = yaml.safe_load(path.read_bytes())
    chat = doc["models"][0]
    del chat["api_key"]
    chat["api_key_file"] = str(key)
    path.write_text(yaml.safe_dump(doc), encoding="utf-8")

    async def run():
        sources = Sources(tmp_path)
        sources.tokens = {8000: token.decode(), 8001: token.decode()}
        runtime = sources.runtime(load_config(path))
        assert runtime.prepare_log()
        try:
            frame = await sources.sample(0, METRICS)
            assert all(not item.stale for item in frame.objects)
            assert not sources.errors()
            sources.check_requests()
        finally:
            await runtime.close()

    asyncio.run(run())

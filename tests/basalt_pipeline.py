"""Mixed host sources, with only the HTTP transport and hardware IO replaced."""

import asyncio
import json
from dataclasses import replace

import httpx
import yaml

from basalt_samples import NAME, METRICS, MODELS
from joi_observer.collectors.vllm import AsyncHttpClient, build_vllm_collectors
from joi_observer.config import example_config_path
from joi_observer.data.models import ObjectKey, ObjectSpec
from joi_observer.data.state import MonitorState
from joi_observer.error_log import ErrorLog
from joi_observer.monitor import Monitor
from joi_observer.runtime import CollectorComponents, CollectorRuntime
from test_vllm_full_response_integration import FIXTURES


def write_config(root, version=1, *, fallback=False, coexist=False):
    key = root / "private-key-file"
    key.write_bytes(f"FILE_SENTINEL_{version}\r\n".encode())
    key.chmod(0o640)
    link = root / "sentinel-key-dir" / "sentinel.secret"
    if not link.exists():
        link.parent.mkdir()
        link.symlink_to("../" + key.name)
    document = yaml.safe_load(example_config_path().read_bytes())
    document.update(mount_points=[], containers=[], logging={"directory": str(root)})
    models = document["models"]
    if coexist:
        models.append(dict(models[0], id="other", engine="vllm", base_url="http://127.0.0.1:8003"))
    chat = models[0]
    chat.update(engine="basalt", name="DeepSeek-Flash", served_model_name=NAME,
                gpu_ids=["0", "1"], api_key=f"INLINE_SENTINEL_{version}")
    if fallback:
        chat.update(name=NAME, gpu_ids=[])
        del chat["served_model_name"]
    models[1].update(engine="vllm", api_key_file=str(link))
    path = root / "config.yaml"
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return path


def assert_no_secrets(value):
    for text in ("SENTINEL", "sentinel-key-dir", "sentinel.secret", "private-key-file",
                 "Authorization", "Bearer "):
        assert text not in value


def assert_public(value):
    assert_no_secrets(value)
    assert "api_key" not in value and '"engine"' not in value and "basalt" not in value


class Sources:
    """Independent HTTPX clients share a record of requests on one sampling clock."""

    def __init__(self, root, *, mixed=True, version=1):
        self.root = root
        self.now = 1000.0
        self.requests = []
        self.replies = {}
        self.tokens = {}
        for port, kind in enumerate(("chat", "embedding", "reranker", "chat"), 8000):
            self.replies[port] = {
                "/version": (FIXTURES / f"{kind}-version.json").read_bytes(),
                "/v1/models": (FIXTURES / f"{kind}-models.json").read_bytes(),
                "/metrics": (FIXTURES / f"{kind}-metrics-1.prom").read_bytes(),
            }
        if mixed:
            self.replies[8000] = {"/v1/models": MODELS, "/metrics": METRICS}
            self.tokens = {8000: f"INLINE_SENTINEL_{version}", 8001: f"FILE_SENTINEL_{version}"}

    def respond(self, request):
        port, path = request.url.port, request.url.path
        self.requests.append((port, path, request.method, request.headers.get("Authorization"),
                              request.headers["Accept"], str(request.url)))
        token = self.tokens.get(port)
        if request.headers.get("Authorization") != (f"Bearer {token}" if token else None):
            return httpx.Response(401)
        reply = self.replies[port].get(path, 404)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, int):
            return httpx.Response(reply, content=b"SENTINEL", headers={"Location": "http://127.0.0.1:9000/"})
        return httpx.Response(200, content=reply)

    def check_requests(self, *, rounds=1):
        assert len(self.requests) == rounds * sum(map(len, self.replies.values()))
        for port, replies in self.replies.items():
            seen = [r for r in self.requests if r[0] == port]
            assert [r[1] for r in seen] == list(replies) * rounds
            for _, path, method, auth, accept, url in seen:
                assert method == "GET" and url == f"http://127.0.0.1:{port}{path}"
                assert auth == ("Bearer " + self.tokens[port] if port in self.tokens else None)
                if port == 8000 and path == "/metrics" and "/version" not in replies:
                    assert accept == "text/plain"

    def runtime(self, config):
        def factory():
            return AsyncHttpClient(lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(self.respond), **kw))

        if not any(m.id == "other" for m in config.models):
            self.replies.pop(8003, None)
        self.collectors = build_vllm_collectors(config, http_factory=factory)
        clock = lambda: self.now
        mounts = (ObjectSpec(ObjectKey("storage", f"mount-{i}"), ()) for i, _ in enumerate(config.mount_points))
        docker = (ObjectSpec(ObjectKey("docker", c.id), ()) for c in config.containers)
        self.state = MonitorState((*mounts, *docker, *(c.spec for c in self.collectors)), clock=clock)
        self.log = ErrorLog(replace(config.logging, directory=self.root))
        updates = asyncio.Event()
        self.monitor = Monitor(self.collectors, self.state, self.log, clock=clock,
                               interval=config.sample_interval, timeout=config.collection_timeout,
                               on_update=updates.set)
        return CollectorRuntime(config, components=CollectorComponents(self.state, self.monitor, self.log, updates))

    async def sample(self, offset, raw):
        self.now = 1000.0 + offset
        self.replies[8000]["/metrics"] = raw
        async with asyncio.timeout(2):
            until = self.state.snapshot().revision + len(self.collectors)
            while self.state.snapshot().revision < until:
                await self.monitor.poll()
        assert await self.log.flush()
        return self.state.snapshot()

    def errors(self):
        path = self.root / "error.log"
        raw = path.read_text(encoding="utf-8") if path.exists() else ""
        assert_public(raw)
        return [json.loads(line) for line in raw.splitlines()]

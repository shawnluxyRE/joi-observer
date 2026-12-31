"""P-BSL-006/011/013/016/018, P-CFG-017, P-ERR-004/011/015. Run with dashboard_browser.py."""

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time

import pytest

from dashboard_browser import observe_document


@pytest.mark.parametrize("width,height", [(1280, 900), (390, 844)])
@pytest.mark.parametrize("fallback", [False, True])
def test_basalt_live_dashboard(tmp_path, monkeypatch, width, height, fallback):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from basalt_samples import NAME
    from test_basalt_views import FIELDS, display, rounds, view_records

    headers, lines = asyncio.run(view_records(tmp_path, fallback))

    async def inspect(command):
        async def evaluate(expression):
            reply = await command("Runtime.evaluate", {
                "expression": expression, "awaitPromise": True, "returnByValue": True,
            })
            assert "exceptionDetails" not in reply, reply.get("exceptionDetails")
            return reply["result"].get("value")

        await command("Emulation.setDeviceMetricsOverride", {
            "width": width, "height": height, "deviceScaleFactor": 1, "mobile": False,
        })
        await evaluate("""new Promise(resolve => {
            const check = () => window.connection ? resolve(true) : setTimeout(check, 10);
            check();
        })""")
        await evaluate("""window.readDashboard = async line => {
            const get = selector => document.querySelector(selector);
            const all = selector => [...document.querySelectorAll(selector)];
            const old = get('#detail h2');
            window.connection.enqueue(new TextEncoder().encode(line));
            for (let i = 0; i < 100 && old === get('#detail h2'); i++)
                await new Promise(resolve => setTimeout(resolve, 10));
            if (!get('#detail h2') || old === get('#detail h2')) throw Error('no dashboard update');
            await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
            const label = get('[data-model-id="chat"] .model-name');
            const graph = get('#detail svg');
            return {
                requests: window.requests,
                confidential: /SENTINEL|sentinel-key-dir|sentinel\\.secret|api_key|Bearer |basalt/i.test(
                    document.documentElement.outerHTML),
                identity: [label.textContent, label.title, get('#detail h2').textContent],
                states: [get('[data-model-id="chat"] .model-state'), get('#detail .model-state')].map(n => n.textContent),
                values: Object.fromEntries(all('#detail [data-metric]').map(n => [n.dataset.metric, n.textContent])),
                queue: all('.queue-caption').at(-1).textContent,
                kv: ['title', 'fontWeight'].map((key, i) => {
                    const node = get('[data-metric="kv_cache_percent"]');
                    return i ? getComputedStyle(node)[key] : node[key];
                }),
                linked: all('[data-gpu-id]').map(n => n.dataset.linked),
                warn: get('[data-metric="waiting"]').classList.contains('warn'),
                chart: ['curve', 'area', 'point'].map(x => graph.querySelectorAll('[data-' + x + ']').length),
                zero: Math.abs(Number(graph.querySelector('[data-curve]')?.getAttribute('d').split(' ').at(-1))
                    - (graph.viewBox.baseVal.height - 21)) < 0.02
            };
        }""")
        for case, line in zip(rounds(first_failure=fallback), lines, strict=True):
            page = await evaluate(f"readDashboard({json.dumps(line)})")
            assert page["requests"] == ["/api/live"] and not page["confidential"]
            alias = NAME if fallback else "DeepSeek-Flash"
            assert page["identity"] == [alias, alias, NAME]
            assert page["states"] == [case.status] * 2
            assert page["linked"] == (["false"] * 4 if fallback else ["true", "true", "false", "false"])
            assert page["warn"] == (case.status == "QUEUED")
            for field, value in zip(FIELDS, case.expected, strict=True):
                if field == "queue_seconds":
                    assert page["queue"] == ("Avg queue —" if value is None else f"Avg queue {display(value)} s")
                else:
                    assert page["values"][field] == display(value), (case.time, field, page)
            kv = case.expected[-1]
            assert page["kv"][0] == ("—" if kv is None else str(kv))
            assert (page["kv"][1] == "400") == (kv is None)
            assert page["chart"] == [case.curves, case.curves, case.dots], (case.time, page)
            if case.time == 4:
                assert page["zero"]
                for _ in range(2):
                    for key in ("ArrowDown", "t", "ArrowUp", "t"):
                        await command("Input.dispatchKeyEvent", {"type": "keyDown", "key": key})
                        await command("Input.dispatchKeyEvent", {"type": "keyUp", "key": key})
                    assert await evaluate("document.querySelector('#detail h2').textContent") == NAME

    observe_document(tmp_path, {"scene": "mixed", "headers": headers}, interact=inspect)


def test_two_documents_and_tui_share_one_sampling_schedule_across_restart(tmp_path, monkeypatch):
    """P-CFG-018, P-BSL-018. Relay two ASGI streams to two pages while the TUI is active."""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from test_basalt_service import watch_service_restart

    async def inspect(command):
        async def evaluate(expression):
            reply = await command("Runtime.evaluate", {
                "expression": expression, "awaitPromise": True, "returnByValue": True, "userGesture": True,
            })
            assert "exceptionDetails" not in reply, reply.get("exceptionDetails")
            return reply["result"].get("value")

        async def show(version, offset, frames):
            if not offset:
                if version == 2:
                    await evaluate("other.close()")
                    await command("Page.reload", {})
                await evaluate("""new Promise(resolve => {
                    const wait = () => window.connection ? resolve(true) : setTimeout(wait, 10);
                    wait();
                })""")
                assert await evaluate("""window.other = window.open('page.html', 'second');
                    !!window.other""")
                await command("Page.bringToFront", {})
                await evaluate("""window.present = async (win, line) => {
                    while (!win.connection) await new Promise(resolve => setTimeout(resolve, 10));
                    const get = s => win.document.querySelector(s);
                    const old = get('#detail h2');
                    win.connection.enqueue(new TextEncoder().encode(line));
                    while (old === get('#detail h2')) await new Promise(resolve => setTimeout(resolve, 10));
                    const initial = get('#dashboard').dataset.theme;
                    get('[data-model-id="embedding"]').click();
                    get('#theme').click();
                    const changed = get('#dashboard').dataset.theme !== initial &&
                        get('#detail h2').textContent === 'qwen3-embedding-4b';
                    get('[data-model-id="chat"]').click();
                    return changed && get('#detail h2').textContent === 'deepseek-v4.1-flash' &&
                        win.requests.join() === '/api/live' &&
                        !/SENTINEL|api_key|private-key-file|sentinel-key-dir/i.test(win.document.documentElement.outerHTML);
                }""")
            lines = [json.dumps(frame) + "\n" for frame in frames]
            assert await evaluate("Promise.all([present(window," + json.dumps(lines[0]) +
                                  "), present(other," + json.dumps(lines[1]) + ")])") == [True, True]

        with TemporaryDirectory() as root:
            await watch_service_restart(Path(root), show)

    headers = {"Content-Type": "application/x-ndjson", "X-Joi-Sent-At": str(time.monotonic())}
    observe_document(tmp_path, {"scene": "multi-client", "headers": headers}, interact=inspect)

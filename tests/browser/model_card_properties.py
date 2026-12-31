"""Explicit Chromium suite. Set NODE_MODULES to a local fast-check 4 / pure-rand 8 installation."""

from importlib.resources import files
import json
import os
from pathlib import Path
import shutil

from chromium_document import run_document
from dashboard_browser import snapshot


def test_model_cards_track_the_current_instance_and_survive_heartbeats(tmp_path):
    """R5-R4-001, P-CFG-018, P-BSL-006. Drive the real renderer through its feed port."""
    packages = Path(os.environ.get("NODE_MODULES", "node_modules"))
    shutil.copytree(packages / "fast-check/lib", tmp_path / "fc")
    rand = packages / "pure-rand"
    shutil.copytree(rand / "lib/esm", tmp_path / "rand")
    exports = json.loads((rand / "package.json").read_text(encoding="utf-8"))["exports"]
    imports = {"pure-rand/" + name[2:]: target["import"].replace("./lib/esm/", "./rand/")
               for name, target in exports.items() if isinstance(target, dict) and "import" in target}

    assets = files("joi_observer.web").joinpath("static")
    for name in ("dashboard.css", "dashboard.js", "logo.svg"):
        (tmp_path / name).write_bytes(assets.joinpath(name).read_bytes())
    html = assets.joinpath("index.html").read_text(encoding="utf-8").replace("/static/__JOI_RELEASE__/", "./")
    html = html.replace("new DashboardBoot(document).start();", "")
    driver = """
    <output id="result">waiting</output>
    <script type="importmap">IMPORT_MAP</script>
    <script type="module">
      const output = document.getElementById("result");
      try {
        const fc = await import("./fc/fast-check.js");
        let deliver, instance = 0;
        const view = new Dashboard(document, {start(fn) { deliver = fn; }, close() {}, setVisible() {}});
        view.start();
        const model = fc.record({
          name: fc.string({minLength: 1, maxLength: 40}).map(s => "模型<" + s + ">"),
          type: fc.constantFrom("embedding", "reranker"),
          explicit_port: fc.option(fc.integer({min: 1, max: 65535}))
        });
        const card = () => document.querySelector('[data-model-id="m1"]');
        const publish = spec => {
          const frame = SAMPLE;
          frame.instance_id = frame.config_revision = String(++instance);
          Object.assign(frame.metadata.models[1], spec, {effective_port: spec.explicit_port ?? 443});
          deliver(frame, performance.now(), null);
          return frame;
        };
        fc.assert(fc.property(model, model, (before, after) => {
          publish(before);
          card().click();
          card().focus();
          const frame = publish(after);
          const button = card(), name = button.querySelector(".model-name");
          const port = after.explicit_port === null ? "" : " / :" + after.explicit_port;
          if (name.textContent !== after.name || name.title !== after.name ||
              button.querySelector(".model-type").textContent !== after.type.toUpperCase() + port ||
              document.activeElement !== button || button.getAttribute("aria-pressed") !== "true")
            throw Error("Card metadata, focus or selection did not follow the new instance");
          deliver({...frame, sequence: 2, published_at: frame.published_at + 1}, performance.now(), null);
          if (card() !== button || card().querySelector(".model-name") !== name)
            throw Error("A heartbeat replaced a click target");
        }), {seed: 20261231, numRuns: 100});
        view.end();
        output.textContent = "passed";
      } catch (error) {
        output.textContent = String(error);
      }
    </script>""".replace("IMPORT_MAP", json.dumps({"imports": imports})).replace(
        "SAMPLE", snapshot(3, state="distinct").replace("<", "\\u003c"))
    path = tmp_path / "cards.html"
    path.write_text(html.replace("</body>", driver + "</body>"), encoding="utf-8")
    run_document(path)

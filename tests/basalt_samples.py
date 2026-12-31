"""Raw R1 bytes and controlled Prometheus samples for dev1-basalt / REQ-001.

Copied from docs/dev-workflow/dev1-basalt/archive/R1/basalt-evidence-20261230T025855Z/.
"""

from pathlib import Path


NAME = "deepseek-v4.1-flash"
FIXTURES = Path(__file__).parent / "fixtures" / "basalt" / "0.11.0"
MODELS = (FIXTURES / "v1-models.json").read_bytes()
METRICS = (FIXTURES / "metrics-prom-1.prom").read_bytes()


def state_line(state, value=1):
    return f'basalt_model_state{{model_name="{NAME}",state="{state}"}} {value}\n'.encode()


def metrics(*, state="idle", running=0, waiting=0, prompt=0, generation=0,
            ttft=(0, 0), queue=(0, 0), used=None, capacity=None):
    """Histogram pairs are cumulative (sum, count). None omits a series."""
    fields = {
        "requests_running": running,
        "requests_waiting": waiting,
        "prompt_tokens_total": prompt,
        "generation_tokens_total": generation,
        "time_to_first_token_seconds_sum": ttft[0],
        "time_to_first_token_seconds_count": ttft[1],
        "request_queue_time_seconds_sum": queue[0],
        "request_queue_time_seconds_count": queue[1],
        "kv_cache_used_tokens": used,
        "kv_cache_capacity_tokens": capacity,
        "decode_tokens_per_second": 9999,
        "prefill_tokens_per_second": 9999,
        "kv_cache_used_tokens_peak": 107819,
        "max_context_tokens": 1048576,
    }
    active = state_line(state) if state is not None else b""
    return active + "".join(
        f'basalt_{field}{{model_name="{NAME}"}} {value}\n'
        for field, value in fields.items() if value is not None
    ).encode() + b'basalt_gpu_memory_used_bytes{gpu="3"} 31555059712\n'

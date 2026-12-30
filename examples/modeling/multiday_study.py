"""Run matched fleet controls, optionally including local Qwen3.5 4B via Ollama."""

import argparse
import json
from http.client import HTTPConnection
from pathlib import Path

from space_env.scaling.multiday import compare
from space_env.simulation.snapshot import atomic_write, canonical_json, digest


class LocalQwen:
    def __init__(self, output):
        self.output = output
        self.calls = 0

    def __call__(self, view):
        prompt = (
            "Select one product for a shared 1 Mbps ground terminal for up to 120 seconds. "
            "Maximize total priority of fully delivered products before deadline. Partial transfers carry over. "
            "Return only the zero-based array index of the chosen product. Current opportunities: "
            + canonical_json(view)
        )
        ids = [r["id"] for r in view["products"]]
        payload = {
            "model": "qwen3.5:4b",
            "think": False,
            "stream": False,
            "messages": [{"role": "user", "content": prompt}],
            "format": {"type": "integer", "enum": list(range(len(ids)))},
            "options": {
                "temperature": 0,
                "seed": 42,
                "num_ctx": 4096,
                "num_predict": 64,
            },
        }
        client = HTTPConnection("127.0.0.1", 11529, timeout=120)
        try:
            client.request(
                "POST",
                "/api/chat",
                canonical_json(payload),
                {"Content-Type": "application/json"},
            )
            response = client.getresponse()
            raw = json.loads(response.read())
        finally:
            client.close()
        atomic_write(
            self.output / f"inference-{self.calls:04}.json",
            canonical_json(
                {"request": payload, "response": raw, "view_sha256": digest(view)}
            ),
        )
        self.calls += 1
        if (
            response.status != 200
            or raw.get("done_reason") != "stop"
            or raw.get("model") != payload["model"]
        ):
            raise ValueError("local inference failed or truncated")
        result = json.loads(raw["message"]["content"])
        if type(result) is not int or not 0 <= result < len(ids):
            raise ValueError("invalid agent selection")
        return ids[result]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--qwen", action="store_true")
    parser.add_argument("--days", type=int, default=2)
    parser.add_argument("--outage-day", type=int)
    args = parser.parse_args()
    print(
        canonical_json(
            compare(
                {"days": args.days, "outage_day": args.outage_day},
                args.output,
                agent=LocalQwen(args.output) if args.qwen else None,
            )
        )
    )


if __name__ == "__main__":
    main()

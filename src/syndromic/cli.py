"""syndromic CLI: generate | run | bench | serve."""

from __future__ import annotations

import argparse
import json


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="syndromic")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("generate", help="fetch ILINet and generate ED visit messages -> data/")
    r = sub.add_parser("run", help="run the daily pipeline (load -> dbt build -> detect) for a date range")
    r.add_argument("start")
    r.add_argument("end", nargs="?")
    sub.add_parser("bench", help="as-of replay of the evaluation year -> reports/bench.json")
    s = sub.add_parser("serve")
    s.add_argument("--port", type=int, default=8610)
    a = p.parse_args(argv)
    if a.cmd == "generate":
        from . import generate, ilinet
        from .pipeline import DATA

        g = generate.generate(ilinet.daily_ili_share(ilinet.fetch(cache=DATA / "ilinet.parquet")))
        for name, df in g.items():
            df.to_parquet(DATA / f"{name}.parquet", index=False)
        print({k: len(v) for k, v in g.items()})
    elif a.cmd == "run":
        import pandas as pd

        from .pipeline import detect, load, transform

        for day in pd.date_range(a.start, a.end or a.start, freq="D"):
            load(day)
            t = transform(day)
            print(json.dumps({**t, "alerts": detect(day)}))
    elif a.cmd == "bench":
        from .bench import main as bench

        r = bench()
        print(json.dumps(r["strategies"], indent=2))
    elif a.cmd == "serve":
        import uvicorn

        uvicorn.run("syndromic.api:app", host="0.0.0.0", port=a.port)


if __name__ == "__main__":
    main()

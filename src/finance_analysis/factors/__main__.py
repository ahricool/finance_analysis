"""Agent CLI. All writes are local unless explicitly importing a reviewed record."""

import argparse
from hashlib import sha256
import json
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pandas as pd

from finance_analysis.core.paths import get_data_dir
from finance_analysis.core.time import utc_now
from finance_analysis.quant.datasets.artifact_store import ArtifactStore
from .registry import REGISTRY
from .research import DEFAULT, fingerprint, run


def execute(source, market, plan, root):
    record = dict(
        id=uuid4().hex,
        market=market,
        created=utc_now().isoformat(),
        plan=plan,
        catalog=[f.metadata() for f in REGISTRY.values()],
        environment=fingerprint(),
    )
    store = ArtifactStore(root)
    try:
        frozen = source.read_bytes()
        record["digest"] = sha256(frozen).hexdigest()
        record["result"] = run(
            pd.read_csv(BytesIO(frozen)), market, **{k: v for k, v in plan.items() if k != "hypothesis"}
        )
        json.dumps(record, allow_nan=False)
    except Exception as exc:
        record.pop("result", None)
        record["failure"] = f"{type(exc).__name__}: {str(exc)[:300]}"
        raise
    finally:
        filename = record["id"] + ".json"
        store.write_json(filename, record)
        print(store.path(filename))
    return record


def main():
    cli = argparse.ArgumentParser()
    sub = cli.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    study = sub.add_parser("run")
    study.add_argument("csv", type=Path)
    study.add_argument("market", choices=["CN", "US"])
    study.add_argument("--hypothesis", required=True)
    study.add_argument("--start", required=True)
    study.add_argument("--split", required=True)
    study.add_argument("--keys", nargs="+", default=DEFAULT)
    study.add_argument("--cost", type=float, default=10)
    study.add_argument("--params", type=json.loads, default={})
    study.add_argument("--horizons", type=int, nargs="+", default=[1, 3, 5])
    study.add_argument("--output", type=Path, default=get_data_dir() / "factor-lab" / "runs")
    for name in ("show", "import"):
        sub.add_parser(name).add_argument("file", type=Path)
    args = cli.parse_args()
    if args.cmd == "list":
        print(json.dumps([f.metadata() for f in REGISTRY.values()], ensure_ascii=False, indent=2))
    elif args.cmd == "run":
        plan = {k: getattr(args, k) for k in ("hypothesis", "start", "split", "keys", "cost", "params", "horizons")}
        execute(args.csv, args.market, plan, args.output)
    elif args.cmd == "show":
        print(args.file.read_text())
    else:
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        import os
        from finance_analysis.database.repositories.factor_research import save
        from finance_analysis.interfaces.api.v1.schemas.factors import Record

        record = Record.model_validate_json(args.file.read_text())
        with Session(create_engine(os.environ["DATABASE_URL"])) as db, db.begin():
            save(db, record.model_dump(mode="json", exclude_none=False))


if __name__ == "__main__":
    main()

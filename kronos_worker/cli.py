"""Run one daily forecast task over newline-delimited JSON on stdin/stdout."""

import argparse
import json
import math
import os
import signal
import sys
from contextlib import redirect_stdout
from datetime import datetime, time
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import pandas as pd
from pydantic import BaseModel, Field, FiniteFloat, model_validator

PROTOCOL = 1
MIN_LOOKBACK = 15
MAX_DAILY_LOOKBACK = 240
MAX_DAILY_HORIZON = 10
MODEL_CONTEXT = 512
MAX_BODY = 1_048_576


class Bar(BaseModel):
    timestamp: int
    open: FiniteFloat = Field(gt=0)
    high: FiniteFloat = Field(gt=0)
    low: FiniteFloat = Field(gt=0)
    close: FiniteFloat = Field(gt=0)
    volume: FiniteFloat = Field(ge=0)
    amount: FiniteFloat | None = Field(default=None, ge=0)


class Window(BaseModel):
    symbol: str = Field(min_length=1, max_length=36)
    timezone: str = Field(max_length=64)
    bars: list[Bar] = Field(min_length=MIN_LOOKBACK, max_length=MAX_DAILY_LOOKBACK)
    targets: list[int] = Field(min_length=1, max_length=MAX_DAILY_HORIZON)

    def validate_times(self) -> None:
        stamps = [bar.timestamp for bar in self.bars] + self.targets
        if stamps != sorted(set(stamps)) or stamps[0] <= 0:
            raise ValueError("timestamps must be positive, distinct and ordered")
        zone = ZoneInfo(self.timezone)
        if any(datetime.fromtimestamp(stamp / 1000, zone).time() != time.min for stamp in stamps):
            raise ValueError("daily timestamps must be at market-local midnight")


class Request(BaseModel):
    protocol: int
    interval: Literal["1d"]
    windows: list[Window] = Field(min_length=1, max_length=10)

    @model_validator(mode="after")
    def validate_batch(self):
        if self.protocol != PROTOCOL:
            raise ValueError("unsupported protocol")
        if len({item.symbol for item in self.windows}) != len(self.windows):
            raise ValueError("duplicate symbol")
        if len({(len(item.bars), len(item.targets)) for item in self.windows}) != 1:
            raise ValueError("a batch must use the same lookback and horizon")
        for window in self.windows:
            window.validate_times()
        return self


def prices(frame: pd.DataFrame, timestamps: list[int]) -> list[dict] | None:
    result = []
    rows = frame[["open", "high", "low", "close"]].itertuples(index=False)
    for at, (open_, high, low, close) in zip(timestamps, rows, strict=True):
        if not all(math.isfinite(value) and value > 0 for value in (open_, high, low, close)):
            return None
        # Kronos decodes price channels separately. Wicks must enclose the body.
        result.append({"timestamp": at, "open": open_, "close": close,
                       "high": max(open_, high, close), "low": min(open_, low, close)})
    return result


class Runner:
    def __init__(self, args):
        import torch

        sys.path.insert(0, str(args.source))
        from model import Kronos, KronosPredictor, KronosTokenizer

        if not torch.backends.mps.is_available():
            raise RuntimeError("Kronos requires a working Apple MPS runtime")
        torch.set_num_threads(2)
        torch.set_num_interop_threads(1)
        model = Kronos.from_pretrained(args.model_dir, local_files_only=True).eval()
        tokenizer = KronosTokenizer.from_pretrained(args.tokenizer_dir, local_files_only=True).eval()
        self.predictor = KronosPredictor(model, tokenizer, device="mps", max_context=MODEL_CONTEXT)
        self.identity = {
            "protocol": PROTOCOL, "model": args.model, "weights_revision": args.weights_revision,
            "device": "mps", "release": args.release, "interval": "1d",
        }

    def predict(self, request: Request) -> dict:
        inputs, starts, ends = [], [], []
        for window in request.windows:
            frame = pd.DataFrame([bar.model_dump() for bar in window.bars]).drop(columns="timestamp")
            amount = frame["volume"] * frame[["open", "high", "low", "close"]].mean(axis=1)
            frame["amount"] = pd.to_numeric(frame["amount"]).fillna(amount)
            inputs.append(frame)
            starts.append(pd.Series(pd.to_datetime([bar.timestamp for bar in window.bars], unit="ms", utc=True))
                          .dt.tz_convert(window.timezone))
            ends.append(pd.Series(pd.to_datetime(window.targets, unit="ms", utc=True)).dt.tz_convert(window.timezone))
        frames = self.predictor.predict_batch(inputs, starts, ends, pred_len=len(ends[0]),
                                              sample_count=1, verbose=False)
        predictions = []
        for window, frame in zip(request.windows, frames, strict=True):
            if bars := prices(frame, window.targets):
                predictions.append({"symbol": window.symbol, "bars": bars})
        return {**self.identity, "predictions": predictions}


def run_session(runner, source, output):
    def emit(value):
        print(json.dumps(value, allow_nan=False), file=output, flush=True)

    emit(runner.identity)
    while True:
        # Bound idle time even if an SSH connection disappears without delivering EOF.
        signal.alarm(180)
        line = source.readline(MAX_BODY + 1)
        if not line:
            signal.alarm(0)
            return
        if len(line) > MAX_BODY or not line.endswith(b"\n"):
            raise ValueError("invalid daily batch framing")
        signal.alarm(120)
        emit(runner.predict(Request.model_validate_json(line)))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--tokenizer-dir", type=Path, required=True)
    parser.add_argument("--model", choices=("small", "base", "large"), required=True)
    parser.add_argument("--weights-revision", required=True)
    parser.add_argument("--release", required=True)
    args = parser.parse_args()
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["PYTORCH_ENABLE_MPS_FALLBACK"] = "0"
    output = sys.stdout
    with redirect_stdout(sys.stderr):
        signal.alarm(120)
        run_session(Runner(args), sys.stdin.buffer, output)


if __name__ == "__main__":
    main()

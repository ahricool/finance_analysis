"""Qlib model training task."""

from __future__ import annotations

import json
import logging
from dataclasses import asdict
from typing import Any

from qlib_worker.artifacts import ArtifactStore
from qlib_worker.celery_app import celery_app
from qlib_worker.config import get_worker_config
from qlib_worker.protocol import TrainPayload
from qlib_worker.price_modes import require_forward_adjusted_manifest

logger = logging.getLogger(__name__)


@celery_app.task(name="qlib.model.train", bind=True)
def train_model(self: Any, **raw_payload: Any) -> dict[str, Any]:
    payload = TrainPayload.parse(raw_payload)
    import qlib
    from qlib_worker.datasets import load_features, load_manifest
    from qlib_worker.models.registry import get_runner
    from qlib_worker.models.splits import WalkForwardConfig
    from qlib_worker.models.targets import TargetConfig, build_target
    from qlib_worker.models.training import train_walk_forward

    task_id = str(self.request.id)
    store = ArtifactStore(get_worker_config().artifact_root)
    artifact_uri = store.model_uri(payload.model_key, payload.model_version, payload.model_run_id)
    logger.info(
        "Qlib training started task_id=%s model_run_id=%s artifact_uri=%s",
        task_id,
        payload.model_run_id,
        artifact_uri,
    )
    try:
        runner = get_runner(payload.model_key)
        dataset = store.path_for_uri(payload.dataset_uri)
        manifest = load_manifest(dataset)
        price_mode = require_forward_adjusted_manifest(manifest)
        split_config = WalkForwardConfig.parse(payload.split_config)
        target_config = TargetConfig.for_model(payload.model_key, payload.target_config)
        if target_config.prediction_horizon != split_config.prediction_horizon:
            raise ValueError("target_config prediction_horizon must equal split_config prediction_horizon")
        request_payload = asdict(payload)
        if payload.training_symbols is None:
            # Preserve the digest of schema-v1 tasks already in the queue.
            request_payload.pop("training_symbols")
        else:
            selected = set(payload.training_symbols)
            if not selected.issubset(manifest["symbols"]) or selected.intersection(manifest["benchmark_codes"]):
                raise ValueError("training_symbols must belong to the stock universe of the frozen dataset")
            # Filter Alpha158 before the label join. Predictions still use their own daily universe.
            manifest = {**manifest, "symbols": payload.training_symbols}
        request_payload["feature_config"] = {"base": "Alpha158"}
        request_payload["target_config"] = asdict(target_config)
        request_digest = store.request_digest(request_payload)

        def write(output: Any) -> dict[str, Any]:
            features = load_features(dataset, manifest, payload.feature_config)
            target = build_target(dataset, manifest, target_config)
            panel = features.join(target.rename("label"), how="inner")
            import pandas as pd
            calendar = pd.DatetimeIndex(pd.to_datetime((dataset / "calendars/day.txt").read_text().splitlines()))
            if len(calendar) <= 65:
                raise ValueError("Dataset has insufficient feature warm-up and mature labels")
            panel = panel[panel.index.get_level_values("datetime") >= calendar[60]]
            training = train_walk_forward(
                panel,
                runner,
                payload.parameters,
                split_config,
                output,
                {
                    "dataset_uri": payload.dataset_uri,
                    "model_key": payload.model_key,
                    "runner": runner.name,
                    "runner_version": runner.version,
                },
            )
            metadata = {
                **request_payload,
                "runner": runner.name,
                "runner_version": runner.version,
                "qlib_version": qlib.__version__,
                "actual_parameters": training["actual_parameters"],
                "target_config": asdict(target_config),
                "split_config": training["split_config"],
                "final_training_strategy": training["final_training_strategy"],
                "final_training_end": training["final_training_end"],
                "fold_best_iterations": training["fold_best_iterations"],
                "final_n_estimators": training["final_n_estimators"],
                "price_mode": price_mode,
                "dataset_key": manifest.get("dataset_key"),
                "source_revision": manifest.get("source_revision"),
            }
            (output / "metadata.json").write_text(json.dumps(metadata, indent=2, sort_keys=True), encoding="utf-8")
            return {
                "schema_version": 1,
                "model_run_id": payload.model_run_id,
                "model_key": payload.model_key,
                "metrics": {**training["metrics"], "final_training_end": training["final_training_end"],
                            "label_calendar": "market_sessions_v2", "warmup_sessions": 60},
                "feature_importance": training["feature_importance"],
                "warnings": [*manifest.get("warnings", []), *training.get("warnings", [])],
            }

        result = store.commit_model(artifact_uri, request_digest, write)
        logger.info("Qlib training completed task_id=%s model_run_id=%s", task_id, payload.model_run_id)
        return result
    except Exception:
        logger.exception(
            "Qlib training failed task_id=%s model_run_id=%s artifact_uri=%s",
            task_id,
            payload.model_run_id,
            artifact_uri,
        )
        raise

#!/usr/bin/env python3
"""Observe a YOLO detection run without editing its training implementation.

Launch with the original environment's torch.distributed.run, using four ranks.
The original epochs/LR schedule is retained; --observe-epochs bounds this run.
Logs and FP32 evidence go to --output, separately from the original experiment.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import sys
import time

import torch


def tensor_stats(value):
    source_dtype = str(value.dtype)
    value = value.detach().float()
    half = value.half()
    measurements = torch.stack([
        value.abs().max(), value.abs().mean(), value.norm(),
        torch.count_nonzero(value).float(), torch.isfinite(value).sum().float(),
        torch.count_nonzero(half).float(), torch.isfinite(half).sum().float(),
    ]).cpu().tolist()
    result = dict(zip(("abs_max", "abs_mean", "norm", "nonzero", "finite", "fp16_nonzero", "fp16_finite"),
                      [x if math.isfinite(x) else str(x) for x in measurements]))
    result.update(numel=value.numel(), source_dtype=source_dtype)
    return result


def atomic_save(value, path):
    temporary = path.with_suffix(".tmp")
    torch.save(value, temporary)
    temporary.replace(path)


def make_trainer(options):
    from ultralytics.models.yolo.detect.train import DetectionTrainer
    from ultralytics.utils import RANK
    from ultralytics.utils.torch_utils import unwrap_model

    class DiagnosticTrainer(DetectionTrainer):
        def __init__(self, *args, **kwargs):
            self.diagnostic_root = Path(options.output)
            self.diagnostic_log = (self.diagnostic_root / f"rank-{RANK}.jsonl").open("x", buffering=1)
            self.batch_index = 0
            self.attempt = 0
            self.applied = 0
            self.started = time.monotonic()
            super().__init__(*args, **kwargs)
            self.add_callback("on_pretrain_routine_end", lambda _: self.install_observers())
            self.add_callback("on_train_batch_start", lambda _: self.batch_start())
            self.add_callback("on_train_epoch_end", lambda _: self.epoch_end())
            self.add_callback("on_train_end", lambda _: self.emit("finished"))

        def emit(self, event, **values):
            record = dict(event=event, rank=RANK, epoch=getattr(self, "epoch", -1) + 1,
                          batch=self.batch_index, optimizer_attempt=self.attempt,
                          timestamp=datetime.now(timezone.utc).isoformat(), **values)
            # Assignment/gradient diagnostics must retain non-finite evidence too.
            def serializable(value):
                if isinstance(value, float) and not math.isfinite(value):
                    return str(value)
                if isinstance(value, dict):
                    return {k: serializable(v) for k, v in value.items()}
                if isinstance(value, (list, tuple)):
                    return [serializable(v) for v in value]
                return value
            self.diagnostic_log.write(json.dumps(serializable(record), ensure_ascii=False, allow_nan=False) + "\n")

        def build_optimizer(self, model, *args, **kwargs):
            optimizer = super().build_optimizer(model, *args, **kwargs)
            multiplier = getattr(options, "cls_lr_multiplier", None)
            if multiplier is None:
                return optimizer
            if type(optimizer).__name__ != "MuSGD":
                raise RuntimeError("分类头倍率对照仅支持原配置自动选择的 MuSGD")
            head = unwrap_model(model).model[-1]
            classification = {id(p) for name in ("cv3", "one2one_cv3")
                              for branch in (getattr(head, name, None),) if branch is not None
                              for p in branch.parameters()}
            changes = []
            for index, group in enumerate(optimizer.param_groups):
                ids = {id(p) for p in group["params"]}
                if not ids.intersection(classification):
                    continue
                if not ids.issubset(classification):
                    raise RuntimeError("分类头与其他参数混合，无法执行单变量学习率对照")
                before = group["lr"]
                # Owner build_optimizer creates classification groups at 3x LR.
                group["lr"] *= multiplier / 3
                changes.append(dict(group=index, before=before, after=group["lr"]))
            if not changes:
                raise RuntimeError("未找到分类头优化器参数组")
            self.emit("optimizer_control", cls_lr_multiplier=multiplier, changes=changes)
            return optimizer

        def sampled(self):
            return self.batch_index <= 5 or self.batch_index % options.sample_every == 0

        def tracked_parameters(self, model):
            return {name: value for name, value in model.named_parameters()
                    if (name.startswith("model.22.cv3.") and name.endswith("weight") and value.ndim == 4)
                    or (name.startswith("model.22.cv2.2.") and name.endswith("weight") and value.ndim == 4)}

        def install_observers(self):
            model = unwrap_model(self.model)
            self.tracked = self.tracked_parameters(model)
            if not self.tracked or len(model.model[-1].stride) != 3:
                raise RuntimeError("诊断脚本要求 model.22 为三尺度 YOLOv8 检测头")
            self.groups = {id(p): group for group in self.optimizer.param_groups for p in group["params"]}
            self.widths = [int(self.args.imgsz / stride) ** 2 for stride in model.model[-1].stride.tolist()]
            self.assignment_totals = torch.zeros(3, 3, device=self.device)
            model.criterion = model.init_criterion()
            model.criterion.assigner.register_forward_hook(self.observe_assignment)
            model.model[-1].cv3[2].register_forward_hook(self.observe_p5_logits)
            self.optimizer.register_step_pre_hook(self.before_update)
            self.optimizer.register_step_post_hook(self.after_update)
            self.emit("initialized", optimizer=type(self.optimizer).__name__,
                      amp_enabled=self.amp, gradient_scaler_enabled=self.scaler.is_enabled(),
                      parameters={name: tensor_stats(value) for name, value in self.tracked.items()},
                      optimizer_groups=[{key: group.get(key) for key in
                                         ("lr", "initial_lr", "momentum", "weight_decay", "param_group", "use_muon")}
                                        for group in self.optimizer.param_groups],
                      batches_per_epoch=len(self.train_loader), train_images=len(self.train_loader.dataset),
                      original_epochs=self.args.epochs, observe_epochs=options.observe_epochs)
            if RANK in {-1, 0}:
                self.snapshot("initial_fp32.pt", include_ema=True)
                print(f"DIAGNOSTIC_READY output={self.diagnostic_root}", flush=True)

        def batch_start(self):
            self.batch_index += 1

        def observe_p5_logits(self, _module, _inputs, output):
            if not self.sampled():
                return
            logits = output.detach().float()
            scores_fp32 = logits.sigmoid()
            scores_fp16 = logits.half().sigmoid()
            self.emit("p5_logits", source_dtype=str(output.dtype),
                      logit_min=logits.min().item(), logit_max=logits.max().item(),
                      probability_fp32_max=scores_fp32.max().item(),
                      probability_fp32_nonzero=torch.count_nonzero(scores_fp32).item(),
                      hypothetical_probability_fp16_max=scores_fp16.max().item(),
                      hypothetical_probability_fp16_nonzero=torch.count_nonzero(scores_fp16).item(),
                      numel=logits.numel())

        def observe_assignment(self, _module, inputs, output):
            scores, foreground = output[2].detach().float(), output[3].detach()
            probabilities = inputs[0].detach().float()
            offset = 0
            values = []
            for count in self.widths:
                section = slice(offset, offset + count)
                values.append(torch.stack((foreground[:, section].sum().float(),
                                           scores[:, section].sum(), probabilities[:, section].max())))
                offset += count
            values = torch.stack(values)
            self.assignment_totals[:, :2] += values[:, :2]
            self.assignment_totals[:, 2] = torch.maximum(self.assignment_totals[:, 2], values[:, 2])
            if self.sampled():
                self.emit("assignment", columns=["foreground_count", "target_score_sum", "max_probability"],
                          P3_P4_P5=values.cpu().tolist())

        def before_update(self, _optimizer, _args, _kwargs):
            self.applied += 1
            if not self.sampled():
                return
            self.before_p5 = {name: value.detach().clone() for name, value in self.tracked.items()
                              if name.startswith("model.22.cv3.2.")}
            parameters = {}
            for name, value in self.tracked.items():
                group = self.groups[id(value)]
                state = self.optimizer.state.get(value, {})
                parameters[name] = dict(weight=tensor_stats(value),
                    gradient=tensor_stats(value.grad) if value.grad is not None else None,
                    sgd_momentum=tensor_stats(state["momentum_buffer_SGD"])
                        if "momentum_buffer_SGD" in state else None,
                    muon_momentum=tensor_stats(state["momentum_buffer"])
                        if "momentum_buffer" in state else None,
                    lr=group["lr"], weight_decay=group.get("weight_decay", 0),
                    momentum=group.get("momentum", 0), use_muon=group.get("use_muon", False))
            self.emit("optimizer_pre", parameters=parameters,
                      gradient_stage="after AMP unscale and global clipping")

        def after_update(self, _optimizer, _args, _kwargs):
            if self.sampled():
                self.emit("optimizer_post", P5={name: dict(weight=tensor_stats(value),
                    update=tensor_stats(value.detach() - self.before_p5[name]))
                    for name, value in self.tracked.items() if name in self.before_p5})
                self.before_p5 = {}

        def optimizer_step(self):
            self.attempt += 1
            before_applied = self.applied
            scale = self.scaler.get_scale()
            if self.sampled():
                self.emit("scaled_gradients", scale=scale,
                          P5={name: tensor_stats(value.grad) if value.grad is not None else None
                              for name, value in self.tracked.items() if name.startswith("model.22.cv3.2.")})
            super().optimizer_step()
            if self.sampled() or self.applied == before_applied:
                self.emit("amp", scale_before=scale, scale_after=self.scaler.get_scale(),
                          optimizer_step_applied=self.applied != before_applied)

        def snapshot(self, filename, *, include_ema=False):
            model = unwrap_model(self.model)
            value = dict(epoch=getattr(self, "epoch", -1), model_yaml=model.yaml, names=model.names,
                         train_args=vars(self.args),
                         model_state_dict={k: v.detach().cpu().clone() for k, v in model.state_dict().items()})
            if include_ema and self.ema is not None:
                value["ema_state_dict"] = {k: v.detach().cpu().clone()
                                           for k, v in self.ema.ema.state_dict().items()}
            atomic_save(value, self.diagnostic_root / filename)

        def epoch_end(self):
            self.emit("epoch_end", local_assignment_totals=self.assignment_totals.cpu().tolist(),
                      weights={name: tensor_stats(value) for name, value in self.tracked.items()})
            self.assignment_totals.zero_()
            if RANK in {-1, 0}:
                atomic_save({"epoch": self.epoch,
                             "model": {k: v.detach().cpu().clone() for k, v in self.tracked.items()},
                             "ema": {k: v.detach().cpu().clone() for k, v in
                                     self.tracked_parameters(self.ema.ema).items()}},
                            self.diagnostic_root / f"heads-epoch-{self.epoch + 1:03d}-fp32.pt")
                if (self.epoch + 1 >= options.observe_epochs or
                        time.monotonic() - self.started >= options.max_hours * 3600 or
                        (self.diagnostic_root / "STOP").exists()):
                    self.stop = True
                    self.emit("diagnostic_stop", reason="observation limit or STOP file; original LR schedule retained")

        def save_model(self):
            ema = self.tracked_parameters(self.ema.ema)
            self.emit("before_save", live={name: tensor_stats(value) for name, value in self.tracked.items()},
                      ema={name: tensor_stats(value) for name, value in ema.items()})
            # Capture untouched FP32 values before the owner's half()/nan_to_num_().
            self.snapshot("latest_fp32.pt", include_ema=True)
            if self.best_fitness == self.fitness:
                self.snapshot("best_fp32.pt", include_ema=True)
            result = super().save_model()
            saved = torch.load(self.last, map_location="cpu", weights_only=False)
            saved_model = saved.get("ema") if saved.get("ema") is not None else saved["model"]
            self.emit("after_save", saved={name: tensor_stats(value) for name, value in
                                          self.tracked_parameters(saved_model).items()})
            return result

    return DiagnosticTrainer


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--original-args", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--observe-epochs", type=int, default=10)
    parser.add_argument("--sample-every", type=int, default=50)
    parser.add_argument("--max-hours", type=float, default=1)
    parser.add_argument("--cls-lr-multiplier", type=float, choices=(1, 3),
                        help="Single-variable control for the owner's MuSGD classification LR boost")
    parser.add_argument("--disable-amp", action="store_true", help="Only override the original amp setting to False")
    options = parser.parse_args()
    if options.observe_epochs <= 0 or options.sample_every <= 0 or options.max_hours <= 0:
        parser.error("observation limits must be positive")
    if int(os.environ.get("WORLD_SIZE", "0")) != 4:
        parser.error("必须通过 torch.distributed.run --nproc_per_node=4 启动")
    options.source_root = options.source_root.resolve(strict=True)
    options.original_args = options.original_args.resolve(strict=True)
    options.output = options.output.resolve(strict=True)
    os.chdir(options.source_root)
    sys.path.insert(0, str(options.source_root))
    config_dir = options.output / "ultralytics-config" / ("rank-" + os.environ["RANK"])
    config_dir.mkdir(parents=True, exist_ok=True)
    os.environ["YOLO_CONFIG_DIR"] = str(config_dir)
    os.environ["YOLO_AUTOINSTALL"] = "false"
    from ultralytics.utils import YAML, SETTINGS
    SETTINGS.update({key: False for key in
                     ("sync", "clearml", "wandb", "mlflow", "comet", "neptune", "dvc", "raytune", "tensorboard")
                     if key in SETTINGS})
    overrides = YAML.load(options.original_args)
    overrides.pop("save_dir", None)
    overrides.update(project=str(options.output / "runs"), name="baseline", exist_ok=False, resume=False)
    if options.disable_amp:
        overrides["amp"] = False
    if int(os.environ["RANK"]) == 0:
        sources = ["ultralytics/engine/trainer.py", "ultralytics/optim/muon.py", "ultralytics/utils/loss.py",
                   "ultralytics/utils/tal.py", "ultralytics/nn/tasks.py"]
        (options.output / "manifest.json").write_text(json.dumps(dict(
            original_args=str(options.original_args), overrides=overrides, options=vars(options),
            torch_version=torch.__version__, source_root=str(options.source_root),
            environment={key: os.environ.get(key) for key in ("NCCL_IB_DISABLE", "CUDA_VISIBLE_DEVICES")},
            diagnostic_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            source_hashes={name: hashlib.sha256((options.source_root / name).read_bytes()).hexdigest()
                           for name in sources}), ensure_ascii=False, indent=2, default=str))
    trainer_class = make_trainer(options)
    trainer = trainer_class(overrides=overrides)
    trainer.train()


if __name__ == "__main__":
    main()

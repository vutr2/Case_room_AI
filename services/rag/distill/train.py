"""LoRA fine-tuning of a small model on the teacher data, with MLX-LM (Handout 4, Bài 28).

    uv sync --group distill        # mlx-lm: macOS on Apple Silicon only
    uv run --group distill python -m distill.train distill/configs/extractor-v1.toml

Every setting is in the TOML file, so a run can be repeated. Before training, run.json is written
next to the adapter: the config, the git commit and the start time, so an adapter can always be
traced back to the code and data that made it. The command is a list of arguments (no shell).
Flags were checked against `mlx_lm.lora --help` of mlx-lm 0.32.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import subprocess
import sys
import tomllib
from dataclasses import asdict, dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class TrainConfig:
    """One LoRA run. Paths are relative to services/rag unless absolute."""

    base_model: str
    data_dir: Path
    adapter_dir: Path
    iters: int
    batch_size: int
    learning_rate: float
    lora_layers: int
    seed: int
    max_seq_length: int = 2048
    steps_per_eval: int = 50
    val_batches: int = 25
    grad_checkpoint: bool = True


def load_config(path: Path) -> TrainConfig:
    """Read a TrainConfig from TOML (table [train]); relative paths are resolved from services/rag."""
    with path.open("rb") as f:
        raw = tomllib.load(f)["train"]
    for key in ("data_dir", "adapter_dir"):
        value = Path(raw[key])
        raw[key] = value if value.is_absolute() else ROOT / value
    return TrainConfig(**raw)


def build_lora_command(cfg: TrainConfig) -> list[str]:
    """The mlx_lm.lora command for `cfg`, one list item per argument.

    --mask-prompt: the loss is computed on the assistant turn only, so the model learns to answer,
    not to repeat the long system prompt. --grad-checkpoint trades compute for memory (16 GB).
    """
    command = [
        sys.executable,
        "-m",
        "mlx_lm",
        "lora",
        "--model",
        cfg.base_model,
        "--train",
        "--data",
        str(cfg.data_dir),
        "--adapter-path",
        str(cfg.adapter_dir),
        "--iters",
        str(cfg.iters),
        "--batch-size",
        str(cfg.batch_size),
        "--learning-rate",
        str(cfg.learning_rate),
        "--num-layers",
        str(cfg.lora_layers),
        "--seed",
        str(cfg.seed),
        "--max-seq-length",
        str(cfg.max_seq_length),
        "--steps-per-eval",
        str(cfg.steps_per_eval),
        "--val-batches",
        str(cfg.val_batches),
        "--mask-prompt",
    ]
    if cfg.grad_checkpoint:
        command.append("--grad-checkpoint")
    return command


def git_commit() -> str:
    """The current git commit (with "-dirty" when there are uncommitted changes), or "unknown"."""
    git = ["git", "-C", str(ROOT)]
    try:
        commit = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True, check=True)  # noqa: S603
        dirty = subprocess.run([*git, "status", "--porcelain"], capture_output=True, text=True, check=True)  # noqa: S603
    except (OSError, subprocess.CalledProcessError):
        return "unknown"
    return f"{commit.stdout.strip()}-dirty" if dirty.stdout.strip() else commit.stdout.strip()


def write_run_record(cfg: TrainConfig, command: list[str]) -> Path:
    """run.json in the adapter folder: config, command, git commit, start time (UTC)."""
    cfg.adapter_dir.mkdir(parents=True, exist_ok=True)
    record = {
        "config": {key: str(value) if isinstance(value, Path) else value for key, value in asdict(cfg).items()},
        "command": command,
        "git_commit": git_commit(),
        "started_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
    }
    path = cfg.adapter_dir / "run.json"
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return path


def train(cfg: TrainConfig) -> Path:
    """Write run.json, run mlx_lm.lora with its log streamed to this terminal, return the adapter folder.

    Watch the "Val loss" lines: train loss going down while val loss goes up is overfitting; stop,
    lower `iters`, and train again. Raises CalledProcessError if training fails.
    """
    for name in ("train.jsonl", "valid.jsonl"):
        if not (cfg.data_dir / name).exists():
            raise FileNotFoundError(f"{cfg.data_dir / name} is missing: run python -m distill.dataset first")
    command = build_lora_command(cfg)
    write_run_record(cfg, command)
    subprocess.run(command, cwd=ROOT, check=True)  # noqa: S603  (a list of arguments, no shell)
    return cfg.adapter_dir


def main() -> None:
    """Train with the config file given on the command line."""
    parser = argparse.ArgumentParser(description="LoRA fine-tuning of the student extractor with MLX-LM.")
    parser.add_argument("config", type=Path)
    parser.add_argument("--print", action="store_true", help="print the command and exit")
    args = parser.parse_args()
    cfg = load_config(args.config)
    if args.print:
        print(" ".join(build_lora_command(cfg)))
        return
    print(f"adapter: {train(cfg)}")


if __name__ == "__main__":
    main()

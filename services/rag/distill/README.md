# Distillation: a small local extractor (Handout 4, Bài 27–29)

The teacher is the extraction model in `EXTRACTION_MODEL` (an NVIDIA-hosted Nemotron model in this
setup; check its licence on the model card before using its outputs to train another model). The
student is `mlx-community/Qwen2.5-1.5B-Instruct-4bit` (Apache 2.0), fine-tuned with LoRA on the
teacher's extractions of **synthetic** notes only. No real clinical text is ever used.

All commands run from `services/rag`. `mlx-lm` is in the `distill` dependency group and only
installs on macOS with Apple Silicon (CI on Linux skips it).

## 1. Data (Bài 27)

```bash
uv sync --group distill
# synthetic notes -> ingested -> extracted by the teacher (calls the real model: keep --max-chunks small first)
uv run python -m scripts.generate_synthetic_notes --n 400 --ingest --extract --max-chunks 50
# teacher extractions -> train / valid / test, split by document
uv run python -m distill.dataset
# hand labels for 40 test chunks (the teacher's output is never shown)
uv run streamlit run distill/label_gold.py -- data/distill/test.examples.jsonl
```

## 2. Train (Bài 28)

```bash
uv run --group distill python -m distill.train distill/configs/extractor-v1.toml --print   # the command only
uv run --group distill python -m distill.train distill/configs/extractor-v1.toml
```

`distill/adapters/extractor-v1/run.json` records the config, the git commit and the start time.
Watch `Val loss`: train loss going down while val loss goes up is overfitting. Lower `iters` and
train again. Adapters and fused models are gitignored.

## 3. Fuse (optional) and serve

```bash
# optional: merge the adapter into the base weights, for a faster server
uv run --group distill python -m mlx_lm fuse \
  --model mlx-community/Qwen2.5-1.5B-Instruct-4bit \
  --adapter-path distill/adapters/extractor-v1 \
  --save-path distill/models/extractor-v1

# serve on http://127.0.0.1:8080/v1 (OpenAI protocol), either the fused model ...
uv run --group distill python -m mlx_lm server --model distill/models/extractor-v1 --port 8080
# ... or the base model with the adapter
uv run --group distill python -m mlx_lm server \
  --model mlx-community/Qwen2.5-1.5B-Instruct-4bit \
  --adapter-path distill/adapters/extractor-v1 --port 8080
```

## 4. Use it as the extractor

```bash
EXTRACTION_MODEL=local:default_model LOCAL_LLM_URL=http://127.0.0.1:8080/v1 uv run ...
```

`local:<name>` goes to `app/graph/local_extractor.py`. It sends the same system and user prompts
used in training and validates the answer with Pydantic. A broken answer is retried once with
the error message. The extraction cache key includes the model name, so student and teacher
results never mix.

## 5. Compare student and teacher (Bài 29)

See `evals/results/distill.md`. The decision rule there was written before the first run.

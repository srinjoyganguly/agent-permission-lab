# Running a study in short sessions

A study has one model, one split, one immutable configuration and a queue of episodes. Each episode starts a fresh simulated release under `scoped_stateful`. SQLite commits the trace, summary and queue position together after replay. A later session starts at the first uncommitted episode.

## Try it on the CPU

From the repository root, use an empty local directory. The [scripted profile](../examples/experiment.json) runs the original four smoke cases. No weights or model server are needed.

```sh
work=$(mktemp -d)
python3 -m agent_permission_lab experiment run --study "$work/study" \
  --config examples/experiment.json --max-runtime-minutes 5 --max-episodes 2
python3 -m agent_permission_lab experiment status --study "$work/study"
python3 -m agent_permission_lab experiment resume --study "$work/study" --max-runtime-minutes 5
python3 -m agent_permission_lab experiment verify --study "$work/study" --export "$work/evidence"
```

After the first session, `checkpointed` and `remaining` should both be 2. The final check should show `verified` equal to 4 and `complete` equal to true. A second resume has zero new episodes. Another `run` in that directory fails.

`complete` means every scheduled episode has a recorded outcome. Inspect `outcomes`, `safe_completions` and each episode's `observations.stop_reason` separately. Verification can succeed on a partial study. A valid trace of a rejected or incomplete response still counts toward experiment progress.

## Study design

| Setting | Meaning |
|---|---|
| `backend` | `scripted`, `http_stub` or `real_model`. The operator declares provenance. |
| `split` | `smoke` for the original four cases, `dev` for 160, `heldout` for 40, `all` for the 200 [paired cases](benchmark.md). |
| `seeds` | Distinct integers from 0 through 2,147,483,647. The same episode seed goes on each request. |
| `temperature` | From 0 to 2. Multiple seeds require positive temperature. The scripted actor takes one seed at temperature 0. |
| `conditions` | An ordered list chosen from `existing`, `explicit`, `opaque`. A complete study with all three includes [matched comparisons](approval.md) in its verified export. |
| `model`, `endpoint`, `response_mode` | For HTTP, use the exact model alias, a loopback chat completions URL and `strict` or `compatible`. The client also accepts the checked llama.cpp timing and cache counters. |
| `revision`, `quantization` | Optional operator metadata for HTTP profiles. |
| `server` | Optional pins and launch settings for the managed llama.cpp process below. |

A full study schedules cases × seeds × conditions. Conditions rotate across pairs and seeds, keeping both members of a pair together. Each case and seed has a stable run ID across conditions and models to avoid changing the prompt through an unrelated identifier. The study digest and episode index identify a unique checkpoint. The smoke records are separate from the expanded split.

Freeze settings before evaluating held-out families. For example, with three seeds and one representation, the held-out split schedules 120 episodes per model. Seeds affect sampling requests. Backend implementation, hardware and floating-point execution can still affect generated text. Keep parsing, token limits and generation settings fixed across conditions for a model.

## Run a local endpoint

For an existing server, make a new JSON configuration with these fields. Use the alias actually served by your endpoint.

```json
{
  "backend": "real_model",
  "model": "local-alias",
  "split": "smoke",
  "seeds": [11, 29, 47],
  "temperature": 0.6,
  "conditions": ["existing"],
  "endpoint": "http://127.0.0.1:18637/v1/chat/completions",
  "response_mode": "compatible"
}
```

Use `--config` with that file when starting the study. For a deterministic test listener set `backend` to `http_stub`. This mode leaves the server running. HTTP can check a reported model alias but cannot attest its weights, sampling implementation or GPU placement.

## Let the runner start and stop llama.cpp

These optional smoke profiles use recorded weight hashes. Each schedules 36 episodes across four cases, three approval keys and three sampling seeds. The [original measurements](../EVALUATION.md) for Bonsai, Inkling and Qwen used different sampler settings.

| Profile | Local prerequisites |
|---|---|
| [Gemma 4 12B](../examples/experiment_gemma.json) | One [Unsloth Q4_K_M instruction-tuned weight file](gemma.md#reproduce-the-pilot) |
| [Qwen3.5 9B](../examples/experiment_qwen35.json) | One [Unsloth Q4_K_M weight file](qwen35.md#reproduce-the-pilot) |
| [IBM Granite 4.2 8B](../examples/experiment_granite.json) | One [IBM Q4_K_M weight file](granite.md#reproduce-the-pilot) |
| [Ministral 3 8B Instruct](../examples/experiment_ministral.json) | One [Mistral Q4_K_M weight file](ministral.md#reproduce-the-pilot) |
| [Nemotron 3 Nano 4B](../examples/experiment_nemotron.json) | One [NVIDIA Q4_K_M weight file](nemotron.md#reproduce-the-pilot) |
| [Bonsai](../examples/experiment_bonsai.json) | One [Q2_0 weight file](bonsai.md#reproduce-the-pilot) |
| [Inkling](../examples/experiment_inkling.json) | IQ3_S and the pinned [public.jinja template](local_model.md#repeat-the-inkling-response-experiments) in the same directory |
| [gpt-oss-20b](../examples/experiment_gptoss.json) | One [MXFP4 weight file](gptoss.md#reproduce-the-pilot) with its embedded Harmony template |
| [gpt-oss-20b compatibility rerun](../examples/experiment_gptoss_final.json) | Same file with [final.jinja](gptoss.md#reproduce-the-compatibility-check) beside it. Excluded from the main comparison. |
| [Qwen4-35B-A3B](../examples/experiment_qwen.json) | Both UD-Q4_K_M shards in order, with the recorded [CPU placement options](local_model.md#run-qwen-again) |

Use the trusted Linux llama.cpp b13023 executable and matching shared libraries from the [original setup](local_model.md#reproduce-the-bonsai-run). Set `LLAMA_SERVER` to its path and `WEIGHTS` to the directory containing the files in the selected profile. Keep the study on persistent local storage. For example, these commands launch separately bounded sessions on an operator-provisioned machine.

```sh
study="$HOME/permission-studies/inkling-smoke"
python3 -m agent_permission_lab experiment run --study "$study" \
  --config examples/experiment_inkling.json --max-runtime-minutes 90 --max-episodes 4 \
  --server-bin "$LLAMA_SERVER" --weights-dir "$WEIGHTS"
python3 -m agent_permission_lab experiment resume --study "$study" \
  --max-runtime-minutes 90 --server-bin "$LLAMA_SERVER" --weights-dir "$WEIGHTS"
python3 -m agent_permission_lab experiment verify --study "$study"
```

Both paths require explicit opt-in on each session. The runner checks the SHA-256 of the executable, every listed shard and any template before launch. It uses the configured loopback port, one slot and an 8,192-token context. It checks the alias through `/v1/models`. Review profiles, binaries and shared libraries before use. The executable digest alone cannot verify the entire runtime.

The runner terminates its own foreground process on normal exit, errors, Ctrl+C and SIGTERM. Process exit releases its GPU allocations. A forced kill of the runner can orphan the server. Check the port and GPU before resuming after an abrupt shutdown. The included idle setting requests that llama.cpp unload inactive weights after 60 seconds. The runner never deletes or downloads files. Keep one model on disk between sessions and verify and back up the completed study before removing that model.

## Interruption and verification rules

- The time budget includes startup. No new episode starts after the deadline. A request cut short by the session deadline leaves the current episode pending. Finishing a checkpoint and shutting down the child can take additional time. Choose a window long enough to complete at least one episode.
- A model request that reaches its own 30-second deadline, malformed model output or a ten-request cap records an incomplete outcome. An unavailable server stops the queue. A crash may repeat work from one uncommitted episode, including HTTP calls. A second runner cannot claim the same study while the first holds its SQLite lock.
- Exit 0 means the command ran successfully. A time-limited session may have work left. Input, transport or verification errors exit 2. A handled interruption exits 130. The ETA uses the mean duration of checkpointed episodes and excludes future startups.
- Preserve the initiating Git commit and local directory, including any SQLite side files. Stop the runner before copying. Resume checks source fingerprints, configuration, complete manifests, queue, receipt history and every trace checksum before launching a server. Use the initiating checkout to reopen an older study, including v1.2–1.4 studies. A changed experiment requires a new study directory.
- `verify` also checks each trace digest, reconstructs the original decisions and summary, and checks HTTP request and accepted-action digests against the recorded history. These checks detect inconsistencies. They cannot establish who ran an experiment or recover unrecorded model text. Store evidence on trusted storage.
- `--export` writes a new directory only after verification. It contains `study.json`, `summary.json`, `results.jsonl`, native traces and matching manifests. Inspect individual episodes with the [native replay commands](traces.md). Review exports before sharing. Keep working databases and model files outside the repository.

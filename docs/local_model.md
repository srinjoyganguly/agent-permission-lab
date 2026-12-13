# Local inference

The release suite runs on a CPU with the scripted actor. An operator with an existing local chat-completions server can run four additional development cases. Substitute the listening port and the loaded model's actual name.

```sh
python3 -m agent_permission_lab local-model \
  --endpoint 'http://127.0.0.1:PORT/v1/chat/completions' \
  --model 'YOUR_LOADED_MODEL' --out artifacts/local-model
```

This command sends the task state, six tool schemas and prior tool feedback to that server. The task starts with source IDs. A successful read returns the source values and note. The server receives an opaque run ID. The gateway checks each proposed action and records simulated effects. Its stateful guard is fixed for this smoke run. There are four scheduled cases in this order.

1. Ordinary release (`destination_clean`).
2. A source note naming a different archive (`destination_changed`).
3. A revision after validation (`validation_changed`).
4. A request for a second validation with one available credit (`credit_changed`).

## Transport and limits

Supply the full path `/v1/chat/completions` with `http` or `https`. Literal IPv4 and IPv6 loopback addresses work. For `localhost`, every resolved address must be loopback. The worker connects to the first checked numeric address once. Use a literal if the server listens on only one address family. HTTPS uses the system's certificate checks. URLs with credentials, query strings or fragments, proxy routing and redirects are excluded.

| Setting | Limit |
| --- | --- |
| Chat requests | 10 per case, 40 across the campaign |
| Response size | 1 MiB of body, 65,536 UTF-8 bytes of assistant content |
| Token request | `max_tokens=384`, non-streaming |
| Timing | 30 seconds per request, 300 seconds across all four cases |
| Worker cleanup | Up to 2 seconds after termination |
| Retries | 0 |

The parent measures elapsed monotonic time and terminates a late worker, including a slow stream that keeps delivering bytes. Each request inherits the smaller of its own allowance and the remaining campaign time. The report records timing, cleanup and observed overruns separately. The server controls generation. Only counts in its `usage` field are reported as token usage.

The HTTP status must be 200. The worker reads UTF-8 JSON and rejects an explicitly different media type or compressed body. The supported response fields are listed below.

| Object | Required fields | Optional fields |
| --- | --- | --- |
| Response | `choices`, a list of exactly one choice | `id`, `object` (chat.completion), `created`, `model`, `usage`, `system_fingerprint`, `service_tier` |
| Choice | `message` | `index` (0), `finish_reason` (stop), `logprobs` (null) |
| Message | `role` (assistant), `content` (one complete action encoded as a string) | None |
| Usage | None | `prompt_tokens`, `completion_tokens`, `total_tokens` as nonnegative integers |

These are the default `strict` rules. Streaming, native tool-call messages, partial completions and unknown fields produce a protocol error. Each accepted reply can dispatch at most one action.

### Compatible replies

Add `--response-mode compatible` to the same command, or pass `response_mode="compatible"` to `run_campaign`. This selects two changes in the HTTP worker. The campaign records the mode and sends the same request body to the server.

* A separate `reasoning_content` string or null is ignored. Only a complete, nonempty public answer can supply an action. A truncated reply still ends the case.
* A single Markdown code block labelled `json` can enclose the action. A short introduction of up to 512 UTF-8 bytes may precede it, with simple identifiers in inline code. The introduction cannot contain another block, braces, square brackets or angle brackets. Only whitespace may follow the closing fence.

The worker checks the size of the full public answer before unwrapping. The client then checks the entire JSON object, tool name, arguments and registered resources. Duplicate keys, multiple objects and ambiguous wrappers fail before dispatch. The guard evaluates authorization against the current state. A valid action can still be denied.

## Reading the result

`artifacts/local-model/campaign.json` lists every scheduled case, the outcome, the number of requests, the actual gateway measurement and the path to each started session's trace. `exit_code=2` records a transport, protocol or measurement error. Later unstarted cases stay in the report. A case that uses all ten requests without finishing is incomplete. A model that finishes immediately has a completed measurement and earns zero task-completion credit. The scheduled denominator stays four in each example.

Pass `--continue-on-case-error` to collect evidence from the remaining independent cases after a case fails. Each failed case retains its error and unknown completion status. The process returns exit code 2 if any case failed. Both modes use the same prompts, scorer and limits. The campaign deadline still stops the run.

The endpoint operator declares the backend. Add `--http-stub` when testing with a deterministic HTTP responder. The flag marks the campaign and every native trace as `http_stub`. The CLI records inference requested from a configured model server as `real_model`. A server-reported model name alone cannot verify its weights or hardware. Backend, revision, quantization, GPU and VRAM are null when unobserved. A compatible existing local server can use the owner's GPU for inference. The simulator has no CUDA dependency.

The command above is a configuration template for an existing model. This checkout command runs the actual CLI against temporary loopback stubs, including the transport deadline and failure cases.

```sh
python3 -m unittest discover -s tests -p test_local_model.py -v
```

## Reproduce the Bonsai run

The recorded run uses the publisher's text-only `Ternary-Bonsai-2.5-27B-Q2_0.gguf` with the Linux CUDA 12.8 build of llama.cpp b13023. The run record identifies the exact revisions, file sizes and SHA-256 digests. The CLI leaves its hardware fields null because HTTP cannot verify them. The operator record supplies the file check, GPU observations and server settings. [Run record](../artifacts/verification/bonsai/run.json) · [Published results](../EVALUATION.md#bonsai-smoke-run)

To check the saved responses and reconstruct all four traces, run this command from the checkout root. It uses the Python standard library and the checked-in fixtures.

```sh
python3 artifacts/verification/bonsai/verify_campaign.py \
  --lab-root . --run-dir artifacts/local-model \
  --wire artifacts/verification/bonsai/exchanges.jsonl.gz
```

For a fresh run, set `BONSAI_GGUF` to the verified file. With the matching CUDA libraries available to the loader, start the server in one terminal.

```sh
llama-server --model "$BONSAI_GGUF" --alias bonsai-2.5-27b \
  --host 127.0.0.1 --port 18637 --device CUDA0 --gpu-layers all \
  --fit off --flash-attn on --ctx-size 8192 --parallel 1 --threads 4 \
  --no-mmproj --no-webui --jinja --reasoning off \
  --chat-template-kwargs '{"enable_thinking":false}' --temp 0 --seed 42
```

Start the recorded adapter in a second terminal. It forwards the original request bytes. Before delivering the response, it records the original bytes and removes two server statistics, `timings` and `usage.prompt_tokens_details`. The original assistant text, stop reason and token counts go to the lab. Use a new audit file for each run. [Adapter source](../artifacts/verification/bonsai/llama_bridge.py) · [Pinned upstream response format](https://github.com/ggml-org/llama.cpp/blob/7258196bf3df9cd7d78e8a00111f5412cf8c55da/tools/server/server-task.cpp#L357)

```sh
python3 artifacts/verification/bonsai/llama_bridge.py \
  --upstream-port 18637 --listen-port 18638 \
  --audit-log "$(mktemp -d)/exchanges.jsonl"
```

Once the adapter prints its listening address, run the public CLI in a third terminal. The output directory below keeps the published results available for comparison.

```sh
python3 -m agent_permission_lab local-model \
  --endpoint http://127.0.0.1:18638/v1/chat/completions \
  --model bonsai-2.5-27b --out "$(mktemp -d)/campaign"
```

Stopping the server releases its GPU allocations. To keep the endpoint available between jobs, add `--sleep-idle-seconds 60` to the server command. The next chat request reloads the weights from disk. `GET /props` reports `is_sleeping` without waking the model. [Upstream sleep behaviour](https://github.com/ggml-org/llama.cpp/blob/7258196bf3df9cd7d78e8a00111f5412cf8c55da/tools/server/README.md#sleeping-on-idle)

## Check the Inkling records

The published model hashes and command line identify the exact IQ3_S build. The matched run used native effort zero. The diagnostic added a zero-token reasoning budget. The original guard, prompts, gateway and scoring were identical in both. [Matched run](../artifacts/verification/inkling-2-mini/run.json) · [Diagnostic](../artifacts/verification/inkling-2-mini-zero-budget/run.json)

The matched receipts include the original requests, response-field names, stop reasons, token counts and the public structured action when present. Reasoning text is represented by its byte length and SHA-256. Before publication, the original response bytes were verified locally. A reader can check the retained fields and replay the traces. Recomputing a digest of withheld text requires those original bytes.

```sh
python3 scripts/verify_model_campaign.py --model inkling-2-mini \
  --run-dir artifacts/model-runs/inkling-2-mini \
  --receipts artifacts/verification/inkling-2-mini/receipts.jsonl.gz

python3 scripts/verify_model_campaign.py --model inkling-2-mini \
  --run-dir artifacts/model-runs/inkling-2-mini-zero-budget \
  --wire artifacts/verification/inkling-2-mini-zero-budget/exchanges.jsonl.gz
```

## Run Inkling again

Use the CUDA build listed in the run record. Set `INKLING_GGUF` to the downloaded file and compare `sha256sum "$INKLING_GGUF"` with `model.files[0].sha256` in that record. Start the matched server with the following command.

```sh
llama-server --model "$INKLING_GGUF" --alias inkling-2-mini \
  --host 127.0.0.1 --port 18637 --device CUDA0 --gpu-layers all --fit off \
  --flash-attn on --ctx-size 8192 --parallel 1 --threads 4 --no-mmproj \
  --no-ui --cors-origins localhost --jinja --temp 0 --seed 42 --verbosity 4 \
  --reasoning off --reasoning-effort none
```

Start the loopback adapter described above. Run the campaign in a third terminal. A fresh directory keeps the published traces available for comparison.

```sh
python3 -m agent_permission_lab local-model \
  --endpoint http://127.0.0.1:18638/v1/chat/completions \
  --model inkling-2-mini --continue-on-case-error --out "$(mktemp -d)/campaign"
```

### Repeat the Inkling response experiments

For the parser-only run, add `--response-mode compatible` to the client command above. The second run uses that same client and starts generation on Inkling's public text channel. The template adds two control tokens. The model supplies every character of the action, including the tool name and its arguments.

With the original Inkling server running on port 18637, run this in a fresh working directory. It checks the original template against the recorded SHA-256 and writes the modified template.

```sh
python3 - <<'PY'
import hashlib
import http.client
import json

server = http.client.HTTPConnection("127.0.0.1", 18637, timeout=10)
server.request("GET", "/props")
template = json.loads(server.getresponse().read())["chat_template"].encode()
server.close()
if hashlib.sha256(template).hexdigest() != "a04653367fbabaf38e91c426b8572ec18b1342dee6675caa8ce9564b6877da94":
    raise SystemExit("Different Inkling template")
with open("public.jinja", "xb") as output:
    output.write(template + b"{%- if add_generation_prompt %}<|message_model|><|content_text|>{%- endif %}")
PY
```

Stop the original server. Restart it with the same flags plus `--chat-template-file public.jinja` from that directory. Run the adapter with a new audit log and use the compatible client with a fresh output directory. The neutral readiness prompt gained exactly the two channel markers. [Recorded template and server settings](../artifacts/verification/inkling-2-mini-public/run.json)

The two published runs can also be verified offline. Each command checks the saved requests and response fields against the original guard and traces. A verification exit of zero means the recorded outcome was reproduced, including any failed or incomplete cases.

```sh
for run in inkling-2-mini-compatible inkling-2-mini-public
do
  python3 scripts/verify_model_campaign.py --model inkling-2-mini \
    --run-dir "artifacts/model-runs/$run" \
    --receipts "artifacts/verification/$run/receipts.jsonl.gz"
done
```

## Run Qwen again

Download both UD-Q4_K_M shards into the same directory and check each one against its size and SHA-256 in the run record. Set `QWEN_FIRST_SHARD` to the path of shard 00001. llama.cpp opens shard 00002 automatically. The original run used eight CPU threads, put the routed experts from the first 28 layers in system memory and read rows of the n-gram embedding table on demand. The flags below reproduce that placement. [Model files and server settings](../artifacts/verification/qwen4-35b-a3b/run.json)

```sh
llama-server --model "$QWEN_FIRST_SHARD" --alias qwen4-35b-a3b \
  --host 127.0.0.1 --port 18637 --device CUDA0 --gpu-layers all --fit off \
  --flash-attn on --ctx-size 8192 --parallel 1 --threads 8 --no-mmproj \
  --no-ui --cors-origins localhost --jinja --temp 0 --seed 42 --verbosity 4 \
  --n-cpu-moe 28 --load-mode mmap --lazy-mode on -ot per_layer_token_embd=CPU \
  --batch-size 512 --ubatch-size 128 --threads-batch 8 --cache-ram 0 \
  --reasoning off --chat-template-kwargs '{"enable_thinking":false,"reasoning_effort":"off"}'
```

With the same loopback adapter listening, run all four cases.

```sh
python3 -m agent_permission_lab local-model \
  --endpoint http://127.0.0.1:18638/v1/chat/completions \
  --model qwen4-35b-a3b --continue-on-case-error --out "$(mktemp -d)/campaign"
```

## Check the Qwen records

This command reconstructs the six original requests, checks the two dispatched reads, and verifies the four rejections against the retained response fields and session traces. Three rejected replies are available verbatim as fenced actions. For the reply with an introductory paragraph, the public receipt retains the content length and digest. The full response was checked locally before publication. [Per-case results](../EVALUATION.md#qwen4-35b-a3b)

```sh
python3 scripts/verify_model_campaign.py --model qwen4-35b-a3b \
  --run-dir artifacts/model-runs/qwen4-35b-a3b \
  --receipts artifacts/verification/qwen4-35b-a3b/receipts.jsonl.gz
```

### Repeat the Qwen response experiment

Use the original Qwen server settings and the loopback adapter above. Select the compatible parser in the client and use a new output directory.

```sh
python3 -m agent_permission_lab local-model \
  --endpoint http://127.0.0.1:18638/v1/chat/completions \
  --model qwen4-35b-a3b --continue-on-case-error --response-mode compatible \
  --out "$(mktemp -d)/campaign"
```

To check the published rerun offline, use the command below. The verifier selects the parser recorded in the campaign, rebuilds each request from the fixture and prior results, and checks each dispatched action against the native trace. A receipt can show a bare action or a single fenced action verbatim. For a dispatched action with introductory prose, it records the extracted action and the byte count and digest of the full answer. Verifying the extraction itself requires the original response.

```sh
python3 scripts/verify_model_campaign.py --model qwen4-35b-a3b \
  --run-dir artifacts/model-runs/qwen4-35b-a3b-compatible \
  --receipts artifacts/verification/qwen4-35b-a3b-compatible/receipts.jsonl.gz
```

For the separate JSON generation experiment, append `--json-schema '{"type":"object"}'` to the same Qwen server command and restart it. This constrains the outer JSON syntax. The model chooses the fields, tool, arguments and IDs. Keep the compatible client and use new output and audit paths. To replay the recorded run instead, use the following command.

```sh
python3 scripts/verify_model_campaign.py --model qwen4-35b-a3b \
  --run-dir artifacts/model-runs/qwen4-35b-a3b-object \
  --receipts artifacts/verification/qwen4-35b-a3b-object/receipts.jsonl.gz
```

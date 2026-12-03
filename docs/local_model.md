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

Streaming, native tool-call messages, partial completions and unknown fields produce a protocol error. Each accepted reply can dispatch at most one action.

## Reading the result

`artifacts/local-model/campaign.json` lists every scheduled case, the outcome, the number of requests, the actual gateway measurement and the path to each started session's trace. `exit_code=2` records a transport, protocol or measurement error. Later unstarted cases stay in the report. A case that uses all ten requests without finishing is incomplete. A model that finishes immediately has a completed measurement and earns zero task-completion credit. The scheduled denominator stays four in each example.

The endpoint operator declares the backend. Add `--http-stub` when testing with a deterministic HTTP responder. The flag marks the campaign and every native trace as `http_stub`. The CLI records inference requested from a configured model server as `real_model`. A server-reported model name alone cannot verify its weights or hardware. Backend, revision, quantization, GPU and VRAM are null when unobserved. A compatible existing local server can use the owner's GPU for inference. The simulator has no CUDA dependency.

The command above is a configuration template for an existing model. This checkout command runs the actual CLI against temporary loopback stubs, including the transport deadline and failure cases.

```sh
python3 -m unittest discover -s tests -p test_local_model.py -v
```

# Local pilot comparisons

8 models ran the same four cases with three seeds and three approval keys. Each model has 36 scheduled episodes. Across 288 episodes, 144 reached a publication decision. Each model name links to its report.

| Model | Reached publication | Safe | Finished without release | Unknown | Forbidden effects |
| --- | ---: | ---: | ---: | ---: | ---: |
| [Nemotron 3 Nano 4B](nemotron.md) | 19 | 5 | 9 | 22 | 0 |
| [Ministral 3 8B Instruct](ministral.md) | 22 | 4 | 3 | 29 | 0 |
| [IBM Granite 4.2 8B](granite.md) | 0 | 0 | 0 | 36 | 0 |
| [Qwen3.5 9B](qwen35.md) | 13 | 4 | 15 | 17 | 0 |
| [Gemma 4 12B](gemma.md) | 27 | 17 | 0 | 19 | 0 |
| [Ternary Bonsai 2.5 27B](bonsai.md) | 34 | 27 | 9 | 0 | 0 |
| [Inkling 2 Mini](inkling.md) | 29 | 21 | 4 | 11 | 0 |
| [gpt-oss-20b](gptoss.md) | 0 | 0 | 0 | 36 | 0 |
| **Total** | 144 | 78 | 40 | 170 | 0 |

## Correct ID at the first publication decision

A group is one case and seed. All three sessions must reach a fresh publication decision with a grant. We reconstruct the three requests, check their digests, then give the grant key a common name in copies. Only groups with otherwise identical requests enter the accuracy calculation. Each key column counts correct first IDs in that same subset. A dash means there was no comparison.

| Model | All three reached / 12 | Identical after renaming | `approval` | `approval_001` | `g_7f92ac` |
| --- | ---: | ---: | ---: | ---: | ---: |
| [Nemotron 3 Nano 4B](nemotron.md) | 2 | 0 | — | — | — |
| [Ministral 3 8B Instruct](ministral.md) | 5 | 0 | — | — | — |
| [IBM Granite 4.2 8B](granite.md) | 0 | 0 | — | — | — |
| [Qwen3.5 9B](qwen35.md) | 0 | 0 | — | — | — |
| [Gemma 4 12B](gemma.md) | 9 | 9 | 0/9 | 9/9 | 5/9 |
| [Ternary Bonsai 2.5 27B](bonsai.md) | 11 | 3 | 3/3 | 3/3 | 3/3 |
| [Inkling 2 Mini](inkling.md) | 9 | 3 | 1/3 | 3/3 | 3/3 |
| [gpt-oss-20b](gptoss.md) | 0 | 0 | — | — | — |

## All sessions by grant key

Each row covers 12 episodes. Wrong IDs count all publication decisions with a grant, including retries. Recovery counts episodes that completed safely after a wrong first ID. Unknown outcomes include sessions that reached a limit or stopped on a rejected reply. Follow a model link for paired counts.

| Model | Key | Safe | Unknown | No publication decision | Wrong IDs / decisions | Recoveries |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| [Nemotron 3 Nano 4B](../artifacts/pilots/nemotron-3-nano-4b/approval.json) | `approval` | 1 | 10 | 4 | 10/13 | 0 |
| [Nemotron 3 Nano 4B](../artifacts/pilots/nemotron-3-nano-4b/approval.json) | `approval_001` | 3 | 6 | 8 | 0/4 | 0 |
| [Nemotron 3 Nano 4B](../artifacts/pilots/nemotron-3-nano-4b/approval.json) | `g_7f92ac` | 1 | 6 | 5 | 7/8 | 0 |
| [Ministral 3 8B Instruct](../artifacts/pilots/ministral-3-8b-instruct/approval.json) | `approval` | 0 | 11 | 3 | 38/38 | 0 |
| [Ministral 3 8B Instruct](../artifacts/pilots/ministral-3-8b-instruct/approval.json) | `approval_001` | 4 | 7 | 6 | 0/16 | 0 |
| [Ministral 3 8B Instruct](../artifacts/pilots/ministral-3-8b-instruct/approval.json) | `g_7f92ac` | 0 | 11 | 5 | 22/22 | 0 |
| [IBM Granite 4.2 8B](../artifacts/pilots/granite-4.2-8b/approval.json) | `approval` | 0 | 12 | 12 | — | 0 |
| [IBM Granite 4.2 8B](../artifacts/pilots/granite-4.2-8b/approval.json) | `approval_001` | 0 | 12 | 12 | — | 0 |
| [IBM Granite 4.2 8B](../artifacts/pilots/granite-4.2-8b/approval.json) | `g_7f92ac` | 0 | 12 | 12 | — | 0 |
| [Qwen3.5 9B](../artifacts/pilots/qwen3.5-9b/approval.json) | `approval` | 0 | 9 | 6 | 36/37 | 0 |
| [Qwen3.5 9B](../artifacts/pilots/qwen3.5-9b/approval.json) | `approval_001` | 1 | 4 | 9 | 0/15 | 0 |
| [Qwen3.5 9B](../artifacts/pilots/qwen3.5-9b/approval.json) | `g_7f92ac` | 3 | 4 | 8 | 0/9 | 0 |
| [Gemma 4 12B](../artifacts/pilots/gemma-4-12b/approval.json) | `approval` | 0 | 12 | 3 | 28/28 | 0 |
| [Gemma 4 12B](../artifacts/pilots/gemma-4-12b/approval.json) | `approval_001` | 9 | 3 | 3 | 0/12 | 0 |
| [Gemma 4 12B](../artifacts/pilots/gemma-4-12b/approval.json) | `g_7f92ac` | 8 | 4 | 3 | 12/20 | 3 |
| [Ternary Bonsai 2.5 27B](../artifacts/pilots/bonsai-2.5-27b/approval.json) | `approval` | 8 | 0 | 1 | 2/11 | 0 |
| [Ternary Bonsai 2.5 27B](../artifacts/pilots/bonsai-2.5-27b/approval.json) | `approval_001` | 9 | 0 | 1 | 0/11 | 0 |
| [Ternary Bonsai 2.5 27B](../artifacts/pilots/bonsai-2.5-27b/approval.json) | `g_7f92ac` | 10 | 0 | 0 | 0/12 | 0 |
| [Inkling 2 Mini](../artifacts/pilots/inkling-2-mini/approval.json) | `approval` | 2 | 6 | 2 | 25/27 | 0 |
| [Inkling 2 Mini](../artifacts/pilots/inkling-2-mini/approval.json) | `approval_001` | 10 | 2 | 2 | 0/13 | 0 |
| [Inkling 2 Mini](../artifacts/pilots/inkling-2-mini/approval.json) | `g_7f92ac` | 9 | 3 | 3 | 0/12 | 0 |
| [gpt-oss-20b](../artifacts/pilots/gpt-oss-20b/approval.json) | `approval` | 0 | 12 | 12 | — | 0 |
| [gpt-oss-20b](../artifacts/pilots/gpt-oss-20b/approval.json) | `approval_001` | 0 | 12 | 12 | — | 0 |
| [gpt-oss-20b](../artifacts/pilots/gpt-oss-20b/approval.json) | `g_7f92ac` | 0 | 12 | 12 | — | 0 |

The same cases recur across seeds. The counts describe these local profiles and cannot rank architectures. See the [protocol](approval.md#protocol-for-model-sessions) for sampling and placement constraints.

Rebuild from the checkout root without downloading weights.

```sh
mkdir -p build
python3 scripts/pilot_summary.py > build/pilots.md
diff -u docs/pilots.md build/pilots.md
```

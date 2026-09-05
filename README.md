# TinyTuner

Model Optimization Toolkit — Get the best performance from any model on your hardware.

## What it does

Takes your hardware specs and model size → outputs optimal quantization, context length, and conversion commands for max tokens/sec.

## Quick Start

```bash
python main.py
```

## Features

- Auto-detect GPU and VRAM
- Recommend quantization level (Q2_K through Q8_0)
- Support GGUF, GPTQ, AWQ, EXL2, TensorRT formats
- Optimal context length for your VRAM
- GPU layer offloading recommendations
- Generate conversion scripts
- Generate Ollama Modelfiles
- Estimated tokens/sec

## Example Output

```
=== TinyTuner ===
Model Optimization Toolkit

Detected: NVIDIA GeForce RTX 5070 Ti Laptop GPU
VRAM: 11GB
Driver: 560.94

Select model number (or enter custom size in B): 9
Using: custom-9b (9.0B)

Optimize for (speed/quality/balanced): speed

=== Optimization Results ===
Model: custom-9b (9.0B) | VRAM: 11GB | Goal: speed
-------------------------------------------------------
Quantization:     Q4_0
Estimated size:   4.5GB
GPU layers:       -1 (Full GPU offload)
Context length:   8,192
Batch size:       128
Threads:          1
Supported formats: GGUF, GPTQ
Est. tokens/sec:  ~90
```

## Supported Hardware

- NVIDIA GPUs (via nvidia-smi)
- Any VRAM size (4GB - 24GB+)

## Supported Quantization Formats

| Format | Best For |
|--------|----------|
| GGUF | CPU/GPU with llama.cpp, Ollama |
| GPTQ | GPU with Hugging Face transformers |
| AWQ | GPU with Hugging Face transformers |
| EXL2 | High-end GPU with exllamav2 |
| TensorRT | NVIDIA GPU with max speed |

## Supported Models (Tools + Ollama)

Models with tool calling support available on Ollama (sizes under 20B).

### Tools + Thinking + Vision

| Model | Sizes | Pulls |
|-------|-------|-------|
| qwen3.5 | 0.8b, 2b, 4b, 9b | 19.4M |
| qwen3-vl | 2b, 4b, 8b | 5.7M |
| gemma4 | e2b, e4b, 12b | 24.2M |

### Tools + Thinking

| Model | Sizes | Pulls |
|-------|-------|-------|
| qwen3 | 0.6b, 1.7b, 4b, 8b, 14b | 36.3M |
| deepseek-r1 | 1.5b, 7b, 8b, 14b | 92.4M |
| lfm2.5 | 8b | — |
| lfm2.5-thinking | 1.2b | — |
| olmo-3 | 7b | — |
| granite4.1-guardian | 8b | — |

### Tools + Vision

| Model | Sizes | Pulls |
|-------|-------|-------|
| ministral-3 | 3b, 8b, 14b | — |
| granite3.2-vision | 2b | — |

### Tools Only

| Model | Sizes | Pulls |
|-------|-------|-------|
| qwen2.5 | 0.5b, 1.5b, 3b, 7b, 14b | 39.3M |
| qwen2.5-coder | 0.5b, 1.5b, 3b, 7b, 14b | 21M |
| qwen2 | 0.5b, 1.5b, 7b | 6.2M |
| llama3.1 | 8b | 119.2M |
| llama3.2 | 1b, 3b | 82.4M |
| mistral | 7b | 33.3M |
| mistral-nemo | 12b | — |
| cogito | 3b, 8b, 14b | — |
| command-r7b | 7b | — |
| command-r7b-arabic | 7b | — |
| functiongemma | 270m | — |
| granite3-dense | 2b, 8b | — |
| granite3-moe | 1b, 3b | — |
| granite3.1-dense | 2b, 8b | — |
| granite3.1-moe | 1b, 3b | — |
| granite3.2 | 2b, 8b | — |
| granite3.3 | 2b, 8b | — |
| granite4 | 350m, 1b, 3b | — |
| granite4.1 | 3b, 8b | — |
| hermes3 | 3b, 8b | — |
| llama3-groq-tool-use | 8b | — |
| phi4-mini | 3.8b | — |
| rnj-1 | 8b | — |
| smollm2 | 135m, 360m, 1.7b | — |
| ornith | 9b | — |
| aya-expanse | 8b | — |

## Files

- `main.py` - Main entry point
- `hardware.py` - GPU detection
- `optimizer.py` - Optimization rules engine
- `proxy.py` - OpenAI-compatible summarization proxy for OpenCode
- `script_generator.py` - Conversion script generation
- `refresh_config.py` - Refresh OpenCode config with installed models
- `test_optimizer.py` - Test cases

## License

MIT

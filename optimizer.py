# Bits per weight for quantization levels
QUANT_BPW = {
    "Q2_K": 2.5,
    "Q3_K_S": 3.0,
    "Q3_K_M": 3.3,
    "Q3_K_L": 3.5,
    "Q4_0": 4.0,
    "Q4_K_S": 4.3,
    "Q4_K_M": 4.5,
    "Q5_0": 5.0,
    "Q5_K_S": 5.3,
    "Q5_K_M": 5.5,
    "Q6_K": 6.5,
    "Q8_0": 8.5,
    "F16": 16.0,
}

def optimize_model(hardware, model_size_b, goal="balanced"):
    """
    Optimize a model for inference on given hardware.
    
    Args:
        hardware: dict with gpu_name, vram_gb, ram_gb, cuda_available
        model_size_b: model size in billions of parameters
        goal: "speed", "quality", or "balanced"
    
    Returns:
        dict with optimization recommendations
    """
    config = {}
    vram = hardware["vram_gb"]
    ram = hardware["ram_gb"]
    total_memory = vram + ram
    
    # Calculate base model size in GB (FP16)
    model_size_gb = model_size_b * 2  # ~2 bytes per param in FP16
    
    # --- Quantization format ---
    formats = []
    
    if vram >= 24:
        formats = ["GGUF", "GPTQ", "AWQ", "EXL2", "TensorRT"]
    elif vram >= 16:
        formats = ["GGUF", "GPTQ", "AWQ", "EXL2"]
    elif vram >= 12:
        formats = ["GGUF", "GPTQ", "AWQ"]
    elif vram >= 8:
        formats = ["GGUF", "GPTQ"]
    else:
        formats = ["GGUF"]
    
    config["supported_formats"] = formats
    
    # --- Quantization level ---
    # Leave VRAM headroom: ~2GB for context/kv cache
    usable_vram = vram - 2
    
    if goal == "quality":
        # Fit the largest quant that fits
        for q in ["Q8_0", "Q6_K", "Q5_K_M", "Q5_K_S", "Q4_K_M", "Q4_K_S", "Q4_0", "Q3_K_L", "Q3_K_M", "Q3_K_S", "Q2_K"]:
            estimated_size = model_size_gb * (QUANT_BPW[q] / 16.0)
            if estimated_size <= usable_vram:
                config["quantization"] = q
                config["estimated_model_gb"] = round(estimated_size, 2)
                break
        else:
            config["quantization"] = "Q2_K"
            config["estimated_model_gb"] = round(model_size_gb * (QUANT_BPW["Q2_K"] / 16.0), 2)
    
    elif goal == "speed":
        # Prefer smaller quants for speed, but not too aggressive
        for q in ["Q4_0", "Q4_K_S", "Q3_K_M", "Q3_K_S", "Q2_K"]:
            estimated_size = model_size_gb * (QUANT_BPW[q] / 16.0)
            if estimated_size <= usable_vram:
                config["quantization"] = q
                config["estimated_model_gb"] = round(estimated_size, 2)
                break
        else:
            config["quantization"] = "Q2_K"
            config["estimated_model_gb"] = round(model_size_gb * (QUANT_BPW["Q2_K"] / 16.0), 2)
    
    else:  # balanced
        for q in ["Q5_K_M", "Q5_K_S", "Q4_K_M", "Q4_K_S", "Q4_0"]:
            estimated_size = model_size_gb * (QUANT_BPW[q] / 16.0)
            if estimated_size <= usable_vram:
                config["quantization"] = q
                config["estimated_model_gb"] = round(estimated_size, 2)
                break
        else:
            config["quantization"] = "Q4_K_M"
            config["estimated_model_gb"] = round(model_size_gb * (QUANT_BPW["Q4_K_M"] / 16.0), 2)
    
    # --- GPU layers (offloading) ---
    # How many layers to put on GPU vs CPU
    layers = int(model_size_b * 32)  # rough layer count
    layer_size_gb = config["estimated_model_gb"] / layers
    
    if vram >= 24:
        config["gpu_layers"] = -1  # all on GPU
        config["offload_note"] = "Full GPU offload"
    elif vram >= 16:
        config["gpu_layers"] = -1
        config["offload_note"] = "Full GPU offload"
    elif vram >= 12:
        config["gpu_layers"] = -1
        config["offload_note"] = "Full GPU offload"
    elif vram < 4:
        # Very low VRAM - CPU only
        config["gpu_layers"] = 0
        config["offload_note"] = "CPU only (VRAM too low)"
    else:
        # Calculate how many layers fit in VRAM
        usable_layers = int((usable_vram - 1) / layer_size_gb)  # -1 for KV cache headroom
        usable_layers = min(usable_layers, layers)
        if usable_layers >= layers:
            config["gpu_layers"] = -1
            config["offload_note"] = "Full GPU offload"
        else:
            config["gpu_layers"] = max(usable_layers, 1)
            config["offload_note"] = f"Partial offload ({config['gpu_layers']}/{layers} layers on GPU)"
    
    # --- RAM usage for CPU offload ---
    if config["gpu_layers"] == -1:
        config["ram_usage_gb"] = 0
    elif config["gpu_layers"] == 0:
        config["ram_usage_gb"] = config["estimated_model_gb"]
    else:
        # Layers on CPU = total layers - GPU layers
        cpu_layers = layers - config["gpu_layers"]
        config["ram_usage_gb"] = round(cpu_layers * layer_size_gb, 2)
    
    # Check if RAM is sufficient for offload
    usable_ram = ram - 2  # leave 2GB for OS
    if config["ram_usage_gb"] > usable_ram:
        # Recalculate with what actually fits in RAM
        max_layers_in_ram = int(usable_ram / layer_size_gb)
        total_fittable_layers = max_layers_in_ram + config["gpu_layers"]
        if total_fittable_layers > 0:
            config["gpu_layers"] = min(config["gpu_layers"], total_fittable_layers)
            config["ram_usage_gb"] = round((layers - config["gpu_layers"]) * layer_size_gb, 2)
            config["offload_note"] = f"Limited by RAM ({config['gpu_layers']}/{layers} GPU, {config['ram_usage_gb']}GB RAM)"
        else:
            config["gpu_layers"] = 0
            config["ram_usage_gb"] = config["estimated_model_gb"]
            config["offload_note"] = "Insufficient RAM for offload"
    
    # --- Context length ---
    # Use both VRAM and RAM for context calculation
    if config["gpu_layers"] == -1:
        # Full GPU - use remaining VRAM
        remaining_for_context = max(vram - config["estimated_model_gb"] - 1, 0)
    elif config["gpu_layers"] == 0:
        # CPU only - use remaining RAM
        remaining_for_context = max(usable_ram - config["estimated_model_gb"], 0)
    else:
        # Partial offload - VRAM is full, RAM has some left
        remaining_for_context = max(usable_ram - config["ram_usage_gb"], 0) * 0.5  # CPU is slower for KV cache
    
    if model_size_b <= 3:
        base_context = 32768
    elif model_size_b <= 5:
        base_context = 24576
    elif model_size_b <= 10:
        base_context = 16384
    else:
        base_context = 8192
    
    # Scale by remaining memory
    context_multiplier = max(remaining_for_context / 2, 1)  # 2GB = base context
    optimal_context = int(base_context * context_multiplier)
    
    # Round to nice numbers — prefer going up if within 60% of next tier
    if optimal_context >= 80000:
        optimal_context = 131072
    elif optimal_context >= 40000:
        optimal_context = 65536
    elif optimal_context >= 20000:
        optimal_context = 32768
    elif optimal_context >= 10000:
        optimal_context = 16384
    elif optimal_context >= 5000:
        optimal_context = 8192
    else:
        optimal_context = 4096
    
    config["context_length"] = optimal_context
    
    # --- Batch size for prompt processing ---
    if vram >= 16:
        config["batch_size"] = 512
    elif vram >= 12:
        config["batch_size"] = 256
    elif vram >= 8:
        config["batch_size"] = 128
    else:
        config["batch_size"] = 64
    
    # --- Threads (CPU threads for partial offload) ---
    import os
    cpu_count = os.cpu_count() or 4
    if config["gpu_layers"] == -1:
        config["threads"] = 1  # minimal CPU usage
    else:
        config["threads"] = min(cpu_count - 2, 8)
    
    # --- TensorRT optimization (NVIDIA only) ---
    config["tensorrt"] = False
    if hardware["cuda_available"] and vram >= 12:
        if goal == "speed":
            config["tensorrt"] = True
            config["tensorrt_note"] = "TensorRT available for max speed"
    
    # --- EXL2 (for exllamav2, high-end GPUs) ---
    config["use_exl2"] = False
    if vram >= 16 and goal == "speed":
        config["use_exl2"] = True
    
    # --- Summarizer model for context extension ---
    # Main model summarizes itself, stores text summaries in RAM
    if ram >= 16 and model_size_b >= 3:
        config["use_summarizer"] = True
        
        # How much context to summarize vs keep
        config["summarize_trigger"] = config["context_length"]
        config["keep_recent"] = min(config["context_length"] // 4, 8192)
        config["summarize_tokens"] = config["context_length"] - config["keep_recent"]
        
        # Effective context with summarization
        cycles = 10
        tokens_per_cycle = config["summarize_tokens"]
        config["effective_context"] = config["context_length"] + (tokens_per_cycle * cycles)
        config["effective_context"] = min(config["effective_context"], 1048576)
        
        # RAM efficiency
        config["tokens_per_gb"] = 5_000_000
        config["summary_ram_per_cycle"] = round(tokens_per_cycle * 150 / (1024 * 1024 * 1024), 3)
        max_summary_ram = 4
        config["max_summaries_in_ram"] = min(int(max_summary_ram / config["summary_ram_per_cycle"]), int(usable_ram / config["summary_ram_per_cycle"])) if config["summary_ram_per_cycle"] > 0 else 0
        config["max_summary_ram_gb"] = min(max_summary_ram, round(config["max_summaries_in_ram"] * config["summary_ram_per_cycle"], 1))
    else:
        config["use_summarizer"] = False
    
    # --- Recommendations ---
    config["recommendations"] = []
    
    if config["estimated_model_gb"] > total_memory:
        config["recommendations"].append("Model too large for available memory — will need aggressive quantization")
    
    if config["estimated_model_gb"] > vram and config["gpu_layers"] != -1:
        config["recommendations"].append("Model requires CPU offload — inference will be slower")
    
    if goal == "speed" and vram < 12:
        config["recommendations"].append("Consider upgrading GPU for better speed")
    
    if goal == "quality" and vram < 12:
        config["recommendations"].append("Limited VRAM — quality goal may require smaller context length")
    
    if config["gpu_layers"] == 0:
        config["recommendations"].append("No GPU offload — inference will be CPU-bound, consider smaller model")
    
    if config.get("use_summarizer"):
        config["recommendations"].append(f"Self-summarizing enabled — effective context: ~{config['effective_context']:,} tokens")
        config["recommendations"].append("Model summarizes itself when context fills, stores text in RAM")
    
    if vram >= 24:
        config["recommendations"].append("Plenty of VRAM — can run larger models or longer context")
    
    if ram < 16 and config["gpu_layers"] < layers:
        config["recommendations"].append("Limited RAM for CPU offload — consider upgrading RAM for larger models")
    
    if ram >= 32 and config["gpu_layers"] < layers:
        config["recommendations"].append("Plenty of RAM — good for CPU offloading larger models")
    
    # Estimated tokens/sec (very rough)
    if config["gpu_layers"] == -1:
        # Full GPU - scale by VRAM and quantization
        base_speed = 40 if vram <= 8 else (60 if vram <= 12 else 80)
        if config["quantization"] in ["Q2_K", "Q3_K_S", "Q3_K_M"]:
            tokens_per_sec = base_speed + 20
        elif config["quantization"] in ["Q4_0", "Q4_K_S", "Q4_K_M"]:
            tokens_per_sec = base_speed + 10
        elif config["quantization"] in ["Q5_0", "Q5_K_S", "Q5_K_M"]:
            tokens_per_sec = base_speed
        else:
            tokens_per_sec = base_speed - 10
    elif config["gpu_layers"] == 0:
        # CPU only
        tokens_per_sec = 10
    else:
        # Partial offload - mix of GPU and CPU
        gpu_ratio = config["gpu_layers"] / layers
        gpu_speed = 60 if vram >= 12 else 30
        cpu_speed = 10
        tokens_per_sec = int(gpu_speed * gpu_ratio + cpu_speed * (1 - gpu_ratio))
    
    config["estimated_tokens_per_sec"] = tokens_per_sec
    
    return config

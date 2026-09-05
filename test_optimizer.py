from hardware import detect_hardware
from optimizer import optimize_model

def test_configs():
    h = detect_hardware()
    
    test_cases = [
        (3, "speed"),
        (7, "quality"),
        (9, "balanced"),
        (13, "speed"),
    ]
    
    for model_size, goal in test_cases:
        config = optimize_model(h, model_size, goal)
        print(f"\n=== {model_size}B | {goal} ===")
        print(f"Quant: {config['quantization']} | Size: {config['estimated_model_gb']}GB | Ctx: {config['context_length']:,}")
        print(f"GPU layers: {config['gpu_layers']} | RAM: {config['ram_usage_gb']}GB | Batch: {config['batch_size']} | ~{config['estimated_tokens_per_sec']} tok/s")

if __name__ == "__main__":
    test_configs()

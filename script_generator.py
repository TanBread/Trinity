import os

def generate_conversion_script(config, model_name, output_dir="./optimized_model"):
    """Generate a GGUF/GPTQ/AWQ conversion script. Kept for advanced users."""
    quant = config["quantization"]
    fmt = config["supported_formats"][0]

    lines = [
        "#!/usr/bin/env python3",
        f"# Model: {model_name} | Quantization: {quant} | Format: {fmt}",
        "",
        "import subprocess, sys, os",
        "",
        f'OUTPUT_DIR = "{output_dir}"',
        f'MODEL = "{model_name}"',
        f'QUANT = "{quant}"',
        "",
        "os.makedirs(OUTPUT_DIR, exist_ok=True)",
        "",
    ]

    if "GGUF" in config["supported_formats"]:
        quant_q = quant.lower().replace("_", "-")
        lines.extend([
            "# --- GGUF (llama.cpp) ---",
            "def convert_gguf():",
            "    if not os.path.exists('llama.cpp'):",
            '        subprocess.run(["git", "clone", "https://github.com/ggerganov/llama.cpp.git"], check=True)',
            '    subprocess.run([sys.executable, "-m", "pip", "install", "-r", "llama.cpp/requirements.txt"], check=True)',
            '    subprocess.run([sys.executable, "llama.cpp/convert_hf_to_gguf.py", MODEL,',
            '        "--outfile", f"{OUTPUT_DIR}/model.gguf", "--outtype", "f16"], check=True)',
            '    subprocess.run(["llama.cpp/build/bin/llama-quantize",',
            f'        f"{{OUTPUT_DIR}}/model.gguf", f"{{OUTPUT_DIR}}/model-{quant_q}.gguf", QUANT], check=True)',
            f'    print(f"Done: {{OUTPUT_DIR}}/model-{quant_q}.gguf")',
            "",
        ])

    if "GPTQ" in config["supported_formats"]:
        lines.extend([
            "# --- GPTQ (AutoGPTQ) ---",
            "def convert_gptq():",
            '    subprocess.run([sys.executable, "-m", "pip", "install", "auto-gptq", "optimum"], check=True)',
            "    from transformers import AutoModelForCausalLM, AutoTokenizer",
            "    from auto_gptq import AutoGPTQForCausalLM, BaseQuantizeConfig",
            "    cfg = BaseQuantizeConfig(bits=4, group_size=128, desc_act=True)",
            "    model = AutoModelForCausalLM.from_pretrained(MODEL)",
            "    tokenizer = AutoTokenizer.from_pretrained(MODEL)",
            "    model = AutoGPTQForCausalLM.from_quantized(MODEL, cfg, device_map='auto')",
            f'    model.save_quantized(f"{{OUTPUT_DIR}}/gptq_model")',
            f'    tokenizer.save_pretrained(f"{{OUTPUT_DIR}}/gptq_model")',
            f'    print(f"Done: {{OUTPUT_DIR}}/gptq_model/")',
            "",
        ])

    if "AWQ" in config["supported_formats"]:
        lines.extend([
            "# --- AWQ ---",
            "def convert_awq():",
            '    subprocess.run([sys.executable, "-m", "pip", "install", "autoawq"], check=True)',
            "    from awq import AutoAWQForCausalLM",
            "    from transformers import AutoTokenizer",
            "    model = AutoAWQForCausalLM.from_pretrained(MODEL)",
            "    tokenizer = AutoTokenizer.from_pretrained(MODEL)",
            "    model.quantize(tokenizer, quant_config={'zero_point': True, 'q_group_size': 128, 'w_bit': 4, 'version': 'GEMM'})",
            f'    model.save_quantized(f"{{OUTPUT_DIR}}/awq_model")',
            f'    tokenizer.save_pretrained(f"{{OUTPUT_DIR}}/awq_model")',
            f'    print(f"Done: {{OUTPUT_DIR}}/awq_model/")',
            "",
        ])

    lines.extend([
        "if __name__ == '__main__':",
        f'    print("Convert {model_name} ({quant})")',
    ])
    if "GGUF" in config["supported_formats"]:
        lines.append("    convert_gguf()")
    if "GPTQ" in config["supported_formats"]:
        lines.append("    convert_gptq()")
    if "AWQ" in config["supported_formats"]:
        lines.append("    convert_awq()")

    return "\n".join(lines)

#!/usr/bin/env python3
"""
vLLM-Metal Hello World with vllm serve (OpenAI-compatible HTTP API)
Mirrors vllm_qwen_test.py but uses the server mode instead of offline LLM().
"""
import subprocess
import sys
import time

import httpx

MODEL = "Qwen/Qwen3-0.6B"
# Same model that `vllm serve` defaults to (see serve.py DESCRIPTION)

BASE_URL = "http://localhost:8000"


def start_server() -> subprocess.Popen:
    """Start the vLLM OpenAI-compatible API server as a subprocess.

    Equivalent to running: vllm serve Qwen/Qwen3-0.6B
    The server listens on http://0.0.0.0:8000 by default.
    """
    return subprocess.Popen(
        [sys.executable, "-m", "vllm.entrypoints.openai.api_server",
         "--model", MODEL],
        stdout=sys.stdout,
        # Route server logs to our stdout so you can see the same INFO lines
        # that appear when you run `vllm serve` manually.
        stderr=sys.stderr,
    )


def wait_for_server(timeout: int = 120) -> bool:
    """Poll GET /health until the server responds 200 or the timeout expires."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            r = httpx.get(f"{BASE_URL}/health", timeout=2)
            if r.status_code == 200:
                return True
        except Exception:
            pass
        time.sleep(2)
    return False


def generate(prompt: str, client: httpx.Client) -> str:
    """Send one chat-completion request and return the assistant's reply text.

    Uses the same sampling defaults that `vllm serve` applies via the model's
    generation_config.json (temperature=0.6, top_k=20, top_p=0.95).
    max_tokens=100 keeps the demo output short, just like vllm_qwen_test.py.
    """
    response = client.post(
        f"{BASE_URL}/v1/chat/completions",
        json={
            "model": MODEL,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": 100,
            "temperature": 0.6,   # matches generation_config.json default
            "top_p": 0.95,        # matches generation_config.json default
        },
        timeout=60,
    )
    response.raise_for_status()
    return response.json()["choices"][0]["message"]["content"]
# response structure mirrors the OpenAI Chat Completions API:
#   .choices[0].message.content  ->  the assistant's reply text


def main():
    print(f"Starting vLLM server with model: {MODEL}")
    server = start_server()

    print("Waiting for server to be ready...")
    if not wait_for_server():
        server.terminate()
        raise RuntimeError("Server did not become healthy within 120 s")
    print("Server is ready!\n")

    prompts = [
        "Сәлем қалың қалай?",
        "Әткеншек деген не?",
    ]

    print("Generating responses...\n")
    with httpx.Client() as client:
        for i, prompt in enumerate(prompts):
            text = generate(prompt, client)
            print(f"Prompt {i+1}: {prompt}")
            print(f"Response: {text}")
            print("-" * 80)

    server.terminate()
    server.wait()
    print("\nServer shut down.")


if __name__ == "__main__":
    main()

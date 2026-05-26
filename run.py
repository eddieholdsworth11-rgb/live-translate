#!/usr/bin/env python3
"""
LiveTranslate — real-time speech transcription + translation to subtitles.

Usage examples
--------------
  # Default: auto-detect language, translate to English, listen on port 8765
  python run.py

  # Hindi → English with a more accurate model
  python run.py --source hi --target en --model small

  # French speaker, translate to Spanish, different port
  python run.py --source fr --target es --port 9000

  # List audio input devices, then pick one
  python run.py --list-devices
  python run.py --device 2

Supported model sizes (accuracy vs speed trade-off)
----------------------------------------------------
  tiny   ~32 MB  — fastest, decent for clear speech
  base   ~74 MB  — good balance (default)
  small  ~244 MB — better accuracy, ~2× slower
  medium ~769 MB — very accurate, needs a decent CPU
"""

import argparse
import socket
import sys

import sounddevice as sd
import uvicorn

from realtime_translator.server import app, config


def get_local_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "localhost"


def list_devices():
    devices = sd.query_devices()
    print("\nAvailable audio input devices:")
    print("-" * 50)
    for i, d in enumerate(devices):
        if d["max_input_channels"] > 0:
            print(f"  [{i:2d}] {d['name']}")
    print()


def main():
    parser = argparse.ArgumentParser(
        description="LiveTranslate — real-time subtitles from any spoken language.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--source",       default="auto",  help="Source language code, e.g. hi, fr, ar (default: auto)")
    parser.add_argument("--target",       default="en",    help="Target language code, e.g. en, es, zh-CN (default: en)")
    parser.add_argument("--model",        default="base",  choices=["tiny", "base", "small", "medium", "large"],
                        help="Whisper model size (default: base)")
    parser.add_argument("--device",       type=int,        help="Audio input device index (see --list-devices)")
    parser.add_argument("--host",         default="0.0.0.0", help="Host to bind to (default: 0.0.0.0)")
    parser.add_argument("--port",         type=int, default=8765, help="Port to listen on (default: 8765)")
    parser.add_argument("--list-devices", action="store_true", help="List audio input devices and exit")

    args = parser.parse_args()

    if args.list_devices:
        list_devices()
        sys.exit(0)

    # Apply CLI args to the shared config dict before the server starts
    config["source_language"] = args.source
    config["target_language"] = args.target
    config["model_size"]      = args.model
    if args.device is not None:
        config["device_index"] = args.device

    local_ip = get_local_ip()
    url = f"http://{local_ip}:{args.port}"

    print()
    print("╔══════════════════════════════════════════════════════╗")
    print("║              LiveTranslate — ready                  ║")
    print("╠══════════════════════════════════════════════════════╣")
    print(f"║  Open in browser:  {url:<33}║")
    print(f"║  Source language:  {args.source:<33}║")
    print(f"║  Target language:  {args.target:<33}║")
    print(f"║  Whisper model:    {args.model:<33}║")
    print("╠══════════════════════════════════════════════════════╣")
    print("║  Share the URL above with anyone on the same Wi-Fi  ║")
    print("║  Press Ctrl+C to stop.                              ║")
    print("╚══════════════════════════════════════════════════════╝")
    print()

    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()

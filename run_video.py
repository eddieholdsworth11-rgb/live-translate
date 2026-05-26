#!/usr/bin/env python3
"""
LiveTranslate Video Test — upload a video and watch translated subtitles appear.

Usage
-----
  python run_video.py
  python run_video.py --port 8766 --model small

Requirements
------------
  pip install -r requirements.txt
  # Also needs ffmpeg on your PATH:
  #   macOS:  brew install ffmpeg
  #   Ubuntu: sudo apt install ffmpeg
  #   Windows: https://ffmpeg.org/download.html
"""

import argparse
import socket
import webbrowser

import uvicorn

from video_translator.server import app


def get_local_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "localhost"


def main():
    parser = argparse.ArgumentParser(description="LiveTranslate Video Test")
    parser.add_argument("--host",  default="0.0.0.0")
    parser.add_argument("--port",  type=int, default=8766)
    parser.add_argument("--no-browser", action="store_true",
                        help="Don't open the browser automatically")
    args = parser.parse_args()

    url = f"http://{get_local_ip()}:{args.port}"

    print()
    print("╔═══════════════════════════════════════════════════════╗")
    print("║        LiveTranslate — Video Test Interface          ║")
    print("╠═══════════════════════════════════════════════════════╣")
    print(f"║  Open in browser:  {url:<34}║")
    print("╠═══════════════════════════════════════════════════════╣")
    print("║  1. Upload a video file (mp4, mov, mkv…)             ║")
    print("║  2. Choose source + target language                  ║")
    print("║  3. Watch subtitles appear as the video plays        ║")
    print("╠═══════════════════════════════════════════════════════╣")
    print("║  Needs ffmpeg installed on your PATH.                ║")
    print("║  Press Ctrl+C to stop.                               ║")
    print("╚═══════════════════════════════════════════════════════╝")
    print()

    if not args.no_browser:
        webbrowser.open(f"http://localhost:{args.port}")

    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()

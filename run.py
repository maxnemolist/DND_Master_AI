"""Start the D&D VK bot and local web control panel together."""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def _stop(process: subprocess.Popen | None, label: str) -> None:
    if process is None or process.poll() is not None:
        return
    print(f"Останавливаю {label}…", flush=True)
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=3)


def main() -> int:
    parser = argparse.ArgumentParser(description="Запуск D&D VK-бота и веб-панели")
    parser.add_argument("--port", type=int, default=8765, help="Порт веб-панели (по умолчанию 8765)")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port должен быть в диапазоне 1..65535")

    web = None
    bot = None
    try:
        web = subprocess.Popen(
            [sys.executable, "-u", str(ROOT / "admin_server.py"), "--port", str(args.port)],
            cwd=ROOT,
        )
        time.sleep(1)
        if web.poll() is not None:
            print("Веб-панель не запустилась. Проверь, не занят ли порт.", file=sys.stderr)
            return int(web.returncode or 1)

        print(f"Веб-панель: http://127.0.0.1:{args.port}", flush=True)
        print("Запускаю VK-бота. Для остановки обоих процессов нажми Ctrl+C.", flush=True)
        bot = subprocess.Popen([sys.executable, "-u", str(ROOT / "main.py")], cwd=ROOT)

        while True:
            if web.poll() is not None:
                print("Веб-панель завершилась; останавливаю VK-бота.", file=sys.stderr)
                return int(web.returncode or 1)
            if bot.poll() is not None:
                print(f"VK-бот завершился с кодом {bot.returncode}; останавливаю веб-панель.", file=sys.stderr)
                return int(bot.returncode or 0)
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\nПолучен Ctrl+C.", flush=True)
        return 0
    finally:
        _stop(bot, "VK-бот")
        _stop(web, "веб-панель")


if __name__ == "__main__":
    raise SystemExit(main())

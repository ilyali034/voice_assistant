
import argparse
import atexit
import faulthandler
import logging
import os
import secrets
import subprocess
import sys
import traceback
from pathlib import Path

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QApplication

from .window import MainWindow
from .worker import Worker


def project_root() -> Path:
    for parent in Path(__file__).resolve().parents:
        if (parent / "core" / "api").is_dir():
            return parent
    return Path.cwd()


def spawn_backend() -> None:
    root = project_root()
    env = dict(os.environ)
    env.setdefault("ASSISTANT_API_KEY", secrets.token_urlsafe(32))
    os.environ["ASSISTANT_API_KEY"] = env["ASSISTANT_API_KEY"]
    proc = subprocess.Popen([sys.executable, "-m", "core.api.server"], cwd=root, env=env)
    atexit.register(proc.terminate)


def install_crash_logging() -> None:
    log_path = project_root() / "gui.log"
    logging.basicConfig(filename=log_path, level=logging.INFO, encoding="utf-8",
                        format="%(asctime)s %(levelname)s %(message)s")
    for noisy in ("httpx", "httpcore"): 
        logging.getLogger(noisy).setLevel(logging.WARNING)
    faulthandler.enable(open(log_path, "a", encoding="utf-8"), all_threads=True)

    def hook(exc_type, exc, tb) -> None:
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        logging.error("Unhandled exception:\n%s", text)
        print(text, file=sys.stderr, flush=True)

    sys.excepthook = hook


def main() -> None:
    install_crash_logging()
    parser = argparse.ArgumentParser(description="Voice assistant UI")
    parser.add_argument("--url", help="адрес бэкенда (иначе ASSISTANT_API_URL)")
    parser.add_argument("--spawn-backend", action="store_true", help="запустить бэкенд подпроцессом")
    args = parser.parse_args()
    if args.url:
        os.environ["ASSISTANT_API_URL"] = args.url
    if args.spawn_backend:
        spawn_backend()

    sys.setswitchinterval(0.002)
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    window = MainWindow(Worker)
    window.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()

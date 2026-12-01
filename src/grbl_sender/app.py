"""Entry point: ``python -m grbl_sender.app`` (add ``--simulator`` to run without the
machine, against the built-in fake GRBL)."""

import argparse
import logging
import sys

from PySide6.QtWidgets import QApplication

from grbl_sender.core.transport import PortInfo, SerialTransport, Transport, list_ports
from grbl_sender.sim import SIMULATOR_PORT, make_simulated_grbl
from grbl_sender.ui.main_window import MainWindow


def build_window(*, simulator: bool) -> MainWindow:
    if simulator:

        def simulator_ports() -> list[PortInfo]:
            return [PortInfo(SIMULATOR_PORT, "Simulated GRBL 1.1h (no machine)")]

        def simulator_transport(port: str) -> Transport:
            return make_simulated_grbl()

        return MainWindow(simulator_ports, simulator_transport, title_suffix=" (simulator)")
    return MainWindow(list_ports, SerialTransport)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="grbl_sender", description="GRBL sender")
    parser.add_argument(
        "--simulator",
        action="store_true",
        help="connect to a simulated GRBL instead of a serial port",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    app = QApplication.instance() or QApplication(sys.argv[:1])
    window = build_window(simulator=args.simulator)
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())

"""CLI entrypoint for running the mock provider portal."""

import argparse
from pathlib import Path

from agent.config import PROJECT_ROOT
from mock_portal.app import DEFAULT_PORT, HOST, create_app


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the mock provider portal.")
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"Port to listen on (default: {DEFAULT_PORT})",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=PROJECT_ROOT / "data",
        help="Path to data directory containing catalog.json",
    )
    args = parser.parse_args()

    app = create_app(data_dir=args.data_dir)
    print(f"Mock provider portal running at http://{HOST}:{args.port} (Ctrl+C to stop)")
    app.run(host=HOST, port=args.port, debug=False, use_reloader=False)


if __name__ == "__main__":
    main()

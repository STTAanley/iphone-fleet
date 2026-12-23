import argparse
import sys


def main():
    parser = argparse.ArgumentParser(prog="iphone-fleet", description="AI agents on your iPhones, with a live view.")
    parser.add_argument("command", nargs="?", default="serve", choices=["serve", "mcp"], help="serve (default) or mcp")
    parser.add_argument("--port", type=int, default=8787, help="port of the panel (default 8787)")
    parser.add_argument(
        "--demo",
        type=int,
        default=0,
        metavar="N",
        help="practice with N simulated phones; real ones are then left alone",
    )
    parser.add_argument("--no-browser", action="store_true", help="do not open the panel")
    if sys.argv[1:2] == ["worker"]:  # started by the hub, one per phone
        from .worker import main as worker

        return worker(sys.argv[2], int(sys.argv[3]), int(sys.argv[4]))
    args = parser.parse_args()
    if args.command == "mcp":
        from .mcp_server import main as mcp

        return mcp(args.port)
    from .hub import main as hub

    return hub(args.port, args.demo, not args.no_browser)


if __name__ == "__main__":
    main()

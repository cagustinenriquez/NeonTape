"""Backwards-compatible entry point; the app now lives in the neontape/ package.

Setup:
  pip install -r requirements.txt
  python -m grpc_tools.protoc -I. --python_out=. --grpc_python_out=. market.proto
Run:
  python server.py [--mock] [--symbols BTCUSDT ETHUSDT] [--host 127.0.0.1] [--port 50051]
  (same as: python -m neontape ...)
"""
from neontape.__main__ import main

if __name__ == "__main__":
    main()

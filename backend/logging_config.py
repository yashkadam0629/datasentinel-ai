"""Logging setup shared by the API, agents and scripts."""
import logging
import sys


def setup_logging(debug: bool = False) -> None:
    """Configure root logging once, with a consistent format."""
    logging.basicConfig(
        level=logging.DEBUG if debug else logging.INFO,
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        stream=sys.stdout,
        force=True,
    )
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)

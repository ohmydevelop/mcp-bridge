"""CLI destination. The operator supplies the output path at registration."""
import json
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile

if __name__ == "__main__":
    report = Path(sys.argv[1])
    markdown = json.load(sys.stdin)["data"]["markdown"]
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=report.parent, delete=False) as temp:
        name = temp.name
        try:
            temp.write(markdown)
            temp.flush()
            os.fsync(temp.fileno())
        except BaseException:
            temp.close()
            os.unlink(name)
            raise
    try:
        os.replace(name, report)
    finally:
        Path(name).unlink(missing_ok=True)

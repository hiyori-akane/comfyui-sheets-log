#!/usr/bin/env python3
"""テスト用の偽 saa-agent.py。

受け取った引数を $STUB_LOG に記録し、--output のパスに空ファイルを作って正常終了する。
本物の SAA バックエンドが無い環境で、shell 版と Python 版が同じ引数で
saa-agent.py を呼んでいるかを検証するために使う。
"""

import os
import sys
from pathlib import Path


def main() -> int:
    log = os.environ.get("STUB_LOG")
    if not log:
        print("STUB_LOG が設定されていません", file=sys.stderr)
        return 1

    args = sys.argv[1:]
    with open(log, "a", encoding="utf-8") as fh:
        fh.write("=== saa-agent\n")
        for arg in args:
            fh.write(f"ARG\t{arg}\n")

    if "--output" in args:
        output = Path(args[args.index("--output") + 1])
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"")

    return int(os.environ.get("STUB_SAA_EXIT", "0"))


if __name__ == "__main__":
    sys.exit(main())

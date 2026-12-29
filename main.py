"""提交入口：把仓库根目录的 PREDICTED.json 复制到 /output/PREDICTED.json。

只用 Python 标准库，不含任何密钥，不访问网络。
"""

import shutil
import sys
from pathlib import Path


def main() -> int:
    source = Path(__file__).resolve().parent / "PREDICTED.json"
    if not source.is_file():
        print(f"缺少绑定文件：{source}", file=sys.stderr)
        return 1
    destination = Path("/output") / "PREDICTED.json"
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)
    print(f"已复制 {source} -> {destination}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

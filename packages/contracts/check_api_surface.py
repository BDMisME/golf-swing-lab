"""檢查既有 HTTP 操作及成功回應狀態是否消失。"""

import json
import sys
from pathlib import Path

OPERATIONS = {"get", "put", "post", "delete", "options", "head", "patch", "trace"}


def removed_operations(previous: dict, current: dict) -> list[str]:
    missing = []
    for path, methods in previous["paths"].items():
        for method, operation in methods.items():
            if method not in OPERATIONS:
                continue
            new = current["paths"].get(path, {}).get(method)
            if new is None:
                missing.append(f"{method.upper()} {path}")
                continue
            for status in operation.get("responses", {}):
                if status.startswith("2") and status not in new.get("responses", {}):
                    missing.append(f"{method.upper()} {path} 的 {status} 回應")
    return missing


if __name__ == "__main__":
    findings = removed_operations(*(json.loads(Path(path).read_text()) for path in sys.argv[1:]))
    if findings:
        sys.exit("API 缺少原有契約：\n" + "\n".join(findings))

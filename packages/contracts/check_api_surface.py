"""檢查既有 HTTP 操作、成功狀態及具名回應欄位相容性。"""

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


def incompatible_response_fields(previous: dict, current: dict) -> list[str]:
    old_schemas = previous.get("components", {}).get("schemas", {})
    new_schemas = current.get("components", {}).get("schemas", {})
    visited: set[str] = set()
    findings: set[str] = set()

    def check_fields(old: dict, new: dict, location: str) -> None:
        ref = old.get("$ref", "")
        if ref.startswith("#/components/schemas/"):
            name = ref.rsplit("/", 1)[-1]
            if ref != new.get("$ref"):
                findings.add(f"{location} 的回應型別已變更")
            elif name not in visited:
                visited.add(name)
                check_fields(old_schemas.get(name, {}), new_schemas.get(name, {}), name)
            return
        for key in ("type", "format"):
            if key in old and old[key] != new.get(key):
                findings.add(f"{location} 的 {key} 已變更")
        for key, schema in old.get("properties", {}).items():
            new_schema = new.get("properties", {}).get(key)
            field = f"{location}.{key}"
            if new_schema is None:
                findings.add(f"{field} 已移除")
            elif key in old.get("required", []) and key not in new.get("required", []):
                findings.add(f"{field} 可能缺漏")
            else:
                check_fields(schema, new_schema, field)
        if isinstance(old.get("items"), dict):
            check_fields(old["items"], new.get("items", {}), f"{location}[]")

    for path, methods in previous.get("paths", {}).items():
        for method, operation in methods.items():
            if method not in OPERATIONS:
                continue
            new_operation = current.get("paths", {}).get(path, {}).get(method, {})
            for status, response in operation.get("responses", {}).items():
                if not status.startswith("2"):
                    continue
                new_response = new_operation.get("responses", {}).get(status, {})
                for content_type, content in response.get("content", {}).items():
                    new_content = new_response.get("content", {}).get(content_type)
                    location = f"{method.upper()} {path} {status} {content_type}"
                    if new_content is None:
                        findings.add(f"{location} 已移除")
                    else:
                        check_fields(content.get("schema", {}), new_content.get("schema", {}), location)
    return sorted(findings)


if __name__ == "__main__":
    previous, current = (json.loads(Path(path).read_text()) for path in sys.argv[1:])
    findings = removed_operations(previous, current) + incompatible_response_fields(previous, current)
    if findings:
        sys.exit("API 缺少原有契約：\n" + "\n".join(findings))

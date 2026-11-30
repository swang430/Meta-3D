"""用签入的接口说明（不是运行时生成的说明）读取真实 HTTP 数据。"""
from functools import lru_cache
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator


@lru_cache
def published():
    return yaml.safe_load((Path(__file__).resolve().parents[2] / "api/openapi.yaml").read_text())


def validate_json(operation, value, status=None):
    part = operation["requestBody"] if status is None else operation["responses"][str(status)]
    schema = part["content"]["application/json"]["schema"]
    Draft202012Validator({**schema, "components": published()["components"]}).validate(value)

"""解析中に見つかった問題(警告など)の記録。

メッセージには位置と種類だけを書き、ソースの中身は含めない。
解析結果を共有するときに、ソースの中身が混ざらないようにするため。
"""

from dataclasses import dataclass
from enum import Enum


class Severity(Enum):
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


@dataclass(frozen=True)
class Diagnostic:
    code: str
    severity: Severity
    message: str
    line: int | None = None
    column: int | None = None
